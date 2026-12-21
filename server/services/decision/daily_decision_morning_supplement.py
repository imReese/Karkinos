"""Once-per-day morning recovery preview, separate from reviewed early evidence."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Callable, Mapping
from datetime import datetime
from functools import partial
from typing import Any

from data.dataset.reader import daily_bar_dataset_read_scope
from data.market_daily_store import daily_receipt_verification_scope
from server.contracts.content_identity import content_fingerprint
from server.services.automation.automation_control import AutomationControlService
from server.services.decision.daily_decision_evidence_composition import (
    prepare_stock_valuation,
)
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
    DAILY_CANDIDATE_BACKGROUND_SCHEDULE_SCHEMA_VERSION,
    DAILY_CANDIDATE_DECISION_WINDOW_START_MINUTE,
    DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS,
    DAILY_CANDIDATE_MORNING_SUPPLEMENT_END_MINUTE,
    DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE,
    DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
    MORNING_SUPPLEMENT_SCHEMA,
    SHANGHAI_TZ,
    TRUSTED_MARKET_STATUSES,
    QuoteRefresher,
    StatePlanReader,
)
from server.services.decision.daily_decision_evidence_values import (
    aware_datetime,
    object_dict,
    object_list,
)
from server.services.decision.daily_decision_policy_gates import (
    current_account_action_evidence_blockers,
)
from server.services.decision.daily_decision_preparation import (
    build_daily_candidate_preparation_check,
    verify_daily_candidate_preparation_check,
)
from server.services.strategy_scan.daily_candidate_quote_freeze import (
    DailyCandidateQuoteFreezeService,
    quote_selection_guard,
)
from server.services.strategy_scan.promoted_strategy_universe_scan import (
    PROMOTED_STRATEGY_UNIVERSE_SCAN_RUN_TYPE,
    PromotedStrategyUniverseScanService,
)

_EARLY_WINDOW_ONLY = "strategy_scan_outside_reviewed_decision_window"


def _in_morning_window(now: datetime, run_date: str) -> bool:
    if now.tzinfo is None or now.utcoffset() is None:
        return False
    local = now.astimezone(SHANGHAI_TZ)
    minute = local.hour * 60 + local.minute
    return (
        local.date().isoformat() == run_date
        and DAILY_CANDIDATE_DECISION_WINDOW_START_MINUTE
        <= minute
        < DAILY_CANDIDATE_MORNING_SUPPLEMENT_END_MINUTE
    )


def project_morning_supplement_schedule(
    *, db: Any, schedule: Mapping[str, Any], now: datetime
) -> dict[str, Any]:
    """Only recover a missed/terminal failed early attempt with no downstream runs."""
    run_date = str(schedule.get("run_date") or "")
    base = {"run_date": run_date, "window_end": "11:30", "due": False}
    if (
        schedule.get("schema_version")
        != DAILY_CANDIDATE_BACKGROUND_SCHEDULE_SCHEMA_VERSION
        or schedule.get("status") not in {"missed_decision_window", "already_attempted"}
        or not _in_morning_window(now, run_date)
    ):
        return {**base, "status": "not_due"}
    reader = getattr(db, "list_automation_runs_sync", None)
    if not callable(reader):
        return {**base, "status": "source_unavailable"}

    def rows(run_type: str) -> list[dict[str, Any]]:
        return reader(run_type=run_type, run_date=run_date, limit=2, offset=0)

    supplements = rows(DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE)
    attempt = 1
    if supplements:
        if any(row.get("status") == "claimed" for row in supplements):
            return {**base, "status": "claim_unresolved"}
        # A canceled read-only preview may be retried once, with its original
        # row retained. A success, unresolved claim, or ambiguous evidence is
        # never re-executed.
        if len(supplements) != 1:
            return {**base, "status": "already_recorded"}
        first = supplements[0]
        try:
            prior = json.loads(str(first.get("payload_json") or "{}"))
            fingerprint = prior.pop("evidence_fingerprint", None)
        except (AttributeError, TypeError, ValueError):
            return {**base, "status": "already_recorded"}
        if (
            first.get("run_id")
            != f"automation:daily-candidate-morning-supplement:{run_date}"
            or first.get("status") != "interrupted"
            or not first.get("finished_at")
            or prior.get("schema_version") != MORNING_SUPPLEMENT_SCHEMA
            or prior.get("run_date") != run_date
            or prior.get("status") != "interrupted"
            or prior.get("preview_only") is not True
            or prior.get("authorizes_execution") is not False
            or prior.get("creates_action_tasks") is not False
            or prior.get("risk_evaluation_performed") is not False
            or prior.get("selected_signals") != []
            or fingerprint != content_fingerprint(prior)
        ):
            return {**base, "status": "already_recorded"}
        attempt = 2
    attempts = rows(DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE)
    if schedule.get("status") == "already_attempted" and not attempts:
        return {**base, "status": "early_attempt_evidence_unavailable"}
    if attempts and (
        len(attempts) != 1
        or attempts[0].get("status") not in {"failed_closed", "interrupted_fail_closed"}
        or attempts[0].get("source_ref")
        or not attempts[0].get("finished_at")
    ):
        return {**base, "status": "early_attempt_not_recoverable"}
    if attempts:
        try:
            previous = json.loads(str(attempts[0].get("payload_json") or "{}"))
        except (TypeError, ValueError):
            return {**base, "status": "early_attempt_evidence_unavailable"}
        if (
            not isinstance(previous, dict)
            or previous.get("result_run_id")
            or previous.get("evidence_refs")
            != {"scan_run_ids": [], "daily_evidence_run_ids": []}
        ):
            return {**base, "status": "early_attempt_evidence_unavailable"}
    if rows(DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE) or rows(
        PROMOTED_STRATEGY_UNIVERSE_SCAN_RUN_TYPE
    ):
        return {**base, "status": "early_downstream_evidence_present"}
    return {**base, "status": "due", "due": True, "attempt": attempt}


def _scan_blockers(scan: Mapping[str, Any]) -> list[str]:
    blockers = [str(item) for item in scan.get("blockers") or [] if str(item)]
    # This exception is only for a non-authoritative preview. The formal scan's
    # exact time gate, output, and qualification checks remain unchanged.
    if scan.get("preview_only") is not True or scan.get("action_tasks"):
        blockers.append("morning_supplement_preview_boundary_invalid")
    if scan.get("status") not in {"prepared", "prepared_no_signal", "blocked"} or (
        scan.get("status") == "blocked" and not blockers
    ):
        blockers.append("morning_supplement_scan_result_invalid")
    return [item for item in blockers if item != _EARLY_WINDOW_ONLY]


def _portfolio(decision: Mapping[str, Any]) -> dict[str, Any]:
    return object_dict(object_dict(decision.get("summary")).get("portfolio"))


async def run_morning_supplement(
    *,
    state: Any,
    schedule: Mapping[str, Any],
    plan_reader: StatePlanReader,
    quote_refresher: QuoteRefresher,
    clock: Callable[[], datetime],
) -> None:
    """Recompute with current evidence, persisting only a research/decision preview."""
    now = clock()
    projected = await asyncio.to_thread(
        project_morning_supplement_schedule, db=state.db, schedule=schedule, now=now
    )
    if not projected["due"]:
        return
    run_date = projected["run_date"]
    run_id = f"automation:daily-candidate-morning-supplement:{run_date}"
    if projected["attempt"] == 2:
        run_id += ":retry"
    payload: dict[str, Any] = {
        "schema_version": MORNING_SUPPLEMENT_SCHEMA,
        "run_date": run_date,
        "preview_only": True,
        "authorizes_execution": False,
        "broker_submission_enabled": False,
        "qualifies_reviewed_early_window": False,
        "creates_action_tasks": False,
        "risk_evaluation_performed": False,
        "selected_signals": [],
        "blockers": [],
        "status": "claimed",
        "owner_pid": os.getpid(),
        "attempt": projected["attempt"],
    }
    # Like the reviewed attempt, keep the short durable claim and installation
    # of its cancellation handler in one synchronous event-loop turn. Otherwise
    # cancelling to_thread can commit the claim without returning its row.
    claimed = state.db.claim_automation_run_once_sync(
        run_id=run_id,
        run_type=DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE,
        run_date=run_date,
        claimed_at=now.isoformat(),
        execution_mode="read_only_preview",
        payload=payload,
    )
    if not claimed.get("claimed"):
        return
    row = dict(claimed["run"])
    try:
        local = clock().astimezone(SHANGHAI_TZ)
        cutoff = local.replace(
            hour=DAILY_CANDIDATE_MORNING_SUPPLEMENT_END_MINUTE // 60,
            minute=DAILY_CANDIDATE_MORNING_SUPPLEMENT_END_MINUTE % 60,
            second=0,
            microsecond=0,
        )
        remaining = (cutoff - local).total_seconds()
        if not _in_morning_window(clock(), run_date) or remaining <= 0:
            payload.update(
                status="blocked", blockers=["morning_supplement_window_closed"]
            )
            return
        result = await asyncio.wait_for(
            _preview_morning_supplement(
                state=state,
                run_date=run_date,
                run_id=run_id,
                plan_reader=plan_reader,
                quote_refresher=quote_refresher,
                clock=clock,
            ),
            timeout=min(300.0, remaining),
        )
        payload.update(result)
    except asyncio.CancelledError:
        payload.update(
            status="interrupted", blockers=["morning_supplement_interrupted"]
        )
        raise
    except TimeoutError:
        payload.update(status="interrupted", blockers=["morning_supplement_timeout"])
        raise
    except Exception as exc:
        payload.update(
            status="blocked",
            blockers=["morning_supplement_failed_closed"],
            error_type=type(exc).__name__,
        )
        raise
    finally:
        payload["finished_at"] = clock().isoformat()
        payload["evidence_fingerprint"] = content_fingerprint(payload)
        state.db.upsert_automation_run_sync(
            {
                **row,
                "status": payload["status"],
                "finished_at": payload["finished_at"],
                "payload": payload,
            },
        )


async def _preview_morning_supplement(
    *,
    state: Any,
    run_date: str,
    run_id: str,
    plan_reader: StatePlanReader,
    quote_refresher: QuoteRefresher,
    clock: Callable[[], datetime],
) -> dict[str, Any]:
    controls = AutomationControlService(
        db=state.db, trading_controls=state.trading_controls
    )
    scanner = getattr(state, "scanner", None) or PromotedStrategyUniverseScanService(
        db=state.db,
        config=state.config,
        data_store=getattr(state, "data_store", None),
        safety_gate_reader=controls.get_status,
        clock=clock,
    )
    freezer = DailyCandidateQuoteFreezeService(
        db=state.db, state=state, quote_refresher=quote_refresher, clock=clock
    )

    def window_blockers() -> list[str]:
        return (
            []
            if _in_morning_window(clock(), run_date)
            else ["morning_supplement_window_closed"]
        )

    def current_blockers(decision: dict[str, Any], plan: dict[str, Any]) -> list[str]:
        market_status = object_dict(
            object_dict(decision.get("summary")).get("market_data")
        ).get("source_health")
        return (
            window_blockers()
            + current_account_action_evidence_blockers(
                decision_payload=decision, trading_plan=plan
            )
            + (
                []
                if decision.get("decision_date") == plan.get("plan_date") == run_date
                else ["morning_supplement_date_mismatch"]
            )
            + (
                []
                if str(market_status or "").lower() in TRUSTED_MARKET_STATUSES
                else ["morning_supplement_market_data_unavailable"]
            )
        )

    with daily_bar_dataset_read_scope(), daily_receipt_verification_scope():
        preparation = await asyncio.to_thread(
            build_daily_candidate_preparation_check, state, run_date=run_date
        )
        if not verify_daily_candidate_preparation_check(preparation, run_date=run_date):
            return {
                "status": "blocked",
                "blockers": ["morning_supplement_preparation_invalid"],
            }
        if preparation.get("status") != "ready_for_window_time_evidence":
            return {
                "status": "blocked",
                "blockers": list(
                    preparation.get("blockers")
                    or ["morning_supplement_preparation_blocked"]
                ),
            }
        decision, plan = await plan_reader(state)
        if decision.get("decision_date") == run_date and not window_blockers():
            decision, plan = await prepare_stock_valuation(
                state,
                decision=decision,
                plan=plan,
                plan_reader=plan_reader,
                freezer=freezer,
                capture_scope=run_id,
            )
        blockers = current_blockers(decision, plan)
        if blockers:
            return {"status": "blocked", "blockers": blockers}
        prepared = await asyncio.to_thread(
            scanner.run_once,
            decision_date=run_date,
            portfolio_summary=_portfolio(decision),
            persist_actions=False,
        )
        blockers = _scan_blockers(prepared) + window_blockers()
        if blockers:
            return {
                "status": "blocked",
                "blockers": blockers,
                "raw_signal_count": prepared.get("raw_signal_count", 0),
            }
        if prepared.get("selected_signals"):
            freeze = await freezer.run_once(prepared, capture_scope=run_id)
        else:
            freeze = {"status": "not_required", "quote_results": [], "blockers": []}
        blockers = [
            str(item) for item in freeze.get("blockers") or []
        ] + window_blockers()
        if freeze.get("status") not in {"complete", "not_required"}:
            blockers.append("morning_supplement_quote_freeze_incomplete")
        if blockers:
            return {
                "status": "blocked",
                "blockers": blockers,
                "quote_fetch_run_id": freeze.get("run_id"),
            }
        decision, plan = await plan_reader(state)
        final = await asyncio.to_thread(
            partial(scanner.run_once, **quote_selection_guard(prepared)),
            decision_date=run_date,
            portfolio_summary=_portfolio(decision),
            persist_actions=False,
        )
        latest_decision, latest_plan = await plan_reader(state)
        blockers = _scan_blockers(final) + current_blockers(
            latest_decision, latest_plan
        )
        blockers.extend(
            await asyncio.to_thread(
                scanner.current_input_blockers,
                scan=final,
                portfolio_summary=_portfolio(latest_decision),
            )
        )
        now = clock()
        quotes = {
            str(q.get("symbol")): q for q in object_list(freeze.get("quote_results"))
        }
        signals = []
        for signal in object_list(final.get("selected_signals")):
            symbol = str(signal.get("symbol") or "")
            direction = str(signal.get("direction") or "")
            quote = quotes.get(symbol, {})
            at = aware_datetime(quote.get("quote_timestamp"))
            if (
                not symbol
                or direction not in {"buy", "sell"}
                or at is None
                or not 0
                <= (now - at).total_seconds()
                <= DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS
            ):
                blockers.append("morning_supplement_selected_quote_not_fresh")
            signals.append(
                {
                    "symbol": symbol,
                    "direction": direction,
                    "quote_timestamp": quote.get("quote_timestamp"),
                }
            )
        blockers.extend(window_blockers())
        return {
            "status": "blocked"
            if blockers
            else "completed_preview"
            if signals
            else "completed_no_candidate",
            "blockers": list(dict.fromkeys(blockers)),
            "market_date": final.get("market_date"),
            "raw_signal_count": final.get("raw_signal_count", 0),
            **(
                {"selection_change": final["selection_change"]}
                if final.get("selection_change")
                else {}
            ),
            "selected_signals": [] if blockers else signals,
            "scan_input_fingerprint": final.get("input_fingerprint"),
            "scan_output_fingerprint": final.get("output_fingerprint"),
            "quote_fetch_run_id": freeze.get("run_id"),
        }
