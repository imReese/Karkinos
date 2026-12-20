"""Bounded exchange lookups for missing stock bars, replayed from original bytes."""

from __future__ import annotations

import json
from datetime import date, datetime, timezone

from core.types import InstrumentKey, InstrumentType
from data.market.capture import capture_provider_payload, read_provider_raw_payload
from data.providers import sse_suspension as sse
from data.providers import szse_memo_suspension as szse
from data.providers.akshare_sdk import provider_network_env
from data.providers.eastmoney_suspension import compare_suspensions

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
    return statuses.get(day, {})


def merge_exchange_halts(store, captures, trade_date, metadata, activity):
    """Only complete, uncontradicted session facts may exclude a stock."""
    if not trade_date:
        raise ValueError("stock_master_status_session_missing")
    day = date.fromisoformat(str(trade_date))
    keys = tuple(InstrumentKey(s, InstrumentType.STOCK) for s in sorted(metadata))
    observed = activity.setdefault(day, {})
    seen = set()
    for capture in captures:
        if capture.request_json in seen:
            raise ValueError("stock_master_status_observation_duplicate")
        seen.add(capture.request_json)
        observations = _read(store, capture, day, keys)
        if "0" not in observations.values():
            raise ValueError("stock_master_no_full_day_halt")
        for key, status in observations.items():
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


def capture_exchange_halts(store, *, trade_date, symbols, clock=None):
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
            observations = _read(store, capture, day, keys)
        except ValueError:
            failures.add(provider)
            continue
        captures.append(capture.capture_id)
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
    return refs, sorted(failures), comparison
