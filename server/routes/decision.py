"""Decision platform HTTP routes — /api/decision/*."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from data.dataset.reader import daily_bar_dataset_read_scope
from server.ai_runtime.store import IdempotencyConflict
from server.services.decision import decision_application
from server.services.decision.quality import (
    DecisionQualityCaptureRejected,
    DecisionQualityCaptureRequest,
    DecisionQualityService,
    DecisionQualityStore,
    DecisionQualityTargetDrift,
)


class DecisionQualityCaptureBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=1, max_length=256)
    captured_by: str = Field(min_length=1, max_length=128)
    expected_target_fingerprint: str = Field(min_length=64, max_length=64)
    confirmation: Literal[
        "capture_decision_quality_evidence_without_financial_or_trading_authority"
    ]


def create_router() -> APIRouter:
    router = APIRouter(prefix="/api/decision", tags=["decision"])

    @router.get("/today")
    async def get_today_decision(include_plan: bool = False) -> dict[str, Any]:
        from server.dependencies import get_app_state
        from server.services.decision.decision_projection import (
            daily_screening_view,
            suppress_unverified_daily_scan_candidates,
        )

        state = get_app_state()
        if include_plan:
            # Keep the screening and its manual review on one account read.
            payload, portfolio = await _trading_plan_inputs(state)
            plan = await asyncio.to_thread(
                _build_daily_trading_plan_for_state, state, payload, portfolio
            )
            return {**daily_screening_view(payload), "trading_plan": plan}
        return daily_screening_view(
            suppress_unverified_daily_scan_candidates(
                await _today_decision_payload(state)
            )
        )

    @router.get("/quality")
    async def get_decision_quality() -> dict[str, Any]:
        """Project the current target and captured North Star history."""
        from server.dependencies import get_app_state

        try:
            state = get_app_state()
            payload = await _today_decision_payload(state)
            service = _decision_quality_service(state)
            view = await asyncio.to_thread(service.view, payload)
            return view.to_dict()
        except Exception as exc:
            _raise_decision_quality_http_error(exc)

    @router.post("/quality/capture")
    async def capture_decision_quality(
        body: DecisionQualityCaptureBody,
    ) -> dict[str, Any]:
        """Append one evidence-bound daily quality snapshot."""
        from server.dependencies import get_app_state

        try:
            state = get_app_state()
            payload = await _today_decision_payload(state)
            service = _decision_quality_service(state)
            result = await asyncio.to_thread(
                service.capture,
                payload,
                DecisionQualityCaptureRequest(
                    idempotency_key=body.idempotency_key,
                    captured_by=body.captured_by,
                    expected_target_fingerprint=body.expected_target_fingerprint,
                    confirmation=body.confirmation,
                ),
            )
            return result.to_dict()
        except Exception as exc:
            _raise_decision_quality_http_error(exc)

    @router.get("/quality/snapshots/{snapshot_id}")
    async def get_decision_quality_snapshot(snapshot_id: str) -> dict[str, Any]:
        """Read one immutable capture together with its audit replay."""
        from server.dependencies import get_app_state

        try:
            service = _decision_quality_service(get_app_state())
            return await asyncio.to_thread(service.get, snapshot_id)
        except Exception as exc:
            _raise_decision_quality_http_error(exc)

    @router.get("/quality/snapshots/{snapshot_id}/replay")
    async def replay_decision_quality_snapshot(snapshot_id: str) -> dict[str, Any]:
        """Verify the append-only capture event chain."""
        from server.dependencies import get_app_state

        try:
            service = _decision_quality_service(get_app_state())
            replay = await asyncio.to_thread(service.replay, snapshot_id)
            return replay.to_dict()
        except Exception as exc:
            _raise_decision_quality_http_error(exc)

    @router.get("/recommendation-scorecard")
    async def get_recommendation_scorecard() -> dict[str, Any]:
        from server.dependencies import get_app_state
        from server.persistence.daily_candidate_outcome_store import (
            CandidateOutcomeStoreUnavailable,
        )
        from server.services.decision.recommendation_scorecard import (
            recommendation_scorecard,
        )

        state = get_app_state()
        try:
            return await asyncio.to_thread(
                recommendation_scorecard, state.db, state.config
            )
        except (LookupError, ValueError, CandidateOutcomeStoreUnavailable) as exc:
            raise HTTPException(
                status_code=503, detail="recommendation_scorecard_unavailable"
            ) from exc

    @router.get("/daily-reports")
    async def list_daily_reports(
        limit: int = 20, offset: int = 0, summary_only: bool = False
    ) -> dict[str, Any]:
        """Read persisted results for verified trading days, including missing days."""
        from server.dependencies import get_app_state
        from server.services.decision.daily_decision_report import (
            list_daily_decision_reports,
        )

        try:
            return await asyncio.to_thread(
                list_daily_decision_reports,
                get_app_state().db,
                limit=limit,
                offset=offset,
                summary_only=summary_only,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.get("/daily-reports/{report_date}")
    async def get_daily_report(
        report_date: str,
        blocked_limit: int | None = None,
        blocked_offset: int = 0,
        compare_priority: bool = False,
    ) -> dict[str, Any]:
        """Read the exact frozen sources for one verified trading day."""
        from server.dependencies import get_app_state
        from server.services.decision.daily_decision_report import (
            get_daily_decision_report,
        )
        from server.services.decision.daily_ticket_review import add_ticket_observations
        from server.services.decision.ticket_analysis import add_ticket_analysis
        from server.services.strategy_scan.daily_candidate_outcomes import (
            evaluate_daily_candidate_outcomes,
        )

        try:
            state = get_app_state()
            db = state.db
            report = await asyncio.to_thread(
                get_daily_decision_report,
                db,
                report_date,
                blocked_limit=blocked_limit,
                blocked_offset=blocked_offset,
            )
            outcomes = await asyncio.to_thread(
                evaluate_daily_candidate_outcomes,
                db,
                report,
                config=getattr(state, "config", None),
                compare_priority=compare_priority,
            )
            observed_at = datetime.now(timezone.utc)
            await asyncio.to_thread(add_ticket_observations, db, report, observed_at)
            await asyncio.to_thread(
                add_ticket_analysis, db, report, outcomes, observed_at
            )
            return {**report, "candidate_outcomes": outcomes}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except LookupError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @router.get("/ticket-review")
    async def get_ticket_review() -> dict[str, Any]:
        """Return the published ticket while account review is still pending."""
        from server.dependencies import get_app_state

        return await asyncio.to_thread(_today_ticket_review, get_app_state())

    @router.get("/trading-plan")
    async def get_daily_trading_plan() -> dict[str, Any]:
        from server.dependencies import get_app_state

        state = get_app_state()
        decision_payload, portfolio_context = await _trading_plan_inputs(state)
        return await asyncio.to_thread(
            _build_daily_trading_plan_for_state,
            state,
            decision_payload,
            portfolio_context,
        )

    @router.get("/research-simulation-preview")
    async def get_research_simulation_preview() -> dict[str, Any]:
        from server.dependencies import get_app_state

        state = get_app_state()
        decision_payload, portfolio_context = await _trading_plan_inputs(state)
        plan = await asyncio.to_thread(
            _build_daily_trading_plan_for_state,
            state,
            decision_payload,
            portfolio_context,
            include_research_simulation_preview=True,
        )
        return plan["research_simulation_preview"]

    @router.post("/pre-trade-risk/batch")
    async def run_batch_pre_trade_risk() -> dict[str, Any]:
        from server.dependencies import get_app_state

        return await run_batch_pre_trade_risk_for_state(get_app_state())

    @router.get("/intraday")
    async def get_intraday_decision() -> dict[str, Any]:
        from server.dependencies import get_app_state

        return await decision_application.intraday_decision_payload(get_app_state())

    return router


def _decision_quality_service(state: Any) -> DecisionQualityService:
    db = getattr(state, "db", None)
    path = getattr(db, "_path", None)
    if db is None or path is None:
        raise DecisionQualityCaptureRejected("database is not initialized")
    return DecisionQualityService(
        store=DecisionQualityStore(Path(path)),
        now=lambda: datetime.now(timezone.utc).isoformat(),
    )


async def _trading_plan_inputs(state: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    from server.services.decision.decision_projection import (
        suppress_unverified_daily_scan_candidates,
    )

    context = await asyncio.to_thread(_decision_portfolio_context, state)
    decision = await _today_decision_payload(state, portfolio_context=context)
    return suppress_unverified_daily_scan_candidates(decision), context


def _notification_status(state: Any) -> dict[str, str | bool]:
    from notification.notifier import notification_configuration_status

    config = getattr(getattr(state, "config", None), "notification", None) or {}
    status = notification_configuration_status(config)
    if status["type"] != "console":
        status["intraday_ticket_alerts"] = config.get("intraday_ticket_alerts") is True
    return status


def _today_ticket_review(state: Any) -> dict[str, Any]:
    from server.services.decision.daily_ticket_review import published_ticket_summary
    from server.services.market.asset_metadata import resolve_asset_metadata

    result = published_ticket_summary(state.db, datetime.now(timezone.utc))
    result["notification"] = _notification_status(state)
    if review := result["ticket_review"]:
        for item in review["entries"]:
            item["display_name"] = resolve_asset_metadata(
                state, item["symbol"], asset_class="stock"
            ).display_name
    return result


def _build_daily_trading_plan_for_state(
    state: Any,
    decision_payload: dict[str, Any],
    portfolio_context: dict[str, Any],
    *,
    include_research_simulation_preview: bool = False,
) -> dict[str, Any]:
    from server.services.decision.daily_decision_policy_gates import (
        manual_review_deadline,
    )
    from server.services.decision.daily_ticket_review import current_ticket_review
    from server.services.decision.plan import (
        apply_account_review,
        build_daily_trading_plan,
    )
    from server.services.research.daily_research_operation_preview import (
        resolve_latest_verified_research_operation_preview,
    )
    from server.services.research.instruments import (
        build_research_operation_instruments,
    )

    research_operation_preview = resolve_latest_verified_research_operation_preview(
        getattr(state, "db", None),
        plan_date=str(decision_payload.get("decision_date") or "") or None,
    )
    plan = build_daily_trading_plan(
        decision_payload=decision_payload,
        config=getattr(state, "config", None),
        positions=_trading_plan_positions(
            state,
            portfolio_context=portfolio_context,
        ),
        research_operation_preview=research_operation_preview,
    )
    from server.projections.account_action_recommendation import (
        build_account_action_recommendation,
        resolve_account_strategy_context,
        resolve_historical_research_comparison,
        resolve_latest_verified_promoted_strategy_scan,
    )
    from server.services.market.asset_metadata import resolve_asset_metadata

    promoted_scan = resolve_latest_verified_promoted_strategy_scan(
        getattr(state, "db", None),
        decision_date=str(decision_payload.get("decision_date") or ""),
    )
    current_blockers, current_fingerprint = _current_account_action_evidence(
        state,
        decision_payload=decision_payload,
        trading_plan=plan,
        promoted_scan=promoted_scan,
    )
    if include_research_simulation_preview:
        plan["research_simulation_preview"] = _research_simulation_preview_for_state(
            state,
            decision_payload=decision_payload,
            trading_plan=plan,
            portfolio_context=portfolio_context,
        )
    plan = apply_account_review(plan, current_blockers)
    plan["review_expires_at"] = manual_review_deadline(plan)
    plan["account_action_recommendation"] = build_account_action_recommendation(
        decision_payload=decision_payload,
        trading_plan=plan,
        promoted_scan=promoted_scan,
        current_evidence_blockers=current_blockers,
        current_evidence_fingerprint=current_fingerprint,
        strategy_context=resolve_account_strategy_context(
            getattr(state, "db", None),
            promoted_scan,
            reviewed_candidates=decision_payload.get("candidates") or (),
        ),
        display_name_resolver=lambda symbol, asset_class: (
            resolve_asset_metadata(state, symbol, asset_class=asset_class).display_name
        ),
    )
    plan["historical_research_comparison"] = resolve_historical_research_comparison(
        getattr(state, "db", None)
    )
    plan["research_operation_instruments"] = build_research_operation_instruments(
        getattr(state, "db", None),
        plan.get("research_operation_preview"),
    )
    plan["notification"] = _notification_status(state)
    plan["buy_screening"] = promoted_scan.get("buy_screening")
    plan["ticket_review"] = current_ticket_review(
        getattr(state, "db", None),
        plan["plan_date"],
        promoted_scan,
        datetime.now(timezone.utc),
    )
    return plan


def _research_simulation_preview_for_state(
    state: Any,
    *,
    decision_payload: dict[str, Any],
    trading_plan: dict[str, Any],
    portfolio_context: dict[str, Any],
) -> dict[str, Any]:
    """Bind a read-only research projection to this request's account facts."""
    from decimal import Decimal

    from server.composition.ai_application_services import (
        build_strategy_research_read_service,
    )
    from server.projections.account_action_recommendation import (
        build_research_simulation_action_preview,
    )
    from server.services.account.account_board_permissions import (
        resolve_board_buy_permissions,
    )
    from server.services.decision.daily_decision_policy_gates import (
        build_daily_candidate_base_gate,
    )
    from server.services.decision.decision_portfolio_projection import (
        position_market_value,
    )
    from server.services.market.asset_metadata import resolve_asset_metadata
    from server.services.market.calendar import project_market_session

    pointer = getattr(
        getattr(state, "config", None), "research_simulation_source", None
    )
    source = (
        build_strategy_research_read_service(state).resolve_research_simulation_source(
            pointer
        )
        if pointer is not None
        else {
            "status": "unavailable",
            "blockers": ["research_simulation_source_not_configured"],
        }
    )
    gate = build_daily_candidate_base_gate(
        decision_payload=decision_payload,
        trading_plan=trading_plan,
        plan_date=str(decision_payload.get("decision_date") or ""),
    )
    blockers = list(gate["gate_blockers"]["account_truth"])
    summary = decision_payload.get("summary") or {}
    portfolio = summary.get("portfolio") or {}
    snapshot = portfolio_context.get("valuation_snapshot") or {}
    if (
        portfolio_context.get("authority") != "persisted_valuation_snapshot"
        or snapshot.get("status") != "complete"
        or snapshot.get("snapshot_id") != portfolio.get("valuation_snapshot_id")
        or snapshot.get("ledger_cutoff_id") != portfolio.get("ledger_cutoff_id")
    ):
        blockers.append("research_current_valuation_binding_mismatch")
    positions = _trading_plan_positions(state, portfolio_context=portfolio_context)
    values = {}
    for symbol in portfolio.get("symbols") or []:
        if symbol in positions:
            value = position_market_value(positions[symbol])
            if value is not None:
                values[symbol] = Decimal(str(value))
    session = project_market_session(getattr(state, "db", None))
    market_inputs: dict[str, Any] = {}
    if source.get("status") == "ready" and not blockers:
        from server.services.research.datasets import (
            resolve_research_simulation_market_inputs,
        )

        resolved = resolve_research_simulation_market_inputs(state, source, session)
        market_inputs = resolved["kwargs"]
        blockers.extend(resolved["blockers"])
    target = market_inputs.get("target_market_date")
    return build_research_simulation_action_preview(
        research_source=source,
        decision_payload=decision_payload,
        account_fact_blockers=list(dict.fromkeys(blockers)),
        positions=positions,
        position_values=values,
        target_board_buy_permissions=resolve_board_buy_permissions(
            getattr(state, "config", None), target
        )
        if target
        else None,
        market_session=session,
        display_name_resolver=lambda symbol, asset_class: (
            resolve_asset_metadata(state, symbol, asset_class=asset_class).display_name
        ),
        **market_inputs,
    )


@daily_bar_dataset_read_scope(join_existing=True)
def _current_account_action_evidence(
    state: Any,
    *,
    decision_payload: dict[str, Any],
    trading_plan: dict[str, Any],
    promoted_scan: dict[str, Any],
) -> tuple[list[str], str]:
    from server.services.decision.daily_decision_evidence_identity import (
        evidence_fingerprint,
    )
    from server.services.decision.daily_decision_policy_gates import (
        current_account_action_evidence_blockers,
        has_unallocated_ticket_buy,
        manual_quote_blockers,
    )

    additional_blockers: list[str] = []
    qualification_blockers, qualification_fingerprint = (
        _current_shadow_qualification_evidence(
            state,
            promoted_scan=promoted_scan,
        )
    )
    additional_blockers.extend(qualification_blockers)
    # A rejected saved scan cannot become actionable through a page read.
    # Keep its recorded blockers without replaying the full market to deny it again.
    if promoted_scan.get("verified") is not True and trading_plan.get(
        "manual_ready_count"
    ):
        additional_blockers.append("verified_promoted_strategy_scan_unavailable")
    elif promoted_scan.get("status") == "blocked":
        additional_blockers.append("promoted_strategy_scan_current_inputs_not_replayed")
    price_blockers = manual_quote_blockers(trading_plan, datetime.now(timezone.utc))
    additional_blockers.extend(price_blockers)
    unallocated = has_unallocated_ticket_buy(decision_payload, promoted_scan)
    if unallocated:
        additional_blockers.append("reserved_buy_unallocated")
    if price_blockers or unallocated:
        # There is no valid review to admit. Preserve the signal, but do
        # not claim current portfolio eligibility without a full replay.
        additional_blockers.append("promoted_strategy_scan_current_inputs_not_replayed")
    elif promoted_scan.get("verified") is True and promoted_scan.get("status") in {
        "completed",
        "completed_no_signal",
    }:
        try:
            summary = decision_payload.get("summary") or {}
            additional_blockers.extend(
                decision_application.review_scan_inputs(
                    state, promoted_scan, dict(summary.get("portfolio") or {})
                )
            )
        except Exception:
            additional_blockers.append(
                "promoted_strategy_scan_current_evidence_unavailable"
            )
        additional_blockers.extend(
            manual_quote_blockers(trading_plan, datetime.now(timezone.utc))
        )
    blockers = current_account_action_evidence_blockers(
        decision_payload=decision_payload,
        trading_plan=trading_plan,
        additional_blockers=additional_blockers,
    )
    decision_plan_fingerprint = evidence_fingerprint(decision_payload, trading_plan)
    if not qualification_fingerprint:
        return blockers, decision_plan_fingerprint

    from server.contracts.content_identity import content_fingerprint

    return blockers, content_fingerprint(
        {
            "decision_plan_fingerprint": decision_plan_fingerprint,
            "qualification_evidence_fingerprint": qualification_fingerprint,
        }
    )


def _current_shadow_qualification_evidence(
    state: Any,
    *,
    promoted_scan: dict[str, Any],
) -> tuple[list[str], str | None]:
    """Explain an exact current qualification failure without replacing a strategy."""

    if promoted_scan.get("verified") is True and promoted_scan.get("strategy_bindings"):
        return [], None
    db = getattr(state, "db", None)
    promotion_reader = getattr(db, "list_strategy_promotion_states_sync", None)
    if callable(promotion_reader):
        try:
            active_promotions = promotion_reader() or []
        except (OSError, RuntimeError, TypeError, ValueError):
            active_promotions = []
        from server.services.research.strategy_promotion_pipeline import (
            AI_SHADOW_STRATEGY_PREFIX,
        )

        if any(
            str(item.get("strategy_id") or "").startswith(AI_SHADOW_STRATEGY_PREFIX)
            and item.get("stage") == "paper_shadow"
            for item in active_promotions
            if isinstance(item, dict)
        ):
            return [], None

    try:
        from server.composition.ai_application_services import (
            build_shadow_research_read_service,
        )

        status = build_shadow_research_read_service(state).qualification_status()
    except (OSError, RuntimeError, TypeError, ValueError):
        return [], None

    attempt = status.get("latest_qualification_attempt")
    if isinstance(attempt, dict):
        blockers = _qualification_reason_codes(attempt)
        fingerprint = str(attempt.get("evidence_fingerprint") or "") or None
        return blockers, fingerprint

    outcome = status.get("research_outcome")
    outcome = outcome if isinstance(outcome, dict) else {}
    qualification_run_id = str(outcome.get("qualification_run_id") or "")
    runs = status.get("qualification_runs")
    current_run = next(
        (
            item
            for item in runs or []
            if isinstance(item, dict)
            and item.get("qualification_run_id") == qualification_run_id
        ),
        None,
    )
    if current_run is not None and current_run.get("status") in {
        "blocked",
        "failed",
    }:
        from server.contracts.content_identity import content_fingerprint

        blockers = _qualification_reason_codes(current_run)
        fingerprint = content_fingerprint(
            {
                "qualification_run_id": qualification_run_id,
                "input_fingerprint": current_run.get("input_fingerprint"),
                "selection_fingerprint": current_run.get("selection_fingerprint"),
                "status": current_run.get("status"),
                "blockers": blockers,
            }
        )
        return blockers, fingerprint

    if outcome.get("account_qualification_status") == "not_evaluated" and status.get(
        "daily_research_winner_candidate_id"
    ):
        from server.contracts.content_identity import content_fingerprint

        selection = next(
            (
                item
                for item in status.get("daily_selections") or []
                if isinstance(item, dict) and item.get("integrity_status") == "verified"
            ),
            {},
        )
        return ["account_qualification_not_evaluated"], content_fingerprint(
            {
                "source_run_id": selection.get("run_id"),
                "source_selection_id": selection.get("selection_id"),
                "source_selection_fingerprint": selection.get("selection_fingerprint"),
            }
        )
    return [], None


def _qualification_reason_codes(evidence: dict[str, Any]) -> list[str]:
    allowed_nonprefixed = {"no_candidate_passed_account_qualification"}
    blockers = [
        str(item)
        for item in evidence.get("blockers") or []
        if isinstance(item, str)
        and (item.startswith("qualification_") or item in allowed_nonprefixed)
    ]
    failure_code = str(evidence.get("failure_code") or "")
    if failure_code.startswith("qualification_"):
        blockers.append(failure_code)
    return list(dict.fromkeys(blockers))


def _raise_decision_quality_http_error(exc: Exception) -> NoReturn:
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, (IdempotencyConflict, DecisionQualityTargetDrift)):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, (DecisionQualityCaptureRejected, ValueError)):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


async def run_batch_pre_trade_risk_for_state(state: Any) -> dict[str, Any]:
    """Compatibility wrapper for the former route-owned application flow."""
    return await decision_application.run_batch_pre_trade_risk_for_state(state)


async def _today_decision_payload(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return await decision_application.today_decision_payload(
        state,
        portfolio_context=portfolio_context,
    )


def _trading_plan_positions(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return decision_application.trading_plan_positions(
        state,
        portfolio_context=portfolio_context,
    )


def _decision_portfolio_context(state: Any) -> dict[str, Any]:
    return decision_application.decision_portfolio_context(state)


def _account_truth_gate_evidence(state: Any) -> dict[str, Any]:
    return decision_application.account_truth_gate_evidence(state)


def _action_trade_date(action: dict[str, Any]) -> str | None:
    return decision_application.action_trade_date(action)


def _data_freshness_evidence(
    action: dict[str, Any],
    db: Any,
    *,
    quotes: dict[str, dict[str, Any]],
    allow_direct_quote_fallback: bool,
) -> dict[str, Any]:
    return decision_application.data_freshness_evidence(
        action,
        db,
        quotes=quotes,
        allow_direct_quote_fallback=allow_direct_quote_fallback,
    )


def _paper_shadow_evidence(
    action: dict[str, Any],
    manual_confirmation_status: str,
    *,
    db: Any,
) -> dict[str, Any]:
    return decision_application.paper_shadow_evidence(
        action,
        manual_confirmation_status,
        db=db,
    )


def _paper_shadow_allows_manual_ticket(evidence: dict[str, Any]) -> bool:
    return decision_application.paper_shadow_allows_manual_ticket(evidence)


def _latest_quote_timestamp(quotes: Any) -> str | None:
    return decision_application.latest_quote_timestamp(quotes)


def _strategy_attribution_gate_evidence(
    state: Any,
    db: Any,
    actions: list[dict[str, Any]],
) -> dict[str, Any]:
    return decision_application.strategy_attribution_gate_evidence(
        state,
        db,
        actions,
    )


def resolve_strategy_order_generation_gate(
    db: Any,
    strategy_id: str,
    *,
    as_of_date: str | None = None,
) -> tuple[dict[str, Any], list[str]]:
    """Compatibility wrapper for legacy tests and integrations."""
    return decision_application.resolve_strategy_order_generation_gate(
        db,
        strategy_id,
        as_of_date=as_of_date,
    )


async def today_decision_payload(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper for the canonical Decision projection."""
    return await _today_decision_payload(
        state,
        portfolio_context=portfolio_context,
    )


def trading_plan_positions(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper for the canonical plan-position projection."""
    return _trading_plan_positions(state, portfolio_context=portfolio_context)


def decision_portfolio_context(state: Any) -> dict[str, Any]:
    """Compatibility wrapper for canonical portfolio evidence resolution."""
    return _decision_portfolio_context(state)


def account_truth_gate_evidence(state: Any) -> dict[str, Any]:
    """Compatibility wrapper for canonical Account Truth gate evidence."""
    return _account_truth_gate_evidence(state)


def action_trade_date(action: dict[str, Any]) -> str | None:
    """Compatibility wrapper for canonical action-date parsing."""
    return _action_trade_date(action)


def data_freshness_evidence(
    action: dict[str, Any],
    db: Any,
    *,
    quotes: dict[str, dict[str, Any]],
    allow_direct_quote_fallback: bool,
) -> dict[str, Any]:
    """Compatibility wrapper for canonical market-data evidence."""
    return _data_freshness_evidence(
        action,
        db,
        quotes=quotes,
        allow_direct_quote_fallback=allow_direct_quote_fallback,
    )


def paper_shadow_evidence(
    action: dict[str, Any],
    manual_confirmation_status: str,
    *,
    db: Any,
) -> dict[str, Any]:
    """Compatibility wrapper for canonical paper/shadow evidence."""
    return _paper_shadow_evidence(
        action,
        manual_confirmation_status,
        db=db,
    )


def paper_shadow_allows_manual_ticket(evidence: dict[str, Any]) -> bool:
    """Compatibility wrapper for canonical manual-ticket admission."""
    return _paper_shadow_allows_manual_ticket(evidence)


__all__ = [
    "DecisionQualityCaptureBody",
    "account_truth_gate_evidence",
    "action_trade_date",
    "create_router",
    "data_freshness_evidence",
    "decision_portfolio_context",
    "paper_shadow_allows_manual_ticket",
    "paper_shadow_evidence",
    "resolve_strategy_order_generation_gate",
    "run_batch_pre_trade_risk_for_state",
    "today_decision_payload",
    "trading_plan_positions",
]
