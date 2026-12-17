"""Stable facade for automatic daily decision evidence workflows."""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from server.services.account.account_truth_replay import (
    build_account_truth_replay_evidence,
    verify_account_truth_replay_evidence,
)
from server.services.account.roll_forward import (
    roll_forward_daily_broker_statement_for_state,
)
from server.services.automation.automation_control import AutomationControlService
from server.services.decision.daily_decision_background_schedule import (
    build_background_schedule_result,
    build_next_verified_trading_window,
    next_trading_day,
    project_daily_candidate_background_schedule,
    unavailable_next_reviewed_window,
)
from server.services.decision.daily_decision_evidence_collection import (
    collect_daily_decision_evidence,
)
from server.services.decision.daily_decision_evidence_composition import (
    bind_promoted_strategy_scan,
    promoted_scan_cache_key,
)
from server.services.decision.daily_decision_evidence_composition import (
    build_daily_decision_evidence_automation_service as compose_daily_decision_evidence_automation_service,
)
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
    DAILY_CANDIDATE_BACKGROUND_SCHEDULE_SCHEMA_VERSION,
    DAILY_CANDIDATE_DECISION_WINDOW_END_MINUTE,
    DAILY_CANDIDATE_DECISION_WINDOW_SCHEMA_VERSION,
    DAILY_CANDIDATE_DECISION_WINDOW_START_MINUTE,
    DAILY_CANDIDATE_FINANCIAL_PREFLIGHT_SCHEMA_VERSION,
    DAILY_CANDIDATE_INPUT_IDENTITY_SCHEMA_VERSION,
    DAILY_CANDIDATE_MANUAL_TICKET_SCHEMA_VERSION,
    DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS,
    DAILY_CANDIDATE_NEXT_REVIEWED_WINDOW_SCHEMA_VERSION,
    DAILY_CANDIDATE_NOTIFICATION_TIMEOUT_SECONDS,
    DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
    DAILY_CANDIDATE_PREPARATION_CHECK_SCHEMA_VERSION,
    DAILY_CANDIDATE_PREPARATION_WINDOW_START_MINUTE,
    DAILY_CANDIDATE_STRATEGY_GATE_BINDING_SCHEMA_VERSION,
    DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
    DAILY_DECISION_EVIDENCE_AUTOMATION_SCHEMA_VERSION,
    DAILY_DECISION_EVIDENCE_AUTOMATION_TASK_NAME,
    DAILY_STRATEGY_OPERATING_CONSTRAINTS_SCHEMA_VERSION,
    DAILY_STRATEGY_PROMOTION_BINDING_SCHEMA_VERSION,
    AccountTruthReplayResolver,
    PlanReader,
    QuoteRefresher,
    RiskRunner,
    StatePlanReader,
    StateRiskRunner,
)
from server.services.decision.daily_decision_evidence_cycle import (
    record_cycle as persist_daily_evidence_cycle,
)
from server.services.decision.daily_decision_evidence_cycle import (
    send_evidence_notification,
    send_no_action_notification,
)
from server.services.decision.daily_decision_evidence_identity import (
    daily_candidate_input_fingerprint,
    daily_candidate_record_fingerprint,
    evidence_fingerprint,
    fingerprint_json,
    manual_ticket_candidate_fingerprint,
)
from server.services.decision.daily_decision_evidence_orchestration import (
    InitialDailyCandidateReadConflict,
    finish_background_attempt,
    record_daily_candidate_background_alert,
    record_daily_candidate_preparation_alert,
    run_claimed_background_attempt,
    run_claimed_daily_candidate_preparation_check,
    send_daily_candidate_preparation_notification,
)
from server.services.decision.daily_decision_evidence_values import (
    aware_datetime,
    candidate_count,
    count,
    daily_candidate_asset_scope_blockers,
    finite_float,
    in_daily_candidate_decision_window,
    is_new_paper_shadow_evidence,
    is_sha256,
    json_object_list,
    latest_paper_shadow_run,
    nonnegative_float,
    nonnegative_int,
    object_dict,
    object_list,
    paper_shadow_summary,
    plan_date,
    policy_allows_paper_shadow,
    positive_float,
    positive_int,
    risk_summary,
    shanghai_date,
    single_ref,
)
from server.services.decision.daily_decision_morning_supplement import (
    project_morning_supplement_schedule,
    run_morning_supplement,
)
from server.services.decision.daily_decision_policy_gates import (
    build_daily_candidate_base_gate,
    project_daily_candidate_financial_preflight,
    unavailable_daily_candidate_financial_preflight,
)
from server.services.decision.daily_decision_preflight_operator import (
    build_preflight_gate,
    build_preflight_operator_checklist,
    build_preflight_operator_evidence_contract,
    build_preflight_operator_step,
    safe_preflight_blocker,
)
from server.services.decision.daily_decision_preparation import (
    build_daily_candidate_preparation_check,
    verify_daily_candidate_preparation_check,
)
from server.services.decision.daily_decision_production_outcome import (
    build_manual_order_ticket_candidate,
    project_production_outcome,
)
from server.services.decision.daily_decision_strategy_gate import (
    build_daily_candidate_strategy_gate_binding,
    daily_candidate_strategy_operating_constraints_blockers,
    resolve_strategy_gate_binding,
)
from server.services.paper_shadow.paper_shadow_run import (
    run_paper_shadow_from_trading_plan,
)

logger = logging.getLogger(__name__)

_DAILY_DECISION_MAX_POLL_INTERVAL_SECONDS = 60.0

__all__ = [
    "AccountTruthReplayResolver",
    "DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE",
    "DAILY_CANDIDATE_BACKGROUND_SCHEDULE_SCHEMA_VERSION",
    "DAILY_CANDIDATE_DECISION_WINDOW_END_MINUTE",
    "DAILY_CANDIDATE_DECISION_WINDOW_SCHEMA_VERSION",
    "DAILY_CANDIDATE_DECISION_WINDOW_START_MINUTE",
    "DAILY_CANDIDATE_FINANCIAL_PREFLIGHT_SCHEMA_VERSION",
    "DAILY_CANDIDATE_INPUT_IDENTITY_SCHEMA_VERSION",
    "DAILY_CANDIDATE_MANUAL_TICKET_SCHEMA_VERSION",
    "DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS",
    "DAILY_CANDIDATE_NEXT_REVIEWED_WINDOW_SCHEMA_VERSION",
    "DAILY_CANDIDATE_NOTIFICATION_TIMEOUT_SECONDS",
    "DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE",
    "DAILY_CANDIDATE_PREPARATION_CHECK_SCHEMA_VERSION",
    "DAILY_CANDIDATE_PREPARATION_WINDOW_START_MINUTE",
    "DAILY_CANDIDATE_STRATEGY_GATE_BINDING_SCHEMA_VERSION",
    "DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE",
    "DAILY_DECISION_EVIDENCE_AUTOMATION_SCHEMA_VERSION",
    "DAILY_DECISION_EVIDENCE_AUTOMATION_TASK_NAME",
    "DAILY_STRATEGY_OPERATING_CONSTRAINTS_SCHEMA_VERSION",
    "DAILY_STRATEGY_PROMOTION_BINDING_SCHEMA_VERSION",
    "DailyDecisionEvidenceAutomationService",
    "PlanReader",
    "QuoteRefresher",
    "RiskRunner",
    "StatePlanReader",
    "StateRiskRunner",
    "build_daily_candidate_preparation_check",
    "build_daily_candidate_strategy_gate_binding",
    "build_daily_decision_evidence_automation_service",
    "daily_candidate_input_fingerprint",
    "daily_candidate_record_fingerprint",
    "daily_candidate_strategy_operating_constraints_blockers",
    "manual_ticket_candidate_fingerprint",
    "project_daily_candidate_background_schedule",
    "project_daily_candidate_financial_preflight",
    "run_daily_decision_evidence_automation_loop",
    "unavailable_daily_candidate_financial_preflight",
    "verify_daily_candidate_preparation_check",
]


class DailyDecisionEvidenceAutomationService:
    """Run risk and paper/shadow automatically without execution authority."""

    def __init__(
        self,
        *,
        db: Any,
        trading_controls: Any,
        notifier: Any,
        plan_reader: PlanReader,
        risk_runner: RiskRunner,
        account_truth_replay_resolver: AccountTruthReplayResolver | None = None,
    ) -> None:
        self._db = db
        self._trading_controls = trading_controls
        self._notifier = notifier
        self._plan_reader = plan_reader
        self._risk_runner = risk_runner
        self._account_truth_replay_resolver = (
            account_truth_replay_resolver or build_account_truth_replay_evidence
        )
        self._automation = AutomationControlService(
            db=db,
            trading_controls=trading_controls,
        )

    async def run_once(
        self,
        *,
        expected_plan_date: str | None = None,
    ) -> dict[str, Any]:
        """Advance one fail-closed, idempotent evidence cycle."""

        try:
            return await collect_daily_decision_evidence(
                db=self._db,
                automation=self._automation,
                plan_reader=self._plan_reader,
                risk_runner=self._risk_runner,
                record_cycle=self._record_cycle,
                send_notification=self._send_notification,
                run_paper_shadow=run_paper_shadow_from_trading_plan,
                expected_plan_date=expected_plan_date,
            )
        except InitialDailyCandidateReadConflict as exc:
            if expected_plan_date is None and isinstance(exc.__cause__, Exception):
                raise exc.__cause__ from exc
            raise

    def _record_cycle(
        self,
        *,
        status: str,
        plan_date: str,
        decision_payload: dict[str, Any],
        trading_plan: dict[str, Any],
        started_at: str,
        risk_result: dict[str, Any] | None,
        paper_shadow_run: dict[str, Any] | None,
        candidate_count: int,
        limitations: list[str],
        additional_blockers: list[str] | None = None,
    ) -> dict[str, Any]:
        return persist_daily_evidence_cycle(
            db=self._db,
            account_truth_replay_resolver=self._account_truth_replay_resolver,
            status=status,
            plan_date=plan_date,
            decision_payload=decision_payload,
            trading_plan=trading_plan,
            started_at=started_at,
            risk_result=risk_result,
            paper_shadow_run=paper_shadow_run,
            candidate_count=candidate_count,
            limitations=limitations,
            additional_blockers=additional_blockers,
        )

    async def _send_notification(
        self,
        *,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        return await send_evidence_notification(
            notifier=self._notifier,
            timeout_seconds=DAILY_CANDIDATE_NOTIFICATION_TIMEOUT_SECONDS,
            result=result,
        )

    async def _send_no_action_notification(
        self,
        *,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        return await send_no_action_notification(
            notifier=self._notifier,
            timeout_seconds=DAILY_CANDIDATE_NOTIFICATION_TIMEOUT_SECONDS,
            result=result,
        )


def build_daily_decision_evidence_automation_service(
    state: Any,
    *,
    plan_reader: StatePlanReader,
    risk_runner: StateRiskRunner,
    quote_refresher: QuoteRefresher,
) -> DailyDecisionEvidenceAutomationService:
    """Bind explicit application adapters to the background evidence service."""

    return compose_daily_decision_evidence_automation_service(
        state,
        plan_reader=plan_reader,
        risk_runner=risk_runner,
        quote_refresher=quote_refresher,
        service_type=DailyDecisionEvidenceAutomationService,
    )


async def _run_claimed_daily_candidate_preparation_check(
    *,
    state: Any,
    schedule: dict[str, Any],
) -> None:
    await run_claimed_daily_candidate_preparation_check(
        state=state,
        schedule=schedule,
        build_preparation_check=build_daily_candidate_preparation_check,
        verify_preparation_check=verify_daily_candidate_preparation_check,
        notification_timeout_seconds=DAILY_CANDIDATE_NOTIFICATION_TIMEOUT_SECONDS,
    )


async def run_daily_decision_evidence_automation_loop(
    *,
    state: Any,
    interval_seconds: float,
    plan_reader: StatePlanReader | None = None,
    risk_runner: StateRiskRunner | None = None,
    quote_refresher: QuoteRefresher | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
) -> None:
    """Run at most once in the verified trading day's decision window."""
    from server.release_activation import wait_for_release_activation
    from server.services.decision.daily_decision_rehearsal import run_evening_rehearsal
    from server.services.decision.daily_ticket_review import capture_ticket_close
    from server.services.decision.ticket_alerts import check_ticket_alerts
    from server.services.market.calendar import POST_CLOSE_INGESTION_TIME
    from server.services.market.hours import get_shanghai_now, is_cn_trading_session

    adapters = (plan_reader, risk_runner, quote_refresher)
    if any(adapter is not None for adapter in adapters) and not all(
        adapter is not None for adapter in adapters
    ):
        raise ValueError("daily decision evidence adapters must be supplied together")
    current_time = clock or (lambda: datetime.now(timezone.utc))
    schedule_state = getattr(state, "daily_candidate_schedule_state", None)
    if not isinstance(schedule_state, dict):
        schedule_state = {}
        state.daily_candidate_schedule_state = schedule_state
    last_review_slot = None
    last_alert_check = None
    while True:
        await wait_for_release_activation(sleep=sleep)
        poll_interval = _daily_decision_poll_interval_seconds(state, interval_seconds)
        now_dt = current_time()
        schedule_state["last_poll_started_at"] = now_dt.isoformat()
        schedule_state["current_stage"] = "evaluating_schedule"
        try:
            schedule = await asyncio.to_thread(
                project_daily_candidate_background_schedule,
                db=state.db,
                now=now_dt,
            )
            # A slow persisted read must not claim a window that has already
            # elapsed. Re-read its exact current scheduling state instead.
            if schedule.get("due") and not in_daily_candidate_decision_window(
                current_time(), plan_date=str(schedule.get("run_date") or "")
            ):
                schedule = await asyncio.to_thread(
                    project_daily_candidate_background_schedule,
                    db=state.db,
                    now=current_time(),
                )
            previous_status = schedule_state.get("latest_schedule_status")
            schedule_status = str(schedule.get("status") or "unknown")
            schedule_state["last_successful_schedule_check_at"] = now_dt.isoformat()
            schedule_state["latest_schedule_status"] = schedule_status
            schedule_state["latest_schedule_due"] = bool(schedule.get("due"))
            schedule_state["latest_schedule_blockers"] = list(
                schedule.get("blockers") or []
            )
            schedule_state["run_date"] = schedule.get("run_date")
            if previous_status != schedule_status:
                logger.info(
                    "Daily candidate schedule transition: %s -> %s (run_date=%s, due=%s, blockers=%s)",
                    previous_status,
                    schedule_status,
                    schedule.get("run_date"),
                    schedule.get("due"),
                    schedule.get("blockers"),
                )
            if schedule.get("preparation_check_due"):
                schedule_state["current_stage"] = "preparation_check"
                logger.info(
                    "Daily candidate preparation check due for %s; rolling forward broker statement",
                    schedule["run_date"],
                )
                roll_forward = await asyncio.wait_for(
                    asyncio.to_thread(
                        roll_forward_daily_broker_statement_for_state,
                        state=state,
                        run_date=str(schedule["run_date"]),
                    ),
                    timeout=30.0,
                )
                # A changed file must first pass the independent collector's
                # stability delay and canonical staging.  Leave the once-only
                # preparation claim open until the next polling iteration.
                if roll_forward.status != "rolled_forward":
                    logger.info(
                        "Running claimed daily candidate preparation check for %s",
                        schedule["run_date"],
                    )
                    await _run_claimed_daily_candidate_preparation_check(
                        state=state,
                        schedule=schedule,
                    )
            if schedule.get("due"):
                schedule_state["current_stage"] = "decision_attempt"
                logger.info(
                    "Daily candidate decision window open for %s; claiming background attempt",
                    schedule["run_date"],
                )
                # The initial portfolio read and scan cache belong to one
                # decision attempt, even when the monitor runs across days.
                if plan_reader is None:
                    service = build_daily_decision_evidence_automation_service(  # type: ignore[call-arg]
                        state
                    )
                else:
                    service = build_daily_decision_evidence_automation_service(
                        state,
                        plan_reader=plan_reader,
                        risk_runner=risk_runner,  # type: ignore[arg-type]
                        quote_refresher=quote_refresher,  # type: ignore[arg-type]
                    )
                schedule_state["latest_attempt_claimed_at"] = now_dt.isoformat()
                await asyncio.wait_for(
                    _run_claimed_background_attempt(
                        db=state.db,
                        service=service,
                        schedule=schedule,
                        clock=current_time,
                    ),
                    timeout=300.0,
                )
            elif schedule_status == "missed_decision_window" and schedule_state.get(
                "missed_window_logged_date"
            ) != schedule.get("run_date"):
                schedule_state["missed_window_logged_date"] = schedule.get("run_date")
                logger.warning(
                    "Daily candidate decision window missed for %s (evaluated_at=%s, blockers=%s)",
                    schedule.get("run_date"),
                    schedule.get("evaluated_at"),
                    schedule.get("blockers"),
                )
            if (
                not schedule.get("due")
                and plan_reader is not None
                and quote_refresher is not None
            ):
                supplement = await asyncio.to_thread(
                    project_morning_supplement_schedule,
                    db=state.db,
                    schedule=schedule,
                    now=current_time(),
                )
                schedule_state["morning_supplement"] = supplement
                if supplement["due"]:
                    schedule_state["current_stage"] = "morning_supplement_preview"
                    await run_morning_supplement(
                        state=state,
                        schedule=schedule,
                        plan_reader=plan_reader,
                        quote_refresher=quote_refresher,
                        clock=current_time,
                    )
            if not schedule.get("due") and not schedule.get("preparation_check_due"):
                now_local = get_shanghai_now(now_dt)
                minute = now_local.replace(second=0, microsecond=0)
                if (
                    schedule_status == "already_attempted"
                    and is_cn_trading_session(now_local)
                    and minute != last_alert_check
                ):
                    last_alert_check = minute
                    try:
                        await check_ticket_alerts(state, now_local, current_time)
                    except Exception:
                        logger.exception("Intraday ticket checks unavailable")
                slot = now_local.replace(
                    minute=now_local.minute // 15 * 15, second=0, microsecond=0
                )
                if (
                    schedule_status == "already_attempted"
                    and now_local.time() >= POST_CLOSE_INGESTION_TIME
                    and slot != last_review_slot
                ):
                    last_review_slot = slot
                    try:
                        await asyncio.to_thread(
                            capture_ticket_close, state.db, now_local, current_time
                        )
                    except Exception:
                        logger.exception("Daily close review unavailable")
                await asyncio.to_thread(
                    run_evening_rehearsal,
                    state,
                    schedule,
                    current_time,
                    evaluated_at=now_dt,
                )
        except asyncio.CancelledError:
            schedule_state["current_stage"] = "cancelled"
            raise
        except Exception as exc:
            schedule_state["last_exception"] = type(exc).__name__
            schedule_state["last_exception_message"] = str(exc)
            schedule_state["last_exception_at"] = current_time().isoformat()
            schedule_state["current_stage"] = "failed_iteration"
            logger.exception("Unexpected daily decision evidence automation failure")
        schedule_state["last_poll_finished_at"] = current_time().isoformat()
        schedule_state["current_stage"] = "sleeping"
        schedule_state["next_expected_check_at"] = (
            current_time() + timedelta(seconds=poll_interval)
        ).isoformat()
        await sleep(poll_interval)


def _daily_decision_poll_interval_seconds(
    state: Any,
    fallback_interval_seconds: float,
) -> float:
    """Read runtime settings while keeping polls inside the Decision window."""

    config = getattr(state, "config", None)
    configured = getattr(config, "live_poll_interval", fallback_interval_seconds)
    try:
        interval = float(configured)
    except (TypeError, ValueError):
        interval = float(fallback_interval_seconds)
    if not math.isfinite(interval):
        interval = _DAILY_DECISION_MAX_POLL_INTERVAL_SECONDS
    return min(max(interval, 1.0), _DAILY_DECISION_MAX_POLL_INTERVAL_SECONDS)


# Compatibility aliases keep established imports and monkeypatch seams stable.
_bind_promoted_strategy_scan = bind_promoted_strategy_scan
_promoted_scan_cache_key = promoted_scan_cache_key
_background_schedule_result = build_background_schedule_result
_next_verified_trading_window = build_next_verified_trading_window
_next_trading_day = next_trading_day
_unavailable_next_reviewed_window = unavailable_next_reviewed_window
_run_claimed_background_attempt = run_claimed_background_attempt
_record_daily_candidate_preparation_alert = record_daily_candidate_preparation_alert
_record_daily_candidate_background_alert = record_daily_candidate_background_alert
_finish_background_attempt = finish_background_attempt
_policy_allows_paper_shadow = policy_allows_paper_shadow
_plan_date = plan_date
_candidate_count = candidate_count
_daily_candidate_asset_scope_blockers = daily_candidate_asset_scope_blockers
_daily_candidate_base_gate = build_daily_candidate_base_gate
_preflight_operator_checklist = build_preflight_operator_checklist
_preflight_operator_step = build_preflight_operator_step
_preflight_operator_evidence_contract = build_preflight_operator_evidence_contract
_preflight_gate = build_preflight_gate
_safe_preflight_blocker = safe_preflight_blocker
_evidence_fingerprint = evidence_fingerprint
_production_outcome = project_production_outcome
_strategy_gate_binding = resolve_strategy_gate_binding
_manual_order_ticket_candidate = build_manual_order_ticket_candidate
_fingerprint_json = fingerprint_json
_finite_float = finite_float
_positive_float = positive_float
_single_ref = single_ref
_is_sha256 = is_sha256
_aware_datetime = aware_datetime
_shanghai_date = shanghai_date
_in_daily_candidate_decision_window = in_daily_candidate_decision_window
_positive_int = positive_int
_nonnegative_int = nonnegative_int
_nonnegative_float = nonnegative_float
_risk_summary = risk_summary
_paper_shadow_summary = paper_shadow_summary
_latest_paper_shadow_run = latest_paper_shadow_run
_is_new_paper_shadow_evidence = is_new_paper_shadow_evidence
_object_dict = object_dict
_object_list = object_list
_json_object_list = json_object_list
_count = count
