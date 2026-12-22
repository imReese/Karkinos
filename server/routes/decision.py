"""Decision platform HTTP routes — /api/decision/*."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, NoReturn

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from server.ai_runtime.store import IdempotencyConflict
from server.services.decision import decision_application, trading_plan_review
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
                trading_plan_review.build_reviewed_trading_plan,
                state,
                payload,
                portfolio,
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
            await asyncio.to_thread(
                add_ticket_observations,
                db,
                report,
                observed_at,
                include_suggestions=True,
            )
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
            trading_plan_review.build_reviewed_trading_plan,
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
            trading_plan_review.build_reviewed_trading_plan,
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


def _today_ticket_review(state: Any) -> dict[str, Any]:
    from server.services.decision.daily_ticket_review import published_ticket_summary
    from server.services.market.asset_metadata import resolve_asset_metadata

    result = published_ticket_summary(state.db, datetime.now(timezone.utc))
    result["notification"] = trading_plan_review.notification_status(state)
    if review := result["ticket_review"]:
        for item in review["entries"]:
            item["display_name"] = resolve_asset_metadata(
                state, item["symbol"], asset_class="stock"
            ).display_name
    return result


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
