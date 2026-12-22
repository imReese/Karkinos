"""Dated exchange evidence for older price gaps. Never used for a live roster."""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import replace
from datetime import date, datetime, timezone

from data.providers.historical_status import read_historical_status
from domain.instrument import a_share_identity
from server.contracts.content_identity import content_fingerprint
from server.services.market.hours import get_shanghai_now

_RUN_TYPE = "market_historical_status"
logger = logging.getLogger(__name__)


def historical_batches(gaps):
    """One Shanghai calendar month or one Shenzhen/Beijing stock per request group."""
    groups = defaultdict(lambda: defaultdict(list))
    for day, symbols in sorted(gaps.items()):
        for symbol in sorted(symbols):
            exchange = (a_share_identity(symbol) or {}).get("exchange")
            if exchange == "SSE":
                group = day[:7]
            elif exchange == "SZSE" or (exchange == "BSE" and symbol.startswith("920")):
                group = symbol
            else:
                continue
            groups[group][day].append(symbol)
    return sorted(
        (dict(g) for g in groups.values()), key=lambda g: -sum(map(len, g.values()))
    )


def _identity(payload):
    return f"{_RUN_TYPE}:{content_fingerprint(payload)}"


def record_historical_status(db, objects, sessions, capture_ids, *, through):
    """Index only complete native responses. No derived halt is trusted on replay."""
    pages, _ = read_historical_status(objects, sessions, capture_ids, through=through)
    start = min(page.started_at for page in pages)
    # Publication can happen after capture, including after a process restart.
    end = max(datetime.now(timezone.utc), max(page.completed_at for page in pages))
    if not max(sessions) < through <= get_shanghai_now(start).date().isoformat():
        raise ValueError("historical_status_window_invalid")
    payload = {"sessions": sessions, "capture_ids": capture_ids, "through": through}
    row, _ = db.insert_automation_run_if_absent_sync(
        {
            "run_type": _RUN_TYPE,
            "run_id": _identity(payload),
            "run_date": get_shanghai_now(end).date().isoformat(),
            "execution_mode": "market_data_ingestion",
            "status": "completed",
            "started_at": start.isoformat(),
            "finished_at": end.isoformat(),
            "payload": payload,
        }
    )
    if row["status"] != "completed" or json.loads(row["payload_json"]) != payload:
        raise ValueError("historical_status_receipt_conflict")
    return row["run_id"]


def historical_observations(db, objects, sessions, *, as_of):
    """Reopen all matching observations so a later assertion cannot erase a conflict."""
    lookup = getattr(db, "list_all_automation_runs_for_type_sync", None)
    result = defaultdict(lambda: defaultdict(list))
    if not callable(lookup):
        return result
    latest = max(sessions)
    for row in lookup(run_type=_RUN_TYPE):
        if row["status"] != "completed":
            continue
        # Only a verified scope can localize a broken capture to its keys.
        # A malformed index entry must not silently disappear from the replay.
        try:
            published = datetime.fromisoformat(row["finished_at"])
            if published.utcoffset() is None:
                raise ValueError("historical_status_publication_time_invalid")
            if published > as_of:
                continue
            payload = json.loads(row["payload_json"])
            scope = payload["sessions"]
            through = payload["through"]
            if (
                row["run_id"] != _identity(payload)
                or not isinstance(scope, dict)
                or max(scope) >= through
                or date.fromisoformat(through).isoformat() != through
            ):
                raise ValueError("historical_status_binding_invalid")
        except (ValueError, TypeError, KeyError) as exc:
            raise ValueError("historical_status_index_unverifiable") from exc
        days = sessions.intersection(scope) - {latest}
        if not days or through > latest:
            continue
        try:
            pages, states = read_historical_status(
                objects, scope, payload["capture_ids"], through=through
            )
            if any(page.completed_at > published for page in pages):
                raise ValueError("historical_status_publication_before_capture")
        except (ValueError, TypeError, KeyError, OSError, RuntimeError):
            logger.warning(
                "Unusable historical exchange observation %s",
                row["run_id"],
                exc_info=True,
            )
            states = None
        for day in days:
            for symbol in scope[day]:
                flag = "unavailable" if states is None else states.get((day, symbol))
                result[day][symbol].append((row["run_id"], through, flag))
    return result


def collect_historical_status(db, objects, capture, gaps, *, through, cursor=None):
    """Try one group. Rotate past failed pages without delaying another venue."""
    batches = historical_batches(gaps)
    if not batches:
        return {}
    position = next(
        (
            i + 1
            for i, group in enumerate(batches)
            if content_fingerprint(group) == cursor
        ),
        0,
    )
    scope = batches[position % len(batches)]
    try:
        ids = capture(objects, scope, through=date.fromisoformat(through))
        run_id = record_historical_status(db, objects, scope, ids, through=through)
        return {
            "status_attempted": True,
            "status_run_id": run_id,
            "checked_scope": scope,
        }
    except (ValueError, RuntimeError, OSError, TypeError, KeyError):
        logger.warning("Historical exchange check unavailable", exc_info=True)
        return {
            "status_attempted": True,
            "status_failed": True,
            "status_cursor": content_fingerprint(scope),
        }


def reconcile_continuations(statuses, sessions, anchors, candidates):
    """A later verified close bounds a continuous notice, never a missing bar alone.

    Every intervening session must have its own replayed halt or the same
    explicit start in the historical response. No price, partial session,
    unverified hole or unrelated closing proof may bridge the interval.
    """
    for (end, symbol, start), days in candidates.items():
        anchor = anchors.get(end)
        if (
            not anchor
            or anchor[1].get(symbol) != start
            or start.isoformat() not in sessions
            or end not in statuses
            or statuses[end].master_id != anchor[0]
            or symbol not in statuses[end].master_halts
        ):
            continue
        interval = [d for d in sessions if start.isoformat() <= d <= end]
        if not interval or any(
            d not in statuses or (d not in days and symbol not in statuses[d].halted)
            for d in interval
        ):
            continue
        for day in days:
            prior = statuses[day]
            if symbol not in prior.halted:
                statuses[day] = replace(
                    prior,
                    exchange_halts=prior.exchange_halts | {symbol},
                    closing_snapshots=prior.closing_snapshots | {anchor[0]},
                )
