"""Bounded exchange lookups for missing stock bars, replayed from original bytes."""

from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime, timezone

from core.types import InstrumentKey, InstrumentType
from data.market.capture import (
    capture_provider_payload,
    read_provider_capture,
    read_provider_raw_payload,
)
from data.providers import sse_suspension as sse
from data.providers import szse_memo_suspension as szse
from data.providers.akshare_sdk import provider_network_env
from data.providers.closing_status import capture_closing_status, read_closing_status
from data.providers.eastmoney_suspension import compare_suspensions, read_suspensions

# One complete Shanghai page and at most five single-name Shenzhen notices.
# An oversized gap remains visible; never expand a provider outage into a crawl.
_MAX_SHENZHEN_REQUESTS = 5


def _read(store, capture, day, keys):
    request = json.loads(capture.request_json)
    if capture.provider == "sse_suspension":
        if request != sse.session_request(day):
            raise ValueError("stock_master_sse_status_request_invalid")
        _, _, statuses = sse.read_sse_structured_suspension_status(
            store, capture.capture_ref, selected_instruments=keys
        )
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
    # continuous notice starting before this session can use closing evidence.
    candidates = {k.symbol for k, v in observations.items() if v == "unknown"}
    starts = {}
    if capture.provider == "sse_suspension":
        counts = Counter(row["productCode"] for row in body["result"])
        for row in body["result"]:
            symbol = row["productCode"]
            if (
                symbol in candidates
                and counts[symbol] == 1
                and row["controlType"] == "TR"
                and row["type"] == "LXTP"
                and not row["stopTime"]
                and not row["endStopDate"]
                and not row["endStopReason"]
            ):
                starts[symbol] = datetime.strptime(
                    row["startStopDate"], "%Y%m%d"
                ).date()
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
    return observations, {s: d for s, d in starts.items() if d < day}


def _matching_notices(store, comparison, day, starts):
    _, ongoing = read_suspensions(store, comparison, day, set(starts))
    return {s for s, d in starts.items() if ongoing.get(s) == d}


def merge_exchange_halts(store, captures, trade_date, metadata, activity, close_checks):
    """Only complete, uncontradicted session facts may exclude a stock."""
    if not trade_date:
        raise ValueError("stock_master_status_session_missing")
    day = date.fromisoformat(str(trade_date))
    keys = tuple(InstrumentKey(s, InstrumentType.STOCK) for s in sorted(metadata))
    observed = activity.setdefault(day, {})
    pages = {}
    starts = {}
    for capture in captures:
        if capture.request_json in pages:
            raise ValueError("stock_master_status_observation_duplicate")
        observations, open_notices = _read(store, capture, day, keys)
        pages[capture.request_json] = (capture, observations)
        starts.update(open_notices)
    confirmed = set()
    if close_checks:
        comparisons = [c for c in close_checks if c.provider == "eastmoney"]
        if len(comparisons) != 1:
            raise ValueError("stock_master_comparison_required")
        eligible = _matching_notices(store, comparisons[0], day, starts)
        confirmed = read_closing_status(
            store, [c for c in close_checks if c.provider != "eastmoney"], day, eligible
        )
    for capture, observations in pages.values():
        if "0" not in observations.values() and not any(
            k.symbol in confirmed for k in observations
        ):
            raise ValueError("stock_master_no_full_day_halt")
        for key, status in observations.items():
            if status == "unknown" and key.symbol in confirmed:
                status = "0"
            previous = observed.get(key)
            if (
                previous is not None
                and previous != status
                and "0" in (previous, status)
            ):
                raise ValueError("stock_master_trading_status_conflict")
            if status == "0" and previous is None:
                observed[key] = "0"
                metadata[key.symbol].update(
                    trade_status="0",
                    status_session_date=day.isoformat(),
                    status_capture_id=capture.capture_id,
                )


def capture_exchange_halts(
    store, *, trade_date, symbols, clock=None, allow_closing=True
):
    """Return only captures with positive evidence. Absence never establishes status."""
    import requests

    day = date.fromisoformat(trade_date)
    now = clock or (lambda: datetime.now(timezone.utc))
    keys = tuple(InstrumentKey(s, InstrumentType.STOCK) for s in sorted(symbols))
    requests_to_make = []
    if any(s.startswith("6") for s in symbols):
        requests_to_make.append(
            (
                "sse_suspension",
                sse.session_request(day),
                "https://www.sse.com.cn/disclosure/dealinstruc/suspension/stock/",
                sse.SSE_STRUCTURED_SUSPENSION_ADAPTER_VERSION,
                sse.SSE_STRUCTURED_SUSPENSION_PAYLOAD_FORMAT,
            )
        )
    shenzhen = sorted(s for s in symbols if s.startswith(("00", "30")))
    for symbol in shenzhen[:_MAX_SHENZHEN_REQUESTS]:
        requests_to_make.append(
            (
                "szse_memo",
                szse.session_request(day, symbol),
                "https://www.szse.cn/disclosure/deal/memo/",
                szse.SZSE_MEMO_ADAPTER_VERSION,
                szse.SZSE_MEMO_PAYLOAD_FORMAT,
            )
        )
    proofs = {}
    starts = {}
    source_ids = {}
    markers = {}
    captures = []
    failures = set()
    for provider, request, referer, adapter, fmt in requests_to_make:
        started = now()
        try:
            with provider_network_env():
                response = requests.get(
                    **request, headers={"Referer": referer}, timeout=8
                )
                response.raise_for_status()
        except requests.RequestException:
            failures.add(provider)
            continue
        capture = capture_provider_payload(
            store,
            provider=provider,
            operation="suspension_status_probe",
            request=request,
            raw_payload=response.content,
            adapter_version=adapter,
            payload_format=fmt,
            started_at=started,
            completed_at=now(),
        )
        try:
            observations, open_notices = _read(store, capture, day, keys)
        except ValueError:
            failures.add(provider)
            continue
        captures.append(capture.capture_id)
        starts.update(open_notices)
        source_ids.update({s: capture.capture_id for s in open_notices})
        markers.update({key.symbol: value for key, value in observations.items()})
        confirmed = {key.symbol for key, value in observations.items() if value == "0"}
        if confirmed:
            proofs[capture.capture_id] = confirmed

    comparison = compare_suspensions(
        store, day=day, symbols=symbols, exchange_status=markers, clock=now
    )
    comparison["exchange_capture_ids"] = captures
    conflicts = set(comparison.get("conflicts", ()))
    # Admit only original, whole exchange captures. Never trim a conflicting
    # page or promote an open notice just because a second feed lists it.
    refs = [cid for cid, halted in proofs.items() if halted.isdisjoint(conflicts)]
    if allow_closing and starts and comparison["status"] == "checked":
        check = read_provider_capture(
            store, store.resolve_ref(comparison["capture_id"])
        )
        eligible = _matching_notices(store, check, day, starts)
        if eligible:
            closing = capture_closing_status(store, day, eligible, now)
            comparison["closing_confirmed_count"] = len(eligible) if closing else 0
            if closing:
                refs = sorted(
                    set(refs).union(
                        (source_ids[s] for s in eligible), closing, [check.capture_id]
                    )
                )
    return refs, sorted(failures), comparison
