"""Capture and replay closed-session exchange records for explicit stock/date gaps."""

from __future__ import annotations

import calendar
import json
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import requests

from core.types import InstrumentKey, InstrumentType
from data.market.capture import (
    capture_provider_payload,
    read_provider_capture,
    read_provider_raw_payload,
)
from data.providers import sse_suspension as sse
from data.providers import szse_memo_suspension as szse
from data.providers.bse import BseDailyBarProvider
from data.providers.bse_official_activity import read_bse_official_historical_activity
from data.providers.bse_sina_history import request_for
from data.providers.exchange_status import adjacent_suspension_start, capture_notice
from domain.instrument import a_share_identity

_MAX_PAGES = 8


def _scope(sessions):
    symbols = set()
    for day, names in sessions.items():
        if (
            date.fromisoformat(day).isoformat() != day
            or not names
            or not isinstance(names, list)
            or names != sorted(set(names))
        ):
            raise ValueError("historical_status_scope_invalid")
        symbols.update(names)
    venues = {(a_share_identity(s) or {}).get("exchange") for s in symbols}
    if len(venues) != 1 or None in venues or (venues != {"SSE"} and len(symbols) != 1):
        raise ValueError("historical_status_venue_invalid")
    return venues.pop(), tuple(
        InstrumentKey(s, InstrumentType.STOCK) for s in sorted(symbols)
    )


def capture_historical_status(objects, sessions, *, through: date, clock=None):
    """Shanghai pages cover a month. Shenzhen must include later resumption events."""
    venue, keys = _scope(sessions)
    now = clock or (lambda: datetime.now(timezone.utc))
    first = date.fromisoformat(min(sessions))
    if date.fromisoformat(max(sessions)) >= through:
        raise ValueError("historical_status_requires_older_session")
    started = now()
    if venue == "BSE":
        request = request_for("bse_official", keys[0].symbol)
        with requests.Session() as session:
            raw = (
                BseDailyBarProvider().request_official(session, request).encode("utf-8")
            )
        capture = capture_provider_payload(
            objects,
            provider="bse_official_kline_probe",
            operation="public_kline_probe",
            request=request,
            raw_payload=raw,
            payload_format="bse.companyEcharts.kline.raw_public_response.probe.v1",
            adapter_version="operation.bse.official_kline.public_probe.v1",
            started_at=started,
            completed_at=now(),
        )
        return [capture.capture_id]

    if venue == "SSE":
        request = sse.session_request(first.replace(day=1))
        end = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        request["params"]["endStopDate"] = min(through, end).strftime("%Y%m%d")
        provider = "sse_suspension"
    else:
        request = szse.session_request(through, keys[0].symbol)
        request["params"]["txtKsrq"] = (first - timedelta(days=30)).isoformat()
        provider = "szse_memo"

    ids = []
    for page in range(1, _MAX_PAGES + 1):
        if venue == "SSE":
            request["params"]["pageHelp.pageNo"] = str(page)
        capture = capture_notice(objects, provider, request, now)
        ids.append(capture.capture_id)
        if venue != "SSE":
            return ids
        body = json.loads(read_provider_raw_payload(objects, capture))
        count = body["pageHelp"]["pageCount"]
        if type(count) is not int or not 0 <= count <= _MAX_PAGES:
            raise ValueError("historical_status_page_limit")
        if page >= count:
            return ids
    raise ValueError("historical_status_page_limit")


def _open_start(venue, rows, day):
    """Return only the opening date of an unambiguous, still open notice."""
    if venue == "SSE":
        joined = adjacent_suspension_start(rows, date.fromisoformat(day))
        if joined is not None:
            return joined
        stamp = day.replace("-", "")
        relevant = [
            r
            for r in rows
            if r["controlType"] == "TR"
            and (not r["endStopDate"] or r["endStopDate"] >= stamp)
        ]
        if len(relevant) == 1:
            r = relevant[0]
            if (
                r["type"] == "LXTP"
                and not r["stopTime"]
                and not r["endStopDate"]
                and not r["endStopReason"]
                and r["startStopDate"] <= stamp
            ):
                return datetime.strptime(r["startStopDate"], "%Y%m%d").date()
    if venue == "SZSE" and len(rows) == 1:
        r = rows[0]
        if r["tpsj"] == "停牌" and r["tpkssj"].endswith(" 开市") and not r["fpkssj"]:
            return date.fromisoformat(r["tpkssj"].removesuffix(" 开市"))
    return None


def read_historical_status(objects, sessions, capture_ids, *, through=None):
    """Require a complete stable page set before consuming any positive facts."""
    venue, keys = _scope(sessions)
    if not isinstance(capture_ids, list) or not 1 <= len(capture_ids) <= (
        _MAX_PAGES if venue == "SSE" else 1
    ):
        raise ValueError("historical_status_capture_count_invalid")
    pages = []
    seen = set()
    identity = None
    markers = defaultdict(set)
    notices = defaultdict(list)
    for number, cid in enumerate(capture_ids, 1):
        ref = objects.resolve_ref(cid)
        if venue == "BSE":
            cap, request, values = read_bse_official_historical_activity(objects, ref)
        elif venue == "SZSE":
            cap, request, values = szse.read_szse_structured_suspension_status(
                objects, ref, selected_instruments=keys
            )
            notices[keys[0].symbol] = json.loads(
                read_provider_raw_payload(objects, cap)
            )[0]["data"]
        else:
            cap, request, values = sse.read_sse_structured_suspension_status(
                objects, ref, selected_instruments=keys
            )
            native = json.loads(cap.request_json)
            if "stock_master_symbols" in native:
                raise ValueError("historical_status_scoped_page")
            body = json.loads(read_provider_raw_payload(objects, cap))
            page = body["pageHelp"]
            current = request.start_date, request.end_date, page["total"]
            if (
                page["pageNo"] != number
                or max(1, page["pageCount"]) != len(capture_ids)
                or (identity is not None and identity != current)
            ):
                raise ValueError("historical_status_pagination_mismatch")
            identity = current
            for row in body["result"]:
                item = tuple(sorted(row.items()))
                if item in seen:
                    raise ValueError("historical_status_duplicate_row")
                seen.add(item)
                notices[row["productCode"]].append(row)
        if (
            set(request.instruments) != set(keys)
            or str(request.start_date) > min(sessions)
            or str(request.end_date) < max(sessions)
        ):
            raise ValueError("historical_status_request_mismatch")
        pages.append(cap)
        for d, names in sessions.items():
            for key, value in values.get(date.fromisoformat(d), {}).items():
                if key.symbol in names:
                    markers[d, key.symbol].add(value)
    if any("0" in flags and len(flags) > 1 for flags in markers.values()):
        raise ValueError("historical_status_conflicting_pages")
    results = {
        key: next(iter(flags)) for key, flags in markers.items() if len(flags) == 1
    }
    # A range without its resumption is still unknown. Preserve the start
    # separately for reconciliation against a verified later closing session.
    if through and request.end_date.isoformat() == through:
        for (day, symbol), flags in markers.items():
            if flags == {"unknown"}:
                since = _open_start(venue, notices[symbol], day)
                if since is not None and since.isoformat() <= day:
                    results[day, symbol] = since
    return pages, results
