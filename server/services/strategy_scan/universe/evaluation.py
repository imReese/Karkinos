"""Deterministic projections and fail-closed checks for promoted-strategy scans."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

import pandas as pd

from data.research_market_data import (
    resolve_daily_bar_receipts as resolve_daily_bar_receipts,
)
from execution.manual_trade_fees import (
    resolve_manual_trade_fee_breakdown,
)
from server.ai_runtime.contracts import content_fingerprint
from server.ai_runtime.formula_dsl import (
    FORMULA_AST_CONTRACT,
    FormulaValidationError,
    evaluate_formula,
    expression_lookback_rows,
    formula_requires_cross_section,
    formula_uses_exact_close_ratio,
    formula_uses_floor,
    formula_uses_market_weekday,
    formula_uses_observed_elapsed,
    validate_formula_ast,
)
from server.ai_runtime.formula_portfolio import formula_session_candidates
from server.services.market.market_universe_automation import verified_trading_dates
from server.services.market.market_universe_truth import (
    FULL_MARKET_UNIVERSE_TRUTH_SCHEMA_VERSION,
    MarketUniversePolicy,
    build_full_market_universe_truth,
    normalize_a_share_members,
)
from server.services.portfolio.entry_costs import (
    MAX_ROUND_TRIP_COST_RATE,
    SLIPPAGE,
    entry_cost_blocker,
    modeled_stock_amount,
)

if TYPE_CHECKING:
    from server.ai_runtime.formula_portfolio import FormulaCrossSectionInputs

SHANGHAI_TIME_ZONE = ZoneInfo("Asia/Shanghai")
DECISION_WINDOW_START = time(9, 35)
DECISION_WINDOW_END = time(9, 45)
PROMOTED_STRATEGY_SCAN_EVALUATION_POLICY_VERSION = (
    "karkinos.promoted_strategy_universe_scan_evaluation_policy.v5"
)
SIGNAL_SELECTION_POLICY = (
    "exits_first_fail_closed_on_multi_strategy_sell_symbol_conflict_"
    "then_shared_cash_full_lots_20d_median_amount_desc_then_symbol_asc"
)


def promoted_scan_evaluation_policy_fingerprint(
    policy: Any,
) -> str:
    """Bind every explicit policy contract used to interpret one frozen scan."""
    policy_dict: Any
    if hasattr(policy, "to_dict") and callable(policy.to_dict):
        policy_dict = policy.to_dict()
    elif isinstance(policy, Mapping):
        policy_dict = dict(policy)
    else:
        policy_dict = str(policy)

    return "sha256:" + content_fingerprint(
        {
            "schema_version": PROMOTED_STRATEGY_SCAN_EVALUATION_POLICY_VERSION,
            "market_universe_policy": policy_dict,
            "full_market_universe_truth_schema_version": (
                FULL_MARKET_UNIVERSE_TRUTH_SCHEMA_VERSION
            ),
            "formula_ast_contract": FORMULA_AST_CONTRACT,
            "signal_selection_policy": SIGNAL_SELECTION_POLICY,
            "manual_round_trip_cost_limit": str(MAX_ROUND_TRIP_COST_RATE),
            "manual_slippage": str(SLIPPAGE),
        }
    )


def evaluate_strategy_signals(
    *,
    strategy_id: str,
    formula_ast: Mapping[str, Any],
    universe_size: int,
    target_weight: float,
    frames: Mapping[str, pd.DataFrame],
    eligible_symbols: list[str],
    maintenance_symbols: list[str],
    held_symbols: set[str],
    market_date: str,
    cross_section: FormulaCrossSectionInputs | None = None,
    prepared: Mapping[str, pd.DataFrame] | None = None,
    prepared_sessions: Mapping[str, pd.DataFrame] | None = None,
) -> list[dict[str, Any]]:
    signals: list[dict[str, Any]] = []
    if not frames:
        return signals

    if prepared is None:
        prepared = prepared_sessions
    if prepared is None:
        from server.ai_runtime.formula_portfolio import prepare_formula_sessions

        prepared = prepare_formula_sessions(
            formula_ast,
            frames,
            universe_size=universe_size,
            cross_section=cross_section,
        )

    decision_session = date.fromisoformat(market_date)
    candidates = sorted(set(eligible_symbols) | set(maintenance_symbols))

    for symbol in candidates:
        frame = frames.get(symbol)
        if frame is None or frame.empty:
            continue
        df = prepared.get(symbol)
        if (
            df is None
            or df.empty
            or decision_session not in df.index
            or df.index[-1] != decision_session
        ):
            raise ValueError(f"formula_market_date_missing:{symbol}")

    session_candidates = formula_session_candidates(
        prepared=prepared,
        decision_session=decision_session,
        held_symbols=set(held_symbols) & set(prepared),
        eligible_symbols=eligible_symbols,
        minimum_history_rows=1,
    )

    prices = session_candidates["prices"]
    liquidity = session_candidates["liquidity"]
    exits_set = set(session_candidates["exits"])
    entries_set = set(session_candidates["entries"])

    for symbol in candidates:
        if symbol in exits_set:
            signals.append(
                {
                    "strategy_id": strategy_id,
                    "symbol": symbol,
                    "direction": "sell",
                    "target_weight": 0.0,
                    "frozen_close": float(prices[symbol]),
                    "frozen_market_date": market_date,
                    "ranking_liquidity": float(liquidity[symbol]),
                }
            )
        elif symbol in entries_set:
            signals.append(
                {
                    "strategy_id": strategy_id,
                    "symbol": symbol,
                    "direction": "buy",
                    "target_weight": float(target_weight),
                    "frozen_close": float(prices[symbol]),
                    "frozen_market_date": market_date,
                    "ranking_liquidity": float(liquidity[symbol]),
                }
            )
    return signals


def active_action_blockers(
    blockers: Sequence[str],
    selected_signals: Sequence[Mapping[str, Any]],
) -> list[str]:
    """Filter blockers to those that actively block the selected actions."""
    if not selected_signals:
        return list(dict.fromkeys(str(item) for item in blockers if str(item)))

    has_buys = any(s.get("direction") == "buy" for s in selected_signals)
    selected_symbols = {
        str(s.get("symbol") or "")
        for s in selected_signals
        if str(s.get("symbol") or "")
    }
    held_symbols = {
        str(s.get("symbol") or "")
        for s in selected_signals
        if s.get("direction") == "sell"
    }

    relevant: list[str] = []
    for blocker in blockers:
        blocker_str = str(blocker)
        if not blocker_str:
            continue
        if blocker_str.startswith("strategy_cross_section_inputs:") and not any(
            item.get("direction") == "buy"
            and blocker_str.startswith(
                "strategy_cross_section_inputs:"
                + json.dumps(str(item.get("strategy_id")), ensure_ascii=False)
                + ":"
            )
            for item in selected_signals
        ):
            continue
        if blocker_str.startswith("daily_candidate_quote_freeze:"):
            parts = blocker_str.split(":")
            # If the blocker is symbol-specific (e.g. ...:<reason>:<symbol>),
            # it only applies if that symbol is among the selected signals.
            if len(parts) >= 3 and parts[-1] not in selected_symbols:
                continue
        # Buy-only blockers do not block an all-sell (exit) action set
        if not has_buys:
            if (
                ":full_market_evidence_incomplete" in blocker_str
                or ":full_market_eligible_stock_pool_too_small" in blocker_str
                or ":market_universe_eligible_members_missing" in blocker_str
                or ":full_market_trading_date_evidence_incomplete" in blocker_str
                or ":full_market_daily_receipt_coverage_incomplete" in blocker_str
                or ":full_market_daily_receipt_invalid" in blocker_str
                or "current_board_permission_changed" in blocker_str
                or blocker_str == "unsupported_trade_unit"
                or blocker_str == "insufficient_cash_for_one_lot"
            ):
                continue
        # Per-holding exit blockers only block the affected symbol
        if (
            ":holding_outside_active_stock_universe:" in blocker_str
            or ":holding_exit_evidence_incomplete:" in blocker_str
        ):
            if not any(
                f":{sym}:" in blocker_str or blocker_str.endswith(f":{sym}")
                for sym in held_symbols
            ):
                continue
        relevant.append(blocker_str)
    return list(dict.fromkeys(relevant))


def portfolio_scan_binding(
    portfolio: Mapping[str, Any],
    *,
    held_symbols: Sequence[str],
    reserve_ratio: Decimal,
) -> dict[str, Any]:
    permissions = portfolio.get("board_buy_permissions")
    permissions = dict(permissions) if isinstance(permissions, Mapping) else {}
    capital = {
        "valuation_snapshot_id": portfolio["valuation_snapshot_id"],
        "valuation_status": portfolio["valuation_status"],
        "total_equity": portfolio["total_equity"],
        "cash": portfolio.get("cash"),
        "fact_authority": portfolio.get("fact_authority"),
        "cash_buffer_ratio": str(reserve_ratio),
        "board_buy_permissions": permissions,
        "stock_position_market_values": portfolio.get("stock_position_market_values"),
    }
    result: dict[str, Any] = {
        "valuation_snapshot_id": portfolio["valuation_snapshot_id"] or None,
        "valuation_status": portfolio["valuation_status"],
        "held_symbol_fingerprint": "sha256:" + content_fingerprint(held_symbols),
        "held_stock_count": len(held_symbols),
        "available_cash": portfolio.get("cash"),
        "fact_authority": portfolio.get("fact_authority"),
        "cash_buffer_ratio": str(reserve_ratio),
        "board_buy_permissions_fingerprint": permissions.get("evidence_fingerprint"),
        "capital_constraint_fingerprint": "sha256:" + content_fingerprint(capital),
    }
    if portfolio.get("ledger_fingerprint") is not None:
        result["ledger_fingerprint"] = str(portfolio["ledger_fingerprint"])
        result["ledger_cutoff_id"] = int(portfolio.get("ledger_cutoff_id") or 0)
    if portfolio.get("total_equity") is not None:
        result["bound_equity"] = float(portfolio["total_equity"])
    return result


def nonnegative_decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    return number if number.is_finite() and number >= 0 else None


def decision_window_blockers(
    *,
    db: Any,
    decision_date: str,
    now: datetime,
) -> list[str]:
    try:
        parsed = date.fromisoformat(decision_date)
    except ValueError:
        return ["strategy_scan_decision_date_invalid"]
    current = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    shanghai = current.astimezone(SHANGHAI_TIME_ZONE)
    blockers: list[str] = []
    if shanghai.date() != parsed:
        blockers.append("strategy_scan_not_current_decision_date")
    if not (
        DECISION_WINDOW_START
        <= shanghai.time().replace(tzinfo=None)
        < DECISION_WINDOW_END
    ):
        blockers.append("strategy_scan_outside_reviewed_decision_window")
    try:
        dates = verified_trading_dates(
            db,
            start_date=decision_date,
            end_date=decision_date,
        )
    except ValueError:
        dates = []
    if dates != [decision_date]:
        blockers.append("strategy_scan_decision_date_not_verified_trading_day")
    return blockers


def prior_verified_trading_date(db: Any, decision_date: str) -> str | None:
    try:
        parsed = date.fromisoformat(decision_date)
        start = (parsed - timedelta(days=45)).isoformat()
        dates = verified_trading_dates(
            db,
            start_date=start,
            end_date=(parsed - timedelta(days=1)).isoformat(),
        )
    except ValueError:
        return None
    return dates[-1] if dates else None


def automation_safety_blockers(status: Mapping[str, Any]) -> list[str]:
    if status.get("status") == "unavailable":
        return ["strategy_scan_automation_safety_evidence_unavailable"]
    blockers: list[str] = []
    if status.get("kill_switch_enabled") is not False:
        blockers.append("strategy_scan_kill_switch_not_clear")
    if status.get("broker_submission_enabled") is not False:
        blockers.append("strategy_scan_broker_submission_must_remain_disabled")
    if status.get("manual_confirmation_required") is not True:
        blockers.append("strategy_scan_manual_confirmation_not_required")
    if str(status.get("default_execution_mode") or "") not in {
        "manual_confirmation",
        "paper_shadow",
        "dry_run",
    }:
        blockers.append("strategy_scan_execution_mode_not_safe")
    return blockers


def history_start(config: Any, market_date: str) -> str:
    end = date.fromisoformat(market_date)
    start = end - timedelta(days=540)
    configured = str(getattr(config, "start_date", "") or "").strip()
    if configured:
        try:
            start = date.fromisoformat(configured)
        except ValueError:
            pass
    return start.isoformat()


def promoted_history_start(promoted, config, market_date):
    """Load each frozen policy's full initialization; legacy retains runtime scope."""
    return (
        min(
            str(item["history_start"])
            if item.get("portfolio_policy_id") or item.get("history_start")
            else history_start(config, market_date)
            for item in promoted
        )
        if promoted
        else history_start(config, market_date)
    )


def resolve_daily_bar_receipt_provider(
    *,
    data_store: Any,
    start_date: str,
    end_date: str,
    config: Any = None,
    snapshot: Mapping[str, Any] | None = None,
    preferred_provider: str | None = None,
) -> str:
    """Resolve the authoritative daily bar receipt provider for replay."""
    preferred = str(preferred_provider or "").strip()
    available_providers: list[str] = []
    if hasattr(data_store, "list_market_daily_ingestion_receipt_providers"):
        try:
            available_providers = (
                data_store.list_market_daily_ingestion_receipt_providers(
                    start_date=start_date,
                    end_date=end_date,
                )
            )
        except Exception:
            available_providers = []

    if preferred:
        return preferred

    snapshot_provider = str(
        (snapshot.get("provider_name") if isinstance(snapshot, Mapping) else "") or ""
    ).strip()
    if (
        snapshot_provider
        and available_providers
        and snapshot_provider in available_providers
    ):
        return snapshot_provider

    config_candidates: list[str] = []
    if config is not None:
        try:
            from data.source_policy import MarketDataUseCase
            from data.source_routing import configured_data_provider_names

            config_candidates.extend(
                configured_data_provider_names(config, MarketDataUseCase.DAILY_BARS)
            )
        except Exception:
            pass
        data_source = str(getattr(config, "data_source", "") or "").strip()
        if data_source and data_source not in config_candidates:
            config_candidates.append(data_source)

    for candidate in config_candidates:
        if candidate in available_providers:
            return candidate

    if len(available_providers) == 1:
        return available_providers[0]
    if available_providers:
        return available_providers[0]

    if config_candidates:
        return config_candidates[0]
    if snapshot_provider:
        return snapshot_provider
    return str(getattr(config, "data_source", "") or "").strip()


def formula_history_rows(
    formula_ast: Mapping[str, Any], *, minimum_history_rows: int = 1
) -> int:
    def expression_rows(expression: Any) -> int:
        if not isinstance(expression, Mapping):
            return 1
        if formula_uses_floor(expression):
            rows = expression_lookback_rows(expression)
            if rows is None:
                raise ValueError("floor_finite_history_required")
            return rows
        if formula_uses_observed_elapsed(expression):
            rows = expression_lookback_rows(expression)
            if rows is None:
                raise ValueError("observed_elapsed_finite_history_required")
            return rows
        if formula_uses_market_weekday(expression):
            rows = expression_lookback_rows(expression)
            if rows is None:
                raise ValueError("market_weekday_finite_history_required")
            return rows
        op = str(expression.get("op") or "")
        if op == "rolling_max_close_ratio":
            return int(expression["window"]) + 1
        if op in {"field", "constant"}:
            return 1
        if op in {"lag", "delta", "return"}:
            return expression_rows(expression.get("input")) + int(
                expression.get("period") or 0
            )
        if op in {
            "rolling_mean",
            "rolling_std",
            "rolling_max",
            "rolling_min",
            "zscore",
            "ema",
            "rsi",
        }:
            return expression_rows(expression.get("input")) + max(
                int(expression.get("window") or 1) - 1,
                0,
            )
        if op == "atr":
            return int(expression.get("window") or 1)
        if op in {
            "add",
            "subtract",
            "multiply",
            "divide",
            "gt",
            "gte",
            "lt",
            "lte",
            "equal",
            "and",
            "or",
            "cross",
        }:
            rows = max(
                expression_rows(expression.get("left")),
                expression_rows(expression.get("right")),
            )
            return rows + (1 if op == "cross" else 0)
        if op == "not":
            return expression_rows(expression.get("input"))
        if op == "cross_sectional_rank":
            return expression_rows(expression.get("input"))
        return 1

    entry = formula_ast.get("entry")
    if isinstance(entry, Mapping) and formula_requires_cross_section(entry):
        entry_rows = expression_lookback_rows(
            entry, minimum_history_rows=minimum_history_rows
        )
        if entry_rows is None:
            raise ValueError("formula_cross_section_finite_history_required")
    else:
        entry_rows = expression_rows(entry)
    return max(entry_rows, expression_rows(formula_ast.get("exit")))


def evaluate_promoted_strategy_market(
    *,
    promoted: Sequence[Mapping[str, Any]],
    market_date: str,
    snapshot: Mapping[str, Any],
    frames: Mapping[str, pd.DataFrame],
    receipts: Sequence[Mapping[str, Any]],
    trading_dates: Sequence[str],
    start_date: str,
    total_equity: float,
    held_stock_symbols: Sequence[str],
    policy: MarketUniversePolicy,
    decision_at: datetime | None = None,
    cross_sections: Mapping[str, FormulaCrossSectionInputs] | None = None,
    formula_frames: Mapping[str, Mapping[str, pd.DataFrame]] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Evaluate the one canonical market truth and signal path for every strategy."""

    truths: dict[str, dict[str, Any]] = {}
    raw_signals: list[dict[str, Any]] = []
    blockers: list[str] = []
    unavailable_policy_history: list[str] = []
    target_weight = 1.0 / policy.allocation_slots
    held = set(held_stock_symbols)
    for promoted_strategy in promoted:
        strategy_id = str(promoted_strategy["strategy_id"])
        strategy = dict(promoted_strategy["strategy"])
        formula_ast = strategy.get("formula_ast")
        selected_universe = tuple(
            str(symbol) for symbol in strategy.get("selected_universe") or []
        )
        strategy_start = str(promoted_strategy.get("history_start") or start_date)
        if formula_uses_exact_close_ratio(formula_ast or {}) and not (
            formula_frames or {}
        ).get(strategy_id):
            blockers.append(
                "strategy_cross_section_inputs:"
                + json.dumps(strategy_id, ensure_ascii=False)
                + ":exact_dataset_unavailable"
            )
            continue
        source_frames = (formula_frames or {}).get(strategy_id, frames)
        context = (cross_sections or {}).get(strategy_id)
        universe_size = (
            len(context.declared_symbols)
            if context is not None
            else len(selected_universe)
        )
        strategy_frames = (
            {
                symbol: frame.loc[
                    pd.to_datetime(frame["timestamp"]).dt.date
                    >= date.fromisoformat(strategy_start)
                ].copy()
                for symbol, frame in source_frames.items()
            }
            if promoted_strategy.get("history_start")
            else source_frames
        )
        strategy_dates = [day for day in trading_dates if day >= strategy_start]
        strategy_receipts = [
            row
            for row in receipts
            if str(row.get("trade_date") or "") >= strategy_start
        ]
        if promoted_strategy.get("portfolio_policy_id") and set(strategy_dates) - {
            str(row.get("trade_date") or "") for row in strategy_receipts
        }:
            blocker = f"strategy_frozen_history_unavailable:{strategy_id}"
            truths[strategy_id] = {
                "status": "blocked",
                "blockers": [blocker],
                "minimum_history_rows": policy.minimum_history_rows,
            }
            unavailable_policy_history.append(blocker)
            continue
        try:
            if not isinstance(formula_ast, Mapping):
                raise FormulaValidationError("formula_must_be_object")
            formula_ast = validate_formula_ast(formula_ast, universe_size=universe_size)
            truth = build_full_market_universe_truth(
                snapshot=snapshot,
                frames=strategy_frames,
                receipts=strategy_receipts,
                required_trading_dates=strategy_dates,
                start_date=strategy_start,
                end_date=market_date,
                initial_cash=total_equity,
                target_weight=target_weight,
                held_symbols=held_stock_symbols,
                minimum_history_rows=max(
                    policy.minimum_history_rows,
                    formula_history_rows(
                        formula_ast,
                        minimum_history_rows=policy.minimum_history_rows,
                    ),
                ),
                policy=policy,
            )
        except Exception as exc:
            blockers.append(
                f"strategy_full_market_truth_failed:{strategy_id}:"
                f"{type(exc).__name__}:{exc}"
            )
            continue
        truths[strategy_id] = truth
        prepared_sessions = None
        if formula_requires_cross_section(formula_ast):
            from server.ai_runtime.formula_portfolio import (
                formula_session_input_blockers,
                prepare_formula_sessions,
            )

            cross_section = (cross_sections or {}).get(strategy_id)
            # A caller must supply real, complete immutable facts at this cutoff.
            # The cash/lot-qualified truth pool cannot establish this context.
            if cross_section is not None and (
                decision_at is None
                or cross_section.as_of != decision_at
                or cross_section.historical_snapshot
            ):
                cross_section = None
            prepared_sessions = prepare_formula_sessions(
                formula_ast,
                strategy_frames,
                universe_size=universe_size,
                cross_section=cross_section,
            )
            blockers.extend(
                "strategy_cross_section_inputs:"
                + json.dumps(strategy_id, ensure_ascii=False)
                + ":"
                + blocker
                for blocker in formula_session_input_blockers(
                    prepared_sessions, date.fromisoformat(market_date)
                )
            )
        has_truth_blockers = truth.get("status") != "complete"
        if has_truth_blockers:
            blockers.extend(
                f"strategy_full_market_truth:{strategy_id}:{item}"
                for item in truth.get("blockers") or []
            )
            # Fail-closed for new buy candidates only; held positions may still exit
            eligible_symbols: list[str] = []
        else:
            eligible_symbols = list(truth.get("eligible_symbols") or [])
        evaluated_signals = evaluate_strategy_signals(
            strategy_id=strategy_id,
            formula_ast=formula_ast,
            universe_size=universe_size,
            target_weight=target_weight,
            frames=strategy_frames,
            eligible_symbols=eligible_symbols,
            maintenance_symbols=list(truth.get("maintenance_symbols") or []),
            held_symbols=held,
            market_date=market_date,
            prepared_sessions=prepared_sessions,
        )
        if promoted_strategy.get("portfolio_policy_id"):
            for signal in evaluated_signals:
                signal["portfolio_policy_id"] = promoted_strategy["portfolio_policy_id"]
        raw_signals.extend(evaluated_signals)
    if not raw_signals:
        # An unobservable policy cannot be reported as an ordinary no-signal day.
        blockers.extend(unavailable_policy_history)
    return truths, raw_signals, blockers


def truth_projection(strategy_id: str, truth: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "strategy_id": strategy_id,
        "status": truth.get("status"),
        "trade_date": truth.get("trade_date"),
        "market_universe_snapshot_id": truth.get("market_universe_snapshot_id"),
        "active_stock_member_count": truth.get("active_stock_member_count"),
        "eligible_stock_count": truth.get("eligible_stock_count"),
        "maintenance_symbols": list(truth.get("maintenance_symbols") or []),
        "excluded_reason_counts": dict(truth.get("excluded_reason_counts") or {}),
        "minimum_history_rows": truth.get("minimum_history_rows"),
        "evidence_fingerprint": truth.get("evidence_fingerprint"),
        "blockers": list(truth.get("blockers") or []),
    }


def json_object(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return dict(value)
    if not value:
        return {}
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def positive_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and parsed > 0 else None


def market_evaluation_cache_key(
    *,
    market_date: str,
    snapshot_id: str,
    receipt_fingerprints: Sequence[str],
    trading_dates: Sequence[str],
    start_date: str,
    total_equity: float | Decimal | str,
    held_symbols: Sequence[str],
    policy_fingerprint: str,
    promoted_strategies: Sequence[Mapping[str, Any]],
    formula_bindings: Mapping[str, Any] | None = None,
) -> tuple[Any, ...]:
    promoted_key = tuple(
        sorted(
            (
                str(p.get("strategy_id") or ""),
                str(p.get("strategy_artifact_fingerprint") or ""),
                str(p.get("order_generation_gate_fingerprint") or ""),
                str(p.get("qualification_fingerprint") or ""),
                str(p.get("history_start") or ""),
            )
            for p in promoted_strategies
        )
    )
    bindings_key = (
        tuple(
            sorted(
                (
                    str(k),
                    content_fingerprint(v) if isinstance(v, (dict, list)) else str(v),
                )
                for k, v in (formula_bindings or {}).items()
            )
        )
        if formula_bindings
        else ()
    )
    receipts_key = tuple(sorted(str(r) for r in receipt_fingerprints if r))
    dates_key = tuple(str(d) for d in trading_dates)
    held_key = tuple(sorted(str(s) for s in held_symbols if s))
    equity_dec = nonnegative_decimal(total_equity)
    equity_key = str(equity_dec) if equity_dec is not None else str(total_equity)
    return (
        market_date,
        snapshot_id,
        receipts_key,
        dates_key,
        start_date,
        equity_key,
        held_key,
        policy_fingerprint,
        promoted_key,
        bindings_key,
    )


__all__ = [
    "DECISION_WINDOW_END",
    "DECISION_WINDOW_START",
    "PROMOTED_STRATEGY_SCAN_EVALUATION_POLICY_VERSION",
    "SHANGHAI_TIME_ZONE",
    "SIGNAL_SELECTION_POLICY",
    "active_action_blockers",
    "automation_safety_blockers",
    "decision_window_blockers",
    "evaluate_promoted_strategy_market",
    "evaluate_strategy_signals",
    "formula_history_rows",
    "history_start",
    "json_object",
    "market_evaluation_cache_key",
    "portfolio_scan_binding",
    "positive_float",
    "prior_verified_trading_date",
    "promoted_history_start",
    "promoted_scan_evaluation_policy_fingerprint",
    "resolve_daily_bar_receipt_provider",
    "truth_projection",
]
