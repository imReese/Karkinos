"""Composition root for daily decision evidence automation."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from functools import partial
from time import perf_counter
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from data.dataset.reader import daily_bar_dataset_read_scope
from data.market_daily_store import daily_receipt_verification_scope
from server.contracts.content_identity import content_fingerprint
from server.projections.portfolio_read_snapshot import PortfolioReadSnapshotRejected
from server.services.account.valuation_snapshot import (
    is_asset_class_valuation_healthy,
    valuation_lane_status,
)
from server.services.automation.automation_control import AutomationControlService
from server.services.decision.daily_decision_evidence_contracts import (
    QuoteRefresher,
    StatePlanReader,
    StateRiskRunner,
)
from server.services.decision.daily_decision_evidence_orchestration import (
    InitialDailyCandidateReadConflict,
)
from server.services.decision.daily_decision_evidence_values import (
    object_dict,
    object_list,
)

if TYPE_CHECKING:
    from server.services.strategy_scan.daily_candidate_quote_freeze import (
        DailyCandidateQuoteFreezeService,
    )

logger = logging.getLogger(__name__)

_MARKET_REVISION_CONFLICT = (
    "persisted market facts changed while building the read snapshot"
)


def _is_initial_market_revision_conflict(exc: Exception) -> bool:
    if isinstance(exc, PortfolioReadSnapshotRejected):
        return str(exc) == _MARKET_REVISION_CONFLICT
    return (
        isinstance(exc, HTTPException)
        and exc.status_code == 503
        and exc.detail == _MARKET_REVISION_CONFLICT
    )


async def prepare_stock_valuation(
    state: Any,
    *,
    decision: dict[str, Any],
    plan: dict[str, Any],
    plan_reader: StatePlanReader,
    freezer: DailyCandidateQuoteFreezeService,
    capture_scope: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Establish usable stock equity before the first selection is fingerprinted."""
    portfolio = object_dict(object_dict(decision.get("summary")).get("portfolio"))
    decision_date = decision.get("decision_date")
    if (
        not decision_date
        or decision_date != plan.get("plan_date")
        or portfolio.get("fact_authority") != "persisted_valuation_snapshot"
        or not portfolio.get("valuation_snapshot_id")
        or not portfolio.get("ledger_fingerprint")
        or valuation_lane_status(portfolio, "stock") not in {"missing", "degraded"}
    ):
        return decision, plan

    refresh = await freezer.refresh_holdings(
        decision_date=decision_date,
        snapshot_id=portfolio["valuation_snapshot_id"],
        capture_scope=capture_scope,
    )
    if refresh["status"] == "not_required":
        return decision, plan
    if refresh["status"] != "complete":
        raise RuntimeError("daily_candidate_holding_quote_refresh_failed")

    # A completed fetch alone cannot establish account equity. Reopen the
    # published portfolio against the same ledger before preparing any signals.
    decision, plan = await plan_reader(state)
    updated = object_dict(object_dict(decision.get("summary")).get("portfolio"))
    if (
        decision.get("decision_date") != decision_date
        or plan.get("plan_date") != decision_date
        or updated.get("fact_authority") != "persisted_valuation_snapshot"
        or updated.get("ledger_fingerprint") != portfolio.get("ledger_fingerprint")
        or not is_asset_class_valuation_healthy(updated, "stock")
    ):
        raise RuntimeError("daily_candidate_holding_valuation_unavailable")
    return decision, plan


def build_daily_decision_evidence_automation_service(
    state: Any,
    *,
    plan_reader: StatePlanReader,
    risk_runner: StateRiskRunner,
    quote_refresher: QuoteRefresher,
    service_type: Callable[..., Any],
) -> Any:
    """Bind explicit application adapters to the background evidence service."""
    from server.services.strategy_scan.daily_candidate_quote_freeze import (
        DailyCandidateQuoteFreezeService,
        quote_selection_guard,
    )
    from server.services.strategy_scan.promoted_strategy_universe_scan import (
        PromotedStrategyUniverseScanService,
    )

    automation_controls = AutomationControlService(
        db=state.db,
        trading_controls=state.trading_controls,
    )
    runtime_config = getattr(state, "config", None)
    scanner = getattr(state, "scanner", None) or PromotedStrategyUniverseScanService(
        db=state.db,
        config=runtime_config,
        data_store=getattr(state, "data_store", None),
        safety_gate_reader=automation_controls.get_status,
    )
    quote_freezer = DailyCandidateQuoteFreezeService(
        db=state.db,
        state=state,
        quote_refresher=quote_refresher,
    )
    scan_cache: dict[tuple[object, ...], dict[str, Any]] = {}
    initial_read_pending = True

    async def read_plan() -> tuple[dict[str, Any], dict[str, Any]]:
        with daily_bar_dataset_read_scope(), daily_receipt_verification_scope():
            nonlocal initial_read_pending
            read_started = perf_counter()
            try:
                decision, trading_plan = await plan_reader(state)
            except Exception as exc:
                if initial_read_pending and _is_initial_market_revision_conflict(exc):
                    raise InitialDailyCandidateReadConflict() from exc
                raise
            # All later reads may follow scan, quote, action, or risk writes. Only
            # failure of this first raw read can safely restart the whole cycle.
            if initial_read_pending:
                initial_read_pending = False
                decision, trading_plan = await prepare_stock_valuation(
                    state,
                    decision=decision,
                    plan=trading_plan,
                    plan_reader=plan_reader,
                    freezer=quote_freezer,
                )
            decision_date = str(decision.get("decision_date") or "")
            plan_date = str(trading_plan.get("plan_date") or "")
            if decision_date and decision_date == plan_date:
                portfolio = object_dict(
                    object_dict(decision.get("summary")).get("portfolio")
                )
                promotion_state_identity = promoted_strategy_state_cache_identity(
                    state.db
                )
                cache_key = promoted_scan_cache_key(
                    decision_date,
                    portfolio,
                    promotion_state_identity=promotion_state_identity,
                )
                cached = scan_cache.get(cache_key)
                if cached is not None:
                    cached_blockers = await asyncio.to_thread(
                        scanner.current_input_blockers,
                        scan=cached["scan"],
                        portfolio_summary=portfolio,
                    )
                    scan_status = str(cached["scan"].get("status") or "")
                    if scan_status in {"completed", "completed_no_signal"}:
                        if cached_blockers:
                            cached = None
                    elif any(
                        item.startswith("promoted_strategy_scan_current_")
                        for item in cached_blockers
                    ):
                        cached = None
                if cached is None:
                    scan_started = perf_counter()
                    prepared = await asyncio.to_thread(
                        scanner.run_once,
                        decision_date=decision_date,
                        portfolio_summary=portfolio,
                        persist_actions=False,
                    )
                    freeze_started = perf_counter()
                    quote_freeze = await quote_freezer.run_once(prepared)
                    quotes_ready = perf_counter()
                    decision, trading_plan = await plan_reader(state)
                    final_portfolio = object_dict(
                        object_dict(decision.get("summary")).get("portfolio")
                    )
                    quote_blockers = [
                        f"daily_candidate_quote_freeze:{item}"
                        for item in quote_freeze.get("blockers") or []
                    ]
                    final_started = perf_counter()
                    final_scan = await asyncio.to_thread(
                        partial(scanner.run_once, **quote_selection_guard(prepared)),
                        decision_date=decision_date,
                        portfolio_summary=final_portfolio,
                        additional_blockers=quote_blockers,
                    )
                    final_finished = perf_counter()
                    decision, trading_plan = await plan_reader(state)
                    final_portfolio = object_dict(
                        object_dict(decision.get("summary")).get("portfolio")
                    )
                    final_input_blockers = await asyncio.to_thread(
                        scanner.current_input_blockers,
                        scan=final_scan,
                        portfolio_summary=final_portfolio,
                    )
                    # Local timings only: keep wall-clock observations out of
                    # replay identities and the financial decision itself.
                    logger.info(
                        "Daily decision read %s: initial=%.3fs prepare=%.3fs "
                        "quotes=%.3fs reprice=%.3fs final_scan=%.3fs review=%.3fs",
                        decision_date,
                        scan_started - read_started,
                        freeze_started - scan_started,
                        quotes_ready - freeze_started,
                        final_started - quotes_ready,
                        final_finished - final_started,
                        perf_counter() - final_finished,
                    )
                    if final_input_blockers:
                        final_scan = {
                            **final_scan,
                            "status": "blocked",
                            "normal_no_signal": False,
                            "blockers": list(
                                dict.fromkeys(
                                    [
                                        *list(final_scan.get("blockers") or []),
                                        *final_input_blockers,
                                    ]
                                )
                            ),
                        }
                    cached = {
                        "scan": final_scan,
                        "quote_freeze": quote_freeze,
                    }
                    if final_scan.get("status") in {
                        "completed",
                        "completed_no_signal",
                        "blocked",
                    }:
                        final_promotion_state_identity = (
                            promoted_strategy_state_cache_identity(state.db)
                        )
                        if final_promotion_state_identity == promotion_state_identity:
                            scan_cache[
                                promoted_scan_cache_key(
                                    decision_date,
                                    final_portfolio,
                                    promotion_state_identity=(
                                        final_promotion_state_identity
                                    ),
                                )
                            ] = cached
                decision = bind_promoted_strategy_scan(
                    decision,
                    cached["scan"],
                    quote_freeze=cached["quote_freeze"],
                )
            return decision, trading_plan

    async def run_risk() -> dict[str, Any]:
        return await risk_runner(state)

    return service_type(
        db=state.db,
        trading_controls=state.trading_controls,
        notifier=state.notifier,
        plan_reader=read_plan,
        risk_runner=run_risk,
    )


def bind_promoted_strategy_scan(
    decision_payload: dict[str, Any],
    scan: dict[str, Any],
    *,
    quote_freeze: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach one persisted scanner projection to the in-memory decision read."""

    decision = dict(decision_payload)
    summary = object_dict(decision.get("summary"))
    status = str(scan.get("status") or "blocked")
    blockers = [str(item) for item in scan.get("blockers") or [] if str(item)]
    summary["promoted_strategy_universe_scan"] = {
        "schema_version": scan.get("schema_version"),
        "run_id": scan.get("run_id"),
        "status": status,
        "decision_date": scan.get("decision_date"),
        "market_date": scan.get("market_date"),
        "input_fingerprint": scan.get("input_fingerprint"),
        "output_fingerprint": scan.get("output_fingerprint"),
        "active_strategy_count": len(scan.get("strategy_bindings") or []),
        "selected_signal_count": int(scan.get("selected_signal_count") or 0),
        "normal_no_signal": scan.get("normal_no_signal") is True,
        "blockers": blockers,
        "provider_contact_performed": False,
        "creates_oms_order": False,
        "submits_broker_order": False,
        "changes_capital_authority": False,
    }
    if quote_freeze is not None:
        summary["daily_candidate_quote_freeze"] = {
            "schema_version": quote_freeze.get("schema_version"),
            "run_id": quote_freeze.get("run_id"),
            "status": quote_freeze.get("status"),
            "decision_date": quote_freeze.get("decision_date"),
            "symbols": list(quote_freeze.get("symbols") or []),
            "blockers": list(quote_freeze.get("blockers") or []),
            "provider_contact_performed": quote_freeze.get("provider_contact_performed")
            is True,
            "creates_oms_order": False,
            "submits_broker_order": False,
            "changes_capital_authority": False,
        }
    decision["summary"] = summary
    if not object_list(decision.get("candidates")):
        if status == "completed_no_signal":
            decision["no_action_reasons"] = [
                "full_market_scan_completed_without_strategy_signal"
            ]
        elif blockers:
            decision["no_action_reasons"] = [
                f"promoted_strategy_universe_scan:{item}" for item in blockers
            ]
    return decision


def promoted_scan_cache_key(
    decision_date: str,
    portfolio: dict[str, Any],
    *,
    promotion_state_identity: str = "",
) -> tuple[object, ...]:
    ledger_fingerprint = portfolio.get("ledger_fingerprint")
    if ledger_fingerprint is not None:
        return (
            decision_date,
            promotion_state_identity,
            int(portfolio.get("ledger_cutoff_id") or 0),
            str(ledger_fingerprint),
            portfolio.get("valuation_status"),
        )
    return (
        decision_date,
        promotion_state_identity,
        portfolio.get("valuation_snapshot_id"),
        portfolio.get("ledger_cutoff_id"),
        portfolio.get("ledger_fingerprint"),
        portfolio.get("quote_set_fingerprint"),
        portfolio.get("valuation_status"),
        portfolio.get("total_equity"),
    )


def promoted_strategy_state_cache_identity(db: Any) -> str:
    """Fingerprint the promoted AI strategy set that one scan will consume."""

    reader = getattr(db, "list_strategy_promotion_states_sync", None)
    rows = reader() if callable(reader) else []
    promoted = sorted(
        (
            dict(row)
            for row in rows
            if str(row.get("strategy_id") or "").startswith("ai_formula_shadow:")
            and str(row.get("stage") or "") == "paper_shadow"
        ),
        key=lambda row: str(row.get("strategy_id") or ""),
    )
    from server.services.decision.recommendation_publication import (
        publication_source_blocker,
    )

    return "sha256:" + content_fingerprint(
        {
            "states": promoted,
            "current_publication_eligibility": [
                {
                    "strategy_id": row["strategy_id"],
                    "blocker": publication_source_blocker(db, row),
                }
                for row in promoted
            ],
        }
    )
