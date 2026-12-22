"""Account-checked daily plans shared by the decision and overview reads."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from data.dataset.reader import daily_bar_dataset_read_scope
from server.services.decision import decision_application
from server.services.decision.decision_application import trading_plan_positions


class ScanReplayRequired(Exception):
    """This review needs the independent, potentially long market replay."""


def notification_status(state: Any) -> dict[str, str | bool]:
    from notification.notifier import notification_configuration_status

    config = getattr(getattr(state, "config", None), "notification", None) or {}
    status = notification_configuration_status(config)
    if status["type"] != "console":
        status["intraday_ticket_alerts"] = config.get("intraday_ticket_alerts") is True
    return status


def build_reviewed_trading_plan(
    state: Any,
    decision_payload: dict[str, Any],
    portfolio_context: dict[str, Any],
    *,
    include_research_simulation_preview: bool = False,
    defer_scan_replay: bool = False,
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
        positions=trading_plan_positions(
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
        defer_scan_replay=defer_scan_replay,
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
    plan["notification"] = notification_status(state)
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
    positions = trading_plan_positions(state, portfolio_context=portfolio_context)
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
    defer_scan_replay: bool = False,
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
        if defer_scan_replay:
            raise ScanReplayRequired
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
