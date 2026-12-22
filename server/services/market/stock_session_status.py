"""Recover dated stock status independently of exchange membership and bar history."""

from __future__ import annotations

import json
import logging
from datetime import datetime, time, timedelta

from data.market.capture import read_provider_capture
from data.market.provider_requests import request_deferral
from data.providers.baostock import BaoStockDailyBarUnavailableError
from data.providers.eastmoney import read_official_stock_master_captures
from data.research_market_data import select_replayable_scoped_receipts
from data.storage.objects import ContentAddressedObjectStore
from data.store import require_stock_master_capture_evidence
from domain.instrument import observed_stock_session_exclusion
from server.market_request_policy import (
    BAOSTOCK_DENIAL_DELAY,
    BAOSTOCK_DENIED_CODE,
    latest_baostock_status,
)
from server.services.market.history import history_session_symbols

logger = logging.getLogger(__name__)


def _primary_capture(db, source, objects, day, now, details):
    previous, retry_at = latest_baostock_status(db)
    if retry_at and now < retry_at:
        details.update(
            {
                k: previous[k]
                for k in ("primary", "code", "retry_at", "failures")
                if k in previous
            }
        )
        details["cooling_down"] = True
        return None

    try:
        status = source.refresh_symbol_status(objects, trade_date=day)
    except (BaoStockDailyBarUnavailableError, OSError) as exc:
        deferred = request_deferral(exc)
        if deferred:
            denied = (
                deferred.endpoint == "baostock.login"
                and deferred.reason == "provider_permission_denied"
            )
            details.update(
                primary="access_denied" if denied else "unavailable",
                code=BAOSTOCK_DENIED_CODE if denied else None,
                retry_at=deferred.retry_at.astimezone(now.tzinfo).isoformat(),
                cooling_down=deferred.__cause__ is None,
            )
            return None
        code = getattr(exc, "provider_code", None)
        denied = code == BAOSTOCK_DENIED_CODE
        prior = previous.get("failures")
        failures = min(4, 1 + prior) if type(prior) is int and prior > 0 else 1
        delay = (
            BAOSTOCK_DENIAL_DELAY if denied else timedelta(hours=2 ** (failures - 1))
        )
        details.update(
            primary="access_denied" if denied else "unavailable",
            code=code,
            failures=failures,
            retry_at=(now + delay).isoformat(),
        )
        return None
    capture = read_provider_capture(objects, objects.resolve_ref(status))
    if (
        capture.provider != "baostock"
        or capture.operation != "query_all_stock"
        or capture.record_count is None
    ):
        raise ValueError("stock_master_status_source_invalid")
    if capture.record_count == 0:
        details.update(
            primary="pending", retry_at=(now + timedelta(hours=1)).isoformat()
        )
        return None
    details["primary"] = "received"
    return status


def _observed_symbols(store, day, provider):
    receipt = store.get_market_daily_ingestion_receipt(
        trade_date=day, provider_name=provider
    )
    if receipt is None:
        return None
    symbols = set(receipt["symbols"])
    scopes = store.list_market_daily_scoped_receipts(
        trade_date=day, provider_name=provider, verify=True
    )
    for scope in select_replayable_scoped_receipts([receipt], scopes):
        symbols.update(scope["symbols"])
    return symbols


def _unresolved(metadata, observed, day, refs):
    members = [item["symbol"] for item in metadata]
    missing = history_session_symbols(members, metadata, day) - observed
    for item in metadata:
        if item.get("trade_status") != "0":
            continue
        symbol = item["symbol"]
        if symbol in observed:
            raise ValueError("stock_master_traded_bar_conflicts_with_halt")
        if (
            item.get("status_session_date") == day
            and item.get("status_capture_id") in refs
        ):
            missing.discard(symbol)
    return missing


def _warn_if_due(db, day, now, details):
    missing = details.get("unresolved_count")
    denied = details.get("primary") == "access_denied"
    evening = now.date().isoformat() == day and now.time() >= time(21, 30)
    morning = now.date().isoformat() > day and time(8, 45) <= now.time() < time(9, 35)
    conflict = details.get("eastmoney", {}).get("status") == "conflict"
    if not (denied or conflict or (missing and (evening or morning))):
        return
    try:
        db.upsert_automation_alert_sync(
            alert_key=f"stock_session_status:{day}",
            category="stock_session_status",
            severity="warning",
            title="停复牌来源记录冲突"
            if conflict
            else "停复牌来源访问受限"
            if denied
            else "买入筛选所需的行情尚未完整",
            detail=f"{day} · 请在每日运行诊断中核对交易状态与日线缺口。",
            source="market_universe_sync",
            payload={"trade_date": day, **details},
        )
    except Exception:
        logger.warning(
            "Could not record stock status warning for %s", day, exc_info=True
        )


def refresh_session_status(
    *, db, store, source, daily_provider, snapshot, now, details
):
    """Keep the original roster. Publish a new snapshot only with replayable evidence."""
    day = snapshot["trade_date"]
    objects = ContentAddressedObjectStore(store._root / "research" / "objects")
    require_stock_master_capture_evidence(objects, snapshot)
    refs = list(snapshot["source_capture_ids"])
    captures = [
        read_provider_capture(objects, objects.resolve_ref(cid)) for cid in refs
    ]
    bao = next((c for c in captures if c.provider == "baostock"), None)
    observed = _observed_symbols(store, day, daily_provider)
    metadata = snapshot["member_metadata"]
    contacted = False
    changed = False
    if bao is None or not bao.record_count:
        status = _primary_capture(db, source, objects, day, now, details)
        contacted = not details.get("cooling_down")
        if status:
            if bao:
                refs.remove(bao.capture_id)
            refs.append(status)
            changed = True
            metadata, started, completed = read_official_stock_master_captures(
                objects, refs, trade_date=day
            )
    else:
        details["primary"] = "received"

    if observed is not None:
        gaps = _unresolved(metadata, observed, day, refs)
        # A prior page may cover only some of the gaps. Retain its facts
        # and query a separately scoped batch for the remaining instruments.
        supported = {s for s in gaps if s.startswith(("6", "00", "30"))}
        if supported:
            contacted = True
            extra, failures, comparison = source.capture_exchange_halts(
                objects, trade_date=day, symbols=supported
            )
            details["exchange_failures"] = failures
            details["eastmoney"] = comparison
            if extra:
                refs.extend(extra)
                changed = True
                metadata, started, completed = read_official_stock_master_captures(
                    objects, refs, trade_date=day
                )
                remaining = _unresolved(metadata, observed, day, refs)
                details["exchange_resolved_count"] = len(gaps - remaining)
                gaps = remaining
        # Acquisition covers listed stocks, including ST. Only the warning and
        # the existing screening projection depend on eligibility for new buys.
        screening = sorted(
            item["symbol"]
            for item in metadata
            if item["symbol"] in gaps
            and observed_stock_session_exclusion(
                item, item["symbol"], session=day, status_capture_ids=refs
            )
            in (None, "trading_state_unverified")
        )
        details.update(
            unresolved_count=len(screening),
            unresolved_symbols=screening[:8],
            market_unresolved_count=len(gaps),
            market_unresolved_symbols=sorted(gaps)[:8],
        )
    if changed:
        snapshot = store.save_market_universe_snapshot(
            trade_date=day,
            provider_name=snapshot["provider_name"],
            members=snapshot["members"],
            source_capture_ids=refs,
            source_metadata=metadata,
            capture_started_at=started,
            capture_completed_at=completed,
        )
    _warn_if_due(db, day, now, details)
    return snapshot, contacted
