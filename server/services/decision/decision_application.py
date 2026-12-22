"""Stable facade for canonical Decision application and projection flows."""

from __future__ import annotations

from typing import Any

from server.services.decision import decision_action_application as action_application
from server.services.decision import (
    decision_candidate_projection as candidate_projection,
)
from server.services.decision import decision_contracts as contracts
from server.services.decision import decision_gate_evidence as gate_evidence
from server.services.decision import (
    decision_portfolio_projection as portfolio_projection,
)
from server.services.decision import decision_projection
from server.services.decision import decision_workflow_projection as workflow_projection
from server.services.research.strategy_promotion_pipeline import (
    resolve_strategy_order_generation_gate,
)

# Stable private compatibility names are intentionally retained because route and
# integration tests patch these seams. Split modules never import this facade.
_READY_MANUAL_CONFIRMATION_STATUS = contracts.READY_MANUAL_CONFIRMATION_STATUS
_SHANGHAI_TZ = contracts.SHANGHAI_TZ

_read_action_tasks = action_application.read_action_tasks
_allocate_decision_actions = action_application.allocate_decision_actions
_blocked_batch_pre_trade_risk_response = (
    action_application.blocked_batch_pre_trade_risk_response
)

_decision_portfolio_context = portfolio_projection.decision_portfolio_context
_action_filter_date = portfolio_projection.action_filter_date
_action_trade_date = contracts.action_trade_date
_journal_by_signal_id = portfolio_projection.journal_by_signal_id
_portfolio_state_summary = portfolio_projection.portfolio_state_summary
_position_market_value = portfolio_projection.position_market_value
_decision_symbols = portfolio_projection.decision_symbols
_normalize_quote = portfolio_projection.normalize_quote
_latest_quote_timestamp = portfolio_projection.latest_quote_timestamp

_decision_summary = workflow_projection.decision_summary
_workflow_task = workflow_projection.workflow_task

_validation_by_strategy_id = candidate_projection.validation_by_strategy_id
_float_or_none = contracts.float_or_none
_journal_evidence = candidate_projection.journal_evidence
_json_object = contracts.json_object
_int_or_none = contracts.int_or_none

_account_truth_gate_evidence = gate_evidence.account_truth_gate_evidence
_strategy_attribution_gate_evidence = gate_evidence.strategy_attribution_gate_evidence
_data_freshness_evidence = gate_evidence.data_freshness_evidence
_paper_shadow_evidence = gate_evidence.paper_shadow_evidence
_paper_shadow_allows_manual_ticket = gate_evidence.paper_shadow_allows_manual_ticket


def _projection_ports() -> contracts.DecisionProjectionPorts:
    """Capture facade seams at call time so monkeypatches remain effective."""

    return contracts.DecisionProjectionPorts(
        portfolio_context=_decision_portfolio_context,
        read_action_tasks=_read_action_tasks,
        allocate_actions=_allocate_decision_actions,
        journal_by_signal_id=_journal_by_signal_id,
        validation_by_strategy_id=_validation_by_strategy_id,
        account_truth_evidence=_account_truth_gate_evidence,
        strategy_attribution_evidence=_strategy_attribution_gate_evidence,
        decision_candidate=_decision_candidate,
        decision_summary=_decision_summary,
    )


def review_scan_inputs(
    state: Any, scan: dict[str, Any], portfolio: dict[str, Any]
) -> list[str]:
    """Reuse the pure market calculation for one verified publication per app.

    Each caller owns its scanner while reading. A concurrent caller can do
    a cold replay without sharing mutable state or waiting on another read.
    The scanner reopens receipts, strategies, portfolio and safety controls
    and rechecks live quotes even when its market calculation is reusable.
    """
    from server.runtime_paths import resolve_data_dir
    from server.services.automation.automation_control import AutomationControlService
    from server.services.strategy_scan.promoted_strategy_universe_scan import (
        PromotedStrategyUniverseScanService,
    )

    db, config, trading_controls = state.db, state.config, state.trading_controls
    identity = (
        scan.get("decision_date"),
        scan.get("run_id"),
        scan.get("output_fingerprint"),
    )
    key = (*identity, resolve_data_dir(), id(db), id(config), id(trading_controls))
    lock = getattr(state, "review_scanner_lock", None)
    reusable = (
        scan.get("verified") is True
        and scan.get("status") in {"completed", "completed_no_signal"}
        and all(identity)
    )
    read_blockers = None
    if lock is not None and reusable:
        with lock:
            cached = state.review_scan_reader
            state.review_scan_reader = None
        if cached is not None and cached[0] == key:
            read_blockers = cached[1]
    if read_blockers is None:
        controls = AutomationControlService(db=db, trading_controls=trading_controls)
        scanner = PromotedStrategyUniverseScanService(
            db=db,
            config=config,
            safety_gate_reader=controls.get_status,
        )
        read_blockers = scanner.current_input_blockers
    blockers = read_blockers(scan=scan, portfolio_summary=portfolio)
    # A verified revision can explain the same blocked review repeatedly.
    # Keep only its market calculation. A failed read, safety change or
    # account blocker must still retire the scanner.
    receipt_drift = "promoted_strategy_scan_market_receipts_changed"
    only_revision_changed = receipt_drift in blockers and set(blockers) <= {
        receipt_drift,
        "promoted_strategy_scan_current_universe_truth_changed",
    }
    if lock is not None and reusable and (not blockers or only_revision_changed):
        with lock:
            state.review_scan_reader = (key, read_blockers)
    return blockers


async def run_batch_pre_trade_risk_for_state(state: Any) -> dict[str, Any]:
    """Run the canonical persisted-evidence batch risk gate for one app state."""

    return await action_application.run_batch_pre_trade_risk(
        state,
        portfolio_context_resolver=_decision_portfolio_context,
        read_action_tasks_resolver=_read_action_tasks,
        action_filter_date_resolver=_action_filter_date,
        evidence_gate_resolver=_batch_pre_trade_risk_evidence_gate,
        blocked_response_resolver=_blocked_batch_pre_trade_risk_response,
        allocate_actions_resolver=_allocate_decision_actions,
    )


async def intraday_decision_payload(state: Any) -> dict[str, Any]:
    """Build the canonical intraday Decision projection."""

    return await decision_projection.build_intraday_decision_payload(
        state,
        ports=_projection_ports(),
    )


async def _today_decision_payload(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return await decision_projection.build_today_decision_payload(
        state,
        ports=_projection_ports(),
        portfolio_context=portfolio_context,
    )


def _trading_plan_positions(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return action_application.trading_plan_positions(
        state,
        portfolio_context=portfolio_context,
        portfolio_context_resolver=_decision_portfolio_context,
    )


def _batch_pre_trade_risk_evidence_gate(
    db: Any,
    *,
    portfolio_context: dict[str, Any],
    tasks: list[dict[str, Any]],
) -> dict[str, Any]:
    return action_application.batch_pre_trade_risk_evidence_gate(
        db,
        portfolio_context=portfolio_context,
        tasks=tasks,
        data_freshness_resolver=_data_freshness_evidence,
    )


def _decision_candidate(
    action: dict[str, Any],
    journal_by_signal: dict[int, dict[str, Any]],
    validation_by_strategy: dict[str, dict[str, Any]],
    db: Any,
    account_truth: dict[str, Any],
    strategy_attribution: dict[str, Any],
    *,
    state: Any,
    quotes: dict[str, dict[str, Any]],
    allow_direct_quote_fallback: bool,
    strategy_order_gate_cache: dict[tuple[str, str | None], dict[str, Any]]
    | None = None,
) -> dict[str, Any]:
    return candidate_projection.decision_candidate(
        action,
        journal_by_signal,
        validation_by_strategy,
        db,
        account_truth,
        strategy_attribution,
        state=state,
        quotes=quotes,
        allow_direct_quote_fallback=allow_direct_quote_fallback,
        data_freshness_resolver=_data_freshness_evidence,
        strategy_order_gate_resolver=resolve_strategy_order_generation_gate,
        strategy_order_gate_cache=strategy_order_gate_cache,
        paper_shadow_resolver=_paper_shadow_evidence,
        paper_shadow_ticket_gate=_paper_shadow_allows_manual_ticket,
    )


async def today_decision_payload(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compatibility port for non-HTTP composition callers."""

    return await _today_decision_payload(
        state,
        portfolio_context=portfolio_context,
    )


def trading_plan_positions(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compatibility port for non-HTTP composition callers."""

    return _trading_plan_positions(state, portfolio_context=portfolio_context)


def decision_portfolio_context(state: Any) -> dict[str, Any]:
    """Compatibility port for non-HTTP composition callers."""

    return _decision_portfolio_context(state)


def account_truth_gate_evidence(state: Any) -> dict[str, Any]:
    """Compatibility port for non-HTTP composition callers."""

    return _account_truth_gate_evidence(state)


def action_trade_date(action: dict[str, Any]) -> str | None:
    """Compatibility port for non-HTTP composition callers."""

    return _action_trade_date(action)


def data_freshness_evidence(
    action: dict[str, Any],
    db: Any,
    *,
    quotes: dict[str, dict[str, Any]],
    allow_direct_quote_fallback: bool,
) -> dict[str, Any]:
    """Compatibility port for non-HTTP composition callers."""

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
    """Compatibility port for non-HTTP composition callers."""

    return _paper_shadow_evidence(
        action,
        manual_confirmation_status,
        db=db,
    )


def paper_shadow_allows_manual_ticket(evidence: dict[str, Any]) -> bool:
    """Compatibility port for non-HTTP composition callers."""

    return _paper_shadow_allows_manual_ticket(evidence)


def latest_quote_timestamp(quotes: Any) -> str | None:
    """Return the latest normalized timestamp across Decision quote evidence."""

    return _latest_quote_timestamp(quotes)


def strategy_attribution_gate_evidence(
    state: Any,
    db: Any,
    actions: list[dict[str, Any]],
) -> dict[str, Any]:
    """Project the canonical strategy-attribution admission evidence."""

    return _strategy_attribution_gate_evidence(state, db, actions)
