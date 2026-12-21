"""Domain helpers for promoted-strategy universe scanning and evaluation.

Backward-compatible facade for server.services.strategy_scan.universe.evaluation.
"""

from __future__ import annotations

from server.services.strategy_scan.universe.allocation import (
    account_eligible_signals,
    aggregate_ranked_signals,
    board_buy_blocker,
    cash_buffer_ratio,
    policy_entry_signals,
    select_ranked_signals,
)
from server.services.strategy_scan.universe.evaluation import (
    DECISION_WINDOW_END,
    DECISION_WINDOW_START,
    PROMOTED_STRATEGY_SCAN_EVALUATION_POLICY_VERSION,
    SHANGHAI_TIME_ZONE,
    SIGNAL_SELECTION_POLICY,
    active_action_blockers,
    automation_safety_blockers,
    decision_window_blockers,
    evaluate_promoted_strategy_market,
    evaluate_strategy_signals,
    formula_history_rows,
    history_start,
    json_object,
    portfolio_scan_binding,
    positive_float,
    prior_verified_trading_date,
    promoted_history_start,
    promoted_scan_evaluation_policy_fingerprint,
    resolve_daily_bar_receipt_provider,
    resolve_daily_bar_receipts,
    truth_projection,
)

__all__ = [
    "DECISION_WINDOW_END",
    "DECISION_WINDOW_START",
    "PROMOTED_STRATEGY_SCAN_EVALUATION_POLICY_VERSION",
    "SHANGHAI_TIME_ZONE",
    "SIGNAL_SELECTION_POLICY",
    "account_eligible_signals",
    "active_action_blockers",
    "aggregate_ranked_signals",
    "automation_safety_blockers",
    "board_buy_blocker",
    "cash_buffer_ratio",
    "decision_window_blockers",
    "evaluate_promoted_strategy_market",
    "evaluate_strategy_signals",
    "formula_history_rows",
    "history_start",
    "json_object",
    "policy_entry_signals",
    "portfolio_scan_binding",
    "positive_float",
    "prior_verified_trading_date",
    "promoted_history_start",
    "promoted_scan_evaluation_policy_fingerprint",
    "resolve_daily_bar_receipt_provider",
    "resolve_daily_bar_receipts",
    "select_ranked_signals",
    "truth_projection",
]
