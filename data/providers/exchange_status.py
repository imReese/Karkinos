"""Bounded exchange lookups for missing stock bars, replayed from original bytes."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass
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
    continuing: dict[str, date]
    all_markers: dict[str, str]


def _read(store, capture, day, keys) -> _ExchangePage:
    request = json.loads(capture.request_json)
    scoped = "stock_master_symbols" in request
    if capture.provider == "sse_suspension":
        request.pop("stock_master_symbols", None)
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
                body["result"], all_stocks, day, day, capture.started_at
            ).get(day, {})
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
    return _ExchangePage(
        observations,
        {s: d for s, d in starts.items() if d < day},
        {k.symbol: v for k, v in page_status.items()},
    )


def _matching_notices(store, comparison, day, pages):
    starts = {}
    markers = {}
    for page in pages.values():
        starts.update(page.continuing)
        markers.update(page.all_markers)
    records, ongoing = read_suspensions(store, comparison, day, set(markers))
    if conflicting_symbols(records, markers):
        raise ValueError("stock_master_trading_status_conflict")
    return {s for s, d in starts.items() if ongoing.get(s) == d}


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
        symbols = read_closing_status(store, batches[ids], day, eligible)
        for symbol in symbols:
            providers = [
                cid for cid, page in group.items() if symbol in page.continuing
            ]
            if len(providers) != 1 or symbol in confirmed:
                raise ValueError("stock_master_closing_binding_ambiguous")
            confirmed[symbol] = providers[0]
    if comparisons:
        raise ValueError("stock_master_closing_pair_required")
    return confirmed


def merge_exchange_halts(store, captures, trade_date, metadata, activity, close_checks):
    """Only complete, uncontradicted session facts may exclude a stock."""
    if not trade_date:
        raise ValueError("stock_master_status_session_missing")
    day = date.fromisoformat(str(trade_date))
    keys = tuple(InstrumentKey(s, InstrumentType.STOCK) for s in sorted(metadata))
    observed = activity.setdefault(day, {})
    if len({c.request_json for c in captures}) != len(captures):
        raise ValueError("stock_master_status_observation_duplicate")
    pages = {c.capture_id: _read(store, c, day, keys) for c in captures}
    confirmed = _closing_proofs(store, day, pages, close_checks)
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
    pages = {}
    markers = {}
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
            request={
                **request,
                "stock_master_symbols": sorted(s for s in symbols if s.startswith("6")),
            }
            if provider == "sse_suspension"
            else request,
            raw_payload=response.content,
            adapter_version=adapter,
            payload_format=fmt,
            started_at=started,
            completed_at=now(),
        )
        try:
            page = _read(store, capture, day, keys)
        except ValueError:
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
    if any(page.continuing for page in admitted.values()) and comparison["status"] in {
        "checked",
        "conflict",
    }:
        check = read_provider_capture(
            store, store.resolve_ref(comparison["capture_id"])
        )
        eligible = _matching_notices(store, check, day, admitted)
        # Keep one bounded request per feed. Later passes see only unresolved gaps.
        eligible = set(sorted(eligible)[:MAX_CLOSING_SYMBOLS])
        if eligible:
            notices = {
                cid
                for cid, page in admitted.items()
                if not eligible.isdisjoint(page.continuing)
            }
            notices.add(check.capture_id)
            closing = capture_closing_status(
                store, day, eligible, now, notice_ids=notices
            )
            comparison["closing_confirmed_count"] = len(eligible) if closing else 0
            if closing:
                refs.update(notices, closing)
    return sorted(refs), sorted(failures), comparison
