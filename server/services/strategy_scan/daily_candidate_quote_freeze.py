"""Audited decision-window quotes for portfolio valuation and signal selection."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from datetime import datetime, timezone
from typing import Any, TypedDict
from zoneinfo import ZoneInfo

from core.types import AssetClass
from data.source_policy import MarketDataUseCase
from data.source_routing import preferred_legacy_provider
from server.ai_runtime.contracts import content_fingerprint
from server.services.account.valuation_snapshot import valuation_snapshot_from_row

DAILY_CANDIDATE_QUOTE_FREEZE_SCHEMA_VERSION = "karkinos.daily_candidate_quote_freeze.v1"
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
QuoteRefresher = Callable[..., Awaitable[Any]]


class QuoteSelectionGuard(TypedDict, total=False):
    expected_quote_selection_fingerprint: str
    expected_signal_selection_fingerprint: str
    prepared_scan: Mapping[str, Any]


def quote_selection_guard(prepared: Mapping[str, Any]) -> QuoteSelectionGuard:
    """Keep the exact full-scan check for older preparations and empty selections."""
    scope = prepared.get("quote_selection_fingerprint")
    if (
        scope
        and prepared.get("signal_selection_fingerprint")
        and prepared.get("selected_signals")
    ):
        guard: QuoteSelectionGuard = {
            "expected_quote_selection_fingerprint": str(scope)
        }
    else:
        guard = {
            "expected_signal_selection_fingerprint": str(
                prepared.get("signal_selection_fingerprint") or ""
            )
        }
    if prepared.get("preview_only") is True and scope:
        guard["prepared_scan"] = prepared
    return guard


class DailyCandidateQuoteFreezeService:
    """Publish each scoped stock refresh as its own audited quote batch."""

    def __init__(
        self,
        *,
        db: Any,
        state: Any,
        quote_refresher: QuoteRefresher,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        self._state = state
        self._quote_refresher = quote_refresher
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    async def refresh_holdings(
        self, *, decision_date: str, snapshot_id: str, capture_scope: str | None = None
    ) -> dict[str, Any]:
        """Refresh only stale or missing stocks from the published holding scope."""
        row = self._db.get_valuation_snapshot_sync(snapshot_id)
        if row is None:
            raise ValueError("holding_valuation_snapshot_missing")
        snapshot = valuation_snapshot_from_row(row)
        symbols = sorted(
            quote["symbol"]
            for quote in snapshot["quotes"]
            if quote.get("asset_type") == "stock"
            and quote.get("quote_status") in {"stale", "missing"}
        )
        if not symbols:
            return {"status": "not_required", "blockers": []}
        return await self._refresh(
            {
                "decision_date": decision_date,
                "source_valuation_snapshot_id": snapshot_id,
                "symbols": symbols,
                "capture_scope": capture_scope,
            },
            trigger="daily_candidate_holding_quote_refresh",
        )

    async def run_once(
        self, prepared_scan: Mapping[str, Any], *, capture_scope: str | None = None
    ) -> dict[str, Any]:
        decision_date = str(prepared_scan.get("decision_date") or "")
        symbols = sorted(
            {
                str(signal.get("symbol") or "")
                for signal in prepared_scan.get("selected_signals") or []
                if isinstance(signal, Mapping)
                and signal.get("direction") in {"buy", "sell"}
                and str(signal.get("symbol") or "")
            }
        )
        base = {
            "schema_version": DAILY_CANDIDATE_QUOTE_FREEZE_SCHEMA_VERSION,
            "decision_date": decision_date,
            "prepared_scan_input_fingerprint": prepared_scan.get("input_fingerprint"),
            "signal_selection_fingerprint": prepared_scan.get(
                "signal_selection_fingerprint"
            ),
            "symbols": symbols,
            "provider_contact_performed": False,
            "creates_oms_order": False,
            "submits_broker_order": False,
            "mutates_account_ledger": False,
            "changes_capital_authority": False,
        }
        if prepared_scan.get("quote_selection_fingerprint"):
            base["quote_selection_fingerprint"] = prepared_scan[
                "quote_selection_fingerprint"
            ]
        if capture_scope is not None:
            # A supplemental observation cannot reuse an earlier capture merely
            # because its selected signals and portfolio inputs happen to match.
            base["capture_scope"] = capture_scope
        if not symbols:
            return {
                **base,
                "status": (
                    "not_required"
                    if prepared_scan.get("status") != "blocked"
                    else "not_run"
                ),
                "blockers": (
                    []
                    if prepared_scan.get("status") != "blocked"
                    else ["prepared_strategy_scan_blocked"]
                ),
                "quote_results": [],
            }

        return await self._refresh(base, trigger="daily_candidate_signal_quote_freeze")

    async def _refresh(self, base: dict[str, Any], *, trigger: str) -> dict[str, Any]:
        decision_date = base["decision_date"]
        symbols = base["symbols"]
        prefix = (
            "daily_candidate_quote_freeze"
            if trigger == "daily_candidate_signal_quote_freeze"
            else trigger
        )
        run_id = f"{prefix}:{decision_date}:{content_fingerprint(base)[:16]}"
        existing = self._db.get_quote_fetch_run(run_id)
        if existing is not None:
            return self._read_existing(base, run_id, existing)

        started_at = self._clock().isoformat()
        try:
            runtime_config = getattr(self._state, "config", None)
            self._db.create_quote_fetch_run(
                run_id=run_id,
                started_at=started_at,
                trigger=trigger,
                provider=preferred_legacy_provider(
                    runtime_config,
                    MarketDataUseCase.REALTIME_QUOTES,
                ),
                asset_type=AssetClass.STOCK.value,
                symbol_count=len(symbols),
                status="running",
                metadata={
                    **base,
                    "run_id": run_id,
                    "requested_symbols": symbols,
                    "instrument_types": ["stock"] * len(symbols),
                },
            )

        except Exception:
            # A concurrent claimant can win the unique run ID after our read.
            existing = self._db.get_quote_fetch_run(run_id)
            if existing is None:
                raise
            return self._read_existing(base, run_id, existing)

        raw_results: list[dict[str, Any]] = []
        for symbol in symbols:
            try:
                raw = await self._quote_refresher(
                    self._state,
                    symbol,
                    AssetClass.STOCK,
                    fetch_run_id=run_id,
                )
                raw_results.append(_result_dict(raw, symbol=symbol))
            except Exception as exc:
                raw_results.append(
                    {
                        "symbol": symbol,
                        "status": "failed",
                        "error": f"{type(exc).__name__}:{exc}",
                    }
                )

        failed_symbols = sorted(
            {
                str(item.get("symbol") or "")
                for item in raw_results
                if item.get("status") != "refreshed"
            }
        )
        blockers = _refresh_result_blockers(
            raw_results=raw_results,
            decision_date=decision_date,
        )
        blockers = list(dict.fromkeys(blockers))
        status = "success" if not blockers else "failed"
        finished_at = self._clock().isoformat()
        finished = self._db.finish_quote_fetch_run(
            run_id=run_id,
            finished_at=finished_at,
            status=status,
            success_count=len(symbols) - len(failed_symbols),
            failure_count=len(failed_symbols),
            cache_hit_count=0,
            error_message=None if not blockers else ";".join(blockers),
            metadata={
                **base,
                "run_id": run_id,
                "raw_results": raw_results,
                "prepublication_blockers": blockers,
            },
        )
        if not isinstance(finished, Mapping) or finished.get("status") != "success":
            blockers.append("selected_quote_fetch_run_not_successful")
        verification = self._verify_persisted_quotes(
            symbols=symbols,
            decision_date=decision_date,
            expected_run_id=run_id,
        )
        blockers.extend(verification["blockers"])
        blockers = list(dict.fromkeys(blockers))
        return {
            **base,
            "run_id": run_id,
            "status": "complete" if not blockers else "blocked",
            "blockers": blockers,
            "quote_results": verification["quote_results"],
            "provider_contact_performed": True,
            "reused": False,
        }

    def _read_existing(
        self, base: dict[str, Any], run_id: str, existing: Mapping[str, Any]
    ) -> dict[str, Any]:
        """A capture scope has one writer. Only verified success can be reused."""
        if existing.get("status") == "success":
            verification = self._verify_persisted_quotes(
                symbols=base["symbols"],
                decision_date=base["decision_date"],
                expected_run_id=run_id,
            )
        else:
            reason = (
                "selected_quote_fetch_run_pending"
                if existing.get("status") == "running"
                else "selected_quote_fetch_run_not_successful"
            )
            verification = {"blockers": [reason], "quote_results": []}
        return {
            **base,
            **verification,
            "run_id": run_id,
            "status": "blocked" if verification["blockers"] else "complete",
            "reused": not verification["blockers"],
            "provider_contact_performed": False,
        }

    def _verify_persisted_quotes(
        self,
        *,
        symbols: list[str],
        decision_date: str,
        expected_run_id: str,
    ) -> dict[str, Any]:
        blockers: list[str] = []
        quote_results: list[dict[str, Any]] = []
        for symbol in symbols:
            row = self._db.get_latest_quote_sync(symbol, AssetClass.STOCK.value)
            if not isinstance(row, Mapping):
                blockers.append(f"selected_quote_missing:{symbol}")
                continue
            timestamp = _quote_timestamp(row)
            status = str(row.get("quote_status") or "")
            if timestamp is None or timestamp.date().isoformat() != decision_date:
                blockers.append(f"selected_quote_date_mismatch:{symbol}")
            if status not in {"live", "confirmed"}:
                blockers.append(f"selected_quote_not_trusted:{symbol}")
            if str(row.get("fetch_run_id") or "") != expected_run_id:
                blockers.append(f"selected_quote_run_mismatch:{symbol}")
            quote_results.append(
                {
                    "symbol": symbol,
                    "quote_timestamp": (
                        None if timestamp is None else timestamp.isoformat()
                    ),
                    "quote_status": status,
                    "provider_name": row.get("provider_name"),
                    "fetch_run_id": row.get("fetch_run_id"),
                }
            )
        return {
            "blockers": list(dict.fromkeys(blockers)),
            "quote_results": quote_results,
        }


def _result_dict(value: Any, *, symbol: str) -> dict[str, Any]:
    if isinstance(value, Mapping):
        return dict(value)
    dumper = getattr(value, "model_dump", None)
    if callable(dumper):
        return dict(dumper())
    return {"symbol": symbol, "status": "failed", "error": "invalid_result"}


def _refresh_result_blockers(
    *,
    raw_results: list[dict[str, Any]],
    decision_date: str,
) -> list[str]:
    blockers: list[str] = []
    for item in raw_results:
        symbol = str(item.get("symbol") or "")
        if item.get("status") != "refreshed":
            blockers.append(f"selected_quote_refresh_failed:{symbol}")
            continue
        timestamp = _quote_timestamp(item)
        if timestamp is None or timestamp.date().isoformat() != decision_date:
            blockers.append(f"selected_quote_date_mismatch:{symbol}")
    return list(dict.fromkeys(blockers))


def _quote_timestamp(row: Mapping[str, Any]) -> datetime | None:
    value = str(row.get("quote_timestamp") or row.get("timestamp") or "").strip()
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_SHANGHAI_TZ)
    return parsed.astimezone(_SHANGHAI_TZ)
