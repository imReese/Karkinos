"""Bounded exchange lookups for missing stock bars, replayed from original bytes."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from core.types import InstrumentKey, InstrumentType
from data.market.capture import (
    capture_provider_payload,
    read_provider_capture,
    read_provider_raw_payload,
)
from data.market.provider_requests import ProviderRequestDeferred, provider_call
from data.providers import sse_suspension as sse
from data.providers import szse_memo_suspension as szse
from data.providers.akshare_sdk import provider_network_env
from data.providers.closing_status import (
    MAX_CLOSING_SYMBOLS,
    capture_closing_status,
    read_closing_status,
)
from data.providers.eastmoney_suspension import (
    compare_suspensions,
    conflicting_symbols,
    read_suspensions,
)

# One complete Shanghai page and at most five single-name Shenzhen notices.
# An oversized gap remains visible; never expand a provider outage into a crawl.
_MAX_SHENZHEN_REQUESTS = 5


@dataclass(frozen=True)
class _ExchangePage:
    # Selected facts can explain missing bars. Other rows can only veto a page.
    selected: dict[InstrumentKey, str]
    opening_starts: dict[str, date]
    all_markers: dict[str, str]
    scheduled_ends: dict[str, date]


def _adjacent_request(day, start):
    request = sse.session_request(day)
    request["params"]["startStopDate"] = start.strftime("%Y%m%d")
    return request


def adjacent_suspension_start(rows, day):
    """An explicit full-day WH followed immediately by LXTP can form one interval."""
    if len(rows) != 2:
        return None
    prior, current = sorted(rows, key=lambda r: r["startStopDate"])
    first = datetime.strptime(current["startStopDate"], "%Y%m%d").date()
    if first > day:
        return None
    previous_day = first - timedelta(days=1)
    if (
        prior["controlType"] == current["controlType"] == "TR"
        and prior["type"] == "LSTP"
        and prior["stopTime"] == "WH"
        and prior["startStopDate"]
        == prior["endStopDate"]
        == previous_day.strftime("%Y%m%d")
        and current["type"] == "LXTP"
        and not current["stopTime"]
        and not current["endStopDate"]
        and not current["endStopReason"]
        and prior["stopReason"]
        and prior["stopReason"] == current["stopReason"]
        and prior["productName"]
        and prior["productName"] == current["productName"]
    ):
        return previous_day
    return None


def _read(store, capture, day, keys) -> _ExchangePage:
    request = json.loads(capture.request_json)
    scoped = "stock_master_symbols" in request
    if capture.provider == "sse_suspension":
        request.pop("stock_master_symbols", None)
        _, window, statuses = sse.read_sse_structured_suspension_status(
            store, capture.capture_ref, selected_instruments=keys
        )
        adjacent = scoped and window.start_date < day
        expected = (
            _adjacent_request(day, window.start_date)
            if adjacent
            else sse.session_request(day)
        )
        if request != expected:
            raise ValueError("stock_master_sse_status_request_invalid")
        body = json.loads(read_provider_raw_payload(store, capture))
        if body["pageHelp"]["pageCount"] > 1:
            raise ValueError("stock_master_sse_status_incomplete")
    elif capture.provider == "szse_memo":
        symbol = request["params"]["txtDmorjc"]
        if request != szse.session_request(day, symbol):
            raise ValueError("stock_master_szse_status_request_invalid")
        _, _, statuses = szse.read_szse_structured_suspension_status(
            store, capture.capture_ref, selected_instruments=keys
        )
    else:
        raise ValueError("stock_master_status_source_invalid")
    observations = statuses.get(day, {})
    # Keep the native replay's unknown marker intact. Only an unambiguous
    # halt effective by the open may use both closing feeds.
    candidates = {k.symbol for k, v in observations.items() if v == "unknown"}
    starts = {}
    scheduled_ends: dict[str, date] = {}
    page_status = observations
    if capture.provider == "sse_suspension":
        # Validate conflicts across the entire page, but never use unrelated
        # rows as evidence for the caller's selection.
        if scoped:
            all_stocks = {
                row["productCode"]: InstrumentKey(
                    row["productCode"], InstrumentType.STOCK
                )
                for row in body["result"]
                if row["productCode"].startswith("6")
            }
            page_status = sse.page_statuses(
                body["result"],
                all_stocks,
                window.start_date,
                day,
                capture.started_at,
            ).get(day, {})
        if adjacent:
            for symbol in json.loads(capture.request_json)["stock_master_symbols"]:
                start = adjacent_suspension_start(
                    [row for row in body["result"] if row["productCode"] == symbol], day
                )
                if start != window.start_date or symbol not in candidates:
                    raise ValueError("stock_master_sse_interval_not_continuous")
                starts[symbol] = start
        counts = Counter(row["productCode"] for row in body["result"])
        for row in body["result"]:
            symbol = row["productCode"]
            if (
                symbol in candidates
                and counts[symbol] == 1
                and row["controlType"] == "TR"
                and row["type"] == "LXTP"
                and not row["stopTime"]
            ):
                start = datetime.strptime(row["startStopDate"], "%Y%m%d").date()
                end = row["endStopDate"]
                if not end and not row["endStopReason"]:
                    starts[symbol] = start
                elif row["endStopReason"] == "终止上市" and end > day.strftime(
                    "%Y%m%d"
                ):
                    # The terminal date is scheduled. Only today's close can
                    # be proved here, never an earlier or a future session.
                    starts[symbol] = start
                    scheduled_ends[symbol] = datetime.strptime(end, "%Y%m%d").date()
    elif symbol in candidates:
        rows = json.loads(read_provider_raw_payload(store, capture))[0]["data"]
        if len(rows) == 1:
            row = rows[0]
            if (
                row["tpsj"] == "停牌"
                and row["tpkssj"].endswith(" 开市")
                and not row["fpkssj"]
            ):
                starts[symbol] = date.fromisoformat(row["tpkssj"].removesuffix(" 开市"))
            elif (
                row["tpsj"] == "1天"
                and row["tpkssj"] == f"{day} 开市"
                and row["fpkssj"] == f"{day + timedelta(days=1)} 开市"
            ):
                # A future reopening is a plan. Only the closed session may
                # be confirmed, and only with a separate one-day notice.
                starts[symbol] = day
                scheduled_ends[symbol] = day
    return _ExchangePage(
        observations,
        {s: d for s, d in starts.items() if d <= day},
        {k.symbol: v for k, v in page_status.items()},
        scheduled_ends,
    )


def _matching_notices(store, comparison, day, pages) -> dict[str, date | None]:
    """Map eligible symbols to a continuous start, or None for this close only."""
    markers = {}
    for page in pages.values():
        markers.update(page.all_markers)
    records, ongoing, scheduled = read_suspensions(store, comparison, day, set(markers))
    if conflicting_symbols(records, markers):
        raise ValueError("stock_master_trading_status_conflict")
    matches: dict[str, date | None] = {}
    for page in pages.values():
        for symbol, start in page.opening_starts.items():
            end = page.scheduled_ends.get(symbol)
            if end is not None:
                if scheduled.get(symbol) == (start, end):
                    matches[symbol] = None
            elif start == day and scheduled.get(symbol) == (day, day):
                matches[symbol] = None
            elif ongoing.get(symbol) == start:
                matches[symbol] = start
    return matches


def _closing_proofs(store, day, pages, checks):
    """Reopen each stock batch against the exact notices used at capture time."""
    comparisons = {c.capture_id: c for c in checks if c.provider == "eastmoney"}
    batches = defaultdict(list)
    for capture in checks:
        if capture.provider == "eastmoney":
            continue
        request = json.loads(capture.request_json)
        ids = request.get("notice_ids", []) if isinstance(request, dict) else None
        if (
            not isinstance(ids, list)
            or not all(isinstance(i, str) for i in ids)
            or ids != sorted(set(ids))
            or (not ids and "notice_ids" in request)
        ):
            raise ValueError("stock_master_closing_binding_invalid")
        batches[tuple(ids)].append(capture)
    confirmed = {}
    starts = {}
    # Legacy captures supported a single unbound comparison and quote pair.
    # Resolve explicitly bound pairs before the legacy one.
    for ids in sorted(batches, reverse=True):
        selected = set(ids) if ids else set(pages) | set(comparisons)
        match = selected & comparisons.keys()
        if len(match) != 1 or selected - set(pages) - match:
            raise ValueError("stock_master_comparison_required")
        comparison = comparisons.pop(match.pop())
        group = {cid: pages[cid] for cid in selected if cid in pages}
        eligible = _matching_notices(store, comparison, day, group)
        symbols = read_closing_status(store, batches[ids], day, set(eligible))
        for symbol in symbols:
            if eligible[symbol] is None and not ids:
                raise ValueError("stock_master_closing_binding_invalid")
            providers = [
                cid for cid, page in group.items() if symbol in page.opening_starts
            ]
            if len(providers) != 1 or symbol in confirmed:
                raise ValueError("stock_master_closing_binding_ambiguous")
            confirmed[symbol] = providers[0]
            if eligible[symbol] is not None:
                starts[symbol] = eligible[symbol]
    if comparisons:
        raise ValueError("stock_master_closing_pair_required")
    return confirmed, starts


def merge_exchange_halts(
    store,
    captures,
    trade_date,
    metadata,
    activity,
    close_checks,
    *,
    continuous_since=None,
):
    """Only complete, uncontradicted session facts may exclude a stock."""
    if not trade_date:
        raise ValueError("stock_master_status_session_missing")
    day = date.fromisoformat(str(trade_date))
    keys = tuple(InstrumentKey(s, InstrumentType.STOCK) for s in sorted(metadata))
    observed = activity.setdefault(day, {})
    if len({c.request_json for c in captures}) != len(captures):
        raise ValueError("stock_master_status_observation_duplicate")
    pages = {c.capture_id: _read(store, c, day, keys) for c in captures}
    confirmed, starts = _closing_proofs(store, day, pages, close_checks)
    halted: dict[InstrumentKey, str] = {}
    partial: set[InstrumentKey] = set()
    for cid, page in pages.items():
        observations = page.selected
        proofs = {
            key
            for key, status in observations.items()
            if status == "0"
            or (status == "unknown" and confirmed.get(key.symbol) == cid)
        }
        if not proofs:
            raise ValueError("stock_master_no_full_day_halt")
        if proofs & halted.keys():
            raise ValueError("stock_master_status_observation_duplicate")
        halted.update(dict.fromkeys(proofs, cid))
        partial.update(key for key, v in observations.items() if v == "not_full_day")
        for key in observations:
            if observed.get(key) == "0" and key not in proofs:
                raise ValueError("stock_master_trading_status_conflict")
    for key, cid in halted.items():
        if key in partial or observed.get(key) == "1":
            raise ValueError("stock_master_trading_status_conflict")
        if key not in observed:
            observed[key] = "0"
            metadata[key.symbol].update(
                trade_status="0",
                status_session_date=day.isoformat(),
                status_capture_id=cid,
            )

    if continuous_since is not None:
        continuous_since.update(starts)


def _download(request, referer):
    import requests

    with provider_network_env():
        response = requests.get(
            **request, headers={"Referer": referer}, timeout=8, allow_redirects=False
        )
        response.raise_for_status()
        return response.content


def capture_notice(store, provider, request, now, *, symbols=None):
    """The same budget and immutable native bytes serve current and historical checks."""
    if provider == "sse_suspension":
        endpoint = "sse.suspension"
        referer = "https://www.sse.com.cn/disclosure/dealinstruc/suspension/stock/"
        adapter, fmt = (
            sse.SSE_STRUCTURED_SUSPENSION_ADAPTER_VERSION,
            sse.SSE_STRUCTURED_SUSPENSION_PAYLOAD_FORMAT,
        )
    elif provider == "szse_memo":
        endpoint = "szse.memo"
        referer = "https://www.szse.cn/disclosure/deal/memo/"
        adapter, fmt = szse.SZSE_MEMO_ADAPTER_VERSION, szse.SZSE_MEMO_PAYLOAD_FORMAT
    else:
        raise ValueError("stock_master_status_source_invalid")
    started = now()
    raw = provider_call(endpoint, _download, request, referer)
    if provider == "sse_suspension" and symbols is not None:
        request = {
            **request,
            "stock_master_symbols": sorted(s for s in symbols if s.startswith("6")),
        }
    return capture_provider_payload(
        store,
        provider=provider,
        operation="suspension_status_probe",
        request=request,
        raw_payload=raw,
        adapter_version=adapter,
        payload_format=fmt,
        started_at=started,
        completed_at=now(),
    )


def capture_exchange_halts(store, *, trade_date, symbols, clock=None):
    """Return only captures with positive evidence. Absence never establishes status."""
    import requests

    day = date.fromisoformat(trade_date)
    now = clock or (lambda: datetime.now(timezone.utc))
    keys = tuple(InstrumentKey(s, InstrumentType.STOCK) for s in sorted(symbols))
    requests_to_make = []
    if any(s.startswith("6") for s in symbols):
        requests_to_make.append(("sse_suspension", sse.session_request(day)))
    shenzhen = sorted(s for s in symbols if s.startswith(("00", "30")))
    for symbol in shenzhen[:_MAX_SHENZHEN_REQUESTS]:
        requests_to_make.append(("szse_memo", szse.session_request(day, symbol)))
    pages = {}
    markers = {}
    failures = set()
    for provider, request in requests_to_make:
        try:
            capture = capture_notice(store, provider, request, now, symbols=symbols)
            page = _read(store, capture, day, keys)
        except (requests.RequestException, ProviderRequestDeferred, ValueError):
            failures.add(provider)
            continue
        pages[capture.capture_id] = page
        markers.update(page.all_markers)

    comparison = compare_suspensions(
        store,
        day=day,
        symbols=symbols | set(markers),
        exchange_status=markers,
        clock=now,
    )
    comparison["exchange_capture_ids"] = list(pages)
    conflicts = set(comparison.get("conflicts", ()))
    admitted = {
        cid: page
        for cid, page in pages.items()
        if conflicts.isdisjoint(page.all_markers)
    }
    refs = {cid for cid, page in admitted.items() if "0" in page.selected.values()}
    if any(page.opening_starts for page in admitted.values()) and comparison[
        "status"
    ] in {
        "checked",
        "conflict",
    }:
        check = read_provider_capture(
            store, store.resolve_ref(comparison["capture_id"])
        )
        eligible = _matching_notices(store, check, day, admitted)
        if not eligible and not refs:
            # One feed may include the preceding full-day halt in the
            # interval. Recheck both notices even on later sessions.
            _, ongoing, _ = read_suspensions(store, check, day, set(markers))
            adjacent = {
                s: ongoing[s]
                for page in admitted.values()
                for s, start in page.opening_starts.items()
                if s.startswith("6")
                and s not in page.scheduled_ends
                and ongoing.get(s) == start - timedelta(days=1)
            }
            if adjacent:
                try:
                    # One bounded page per pass, scoped to one start date.
                    first = max(adjacent.values())
                    joined = capture_notice(
                        store,
                        "sse_suspension",
                        _adjacent_request(day, first),
                        now,
                        symbols={s for s, start in adjacent.items() if start == first},
                    )
                    admitted = {joined.capture_id: _read(store, joined, day, keys)}
                    eligible = _matching_notices(store, check, day, admitted)
                    comparison["exchange_capture_ids"].extend(admitted)
                except (requests.RequestException, ProviderRequestDeferred, ValueError):
                    failures.add("sse_suspension")
        # Keep one bounded request per feed. Later passes see only unresolved gaps.
        selected = set(sorted(eligible)[:MAX_CLOSING_SYMBOLS])
        if selected:
            notices = {
                cid
                for cid, page in admitted.items()
                if not selected.isdisjoint(page.opening_starts)
            }
            notices.add(check.capture_id)
            closing = capture_closing_status(
                store, day, selected, now, notice_ids=notices
            )
            comparison["closing_confirmed_count"] = len(selected) if closing else 0
            if closing:
                refs.update(notices, closing)
    return sorted(refs), sorted(failures), comparison
