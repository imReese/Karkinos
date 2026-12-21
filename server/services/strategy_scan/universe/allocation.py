"""Account permissions, candidate priority and whole-lot cash reservations."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import Any

from domain.research_targets import FORMULA_CASH_BUFFER
from execution.manual_trade_fees import resolve_manual_trade_fee_breakdown
from server.ai_runtime.contracts import content_fingerprint
from server.contracts.recommendation_publication import permits_formula_targets
from server.services.market.market_universe_truth import (
    MarketUniversePolicy,
    normalize_a_share_members,
)
from server.services.portfolio.entry_costs import (
    entry_cost_blocker,
    modeled_stock_amount,
)
from server.services.strategy_scan.universe.evaluation import (
    json_object,
    nonnegative_decimal,
)

_RESTRICTED_BOARDS = frozenset({"chinext", "star", "beijing"})


def quote_selection_scope(
    *,
    inputs: Mapping[str, Any],
    raw_signals: list[dict[str, Any]],
    blocked_buys: list[dict[str, str]],
    selected: list[dict[str, Any]],
) -> dict[str, Any]:
    """Bind the quote request independently of changes to board-ineligible buys.

    Repricing a holding can move the one-lot cutoff. A buy already denied by
    board policy cannot compete for cash or a slot. Keep all other raw signals,
    including unselected alternatives, in their original order.
    """
    denied = {
        (row["strategy_id"], row["symbol"])
        for row in blocked_buys
        if row.get("reason")
        in {"board_permission_unknown", "board_permission_disabled"}
        and row.get("board") in _RESTRICTED_BOARDS
    }

    def excluded(row):
        return (row["strategy_id"], row["symbol"]) in denied

    # The final scan rebinds equity and market truth to the updated valuation.
    # The ledger, permissions, strategy, daily data and safety policy must agree.
    scope = dict(inputs)
    del scope["signal_selection_fingerprint"]
    scope["portfolio_binding"] = {
        key: value
        for key, value in inputs["portfolio_binding"].items()
        if key
        not in {
            "valuation_snapshot_id",
            "bound_equity",
            "capital_constraint_fingerprint",
        }
    }
    scope["strategy_bindings"] = [
        {
            key: value
            for key, value in item.items()
            if key != "universe_truth_fingerprint"
        }
        for item in inputs["strategy_bindings"]
    ]
    scope["raw_signals"] = [
        row for row in raw_signals if row["direction"] != "buy" or not excluded(row)
    ]
    scope["account_blocked_buys"] = [row for row in blocked_buys if not excluded(row)]
    # The raw source weights above stay bound. With a concrete reservation,
    # mark-to-market drift can change its effective weight but not its lots.
    scope["selected_signals"] = [
        {k: v for k, v in row.items() if k != "target_weight"}
        if row.get("allocation_quantity") and not row.get("portfolio_policy_id")
        else row
        for row in selected
    ]
    return scope


def select_ranked_signals(
    signals: list[dict[str, Any]],
    *,
    allocation_slots: int,
) -> list[dict[str, Any]]:
    exits = sorted(
        (item for item in signals if item["direction"] == "sell"),
        key=lambda item: (str(item["symbol"]), str(item["strategy_id"])),
    )
    buys = sorted(
        (item for item in signals if item["direction"] == "buy"),
        key=liquidity_rank,
    )
    selected_buys: list[dict[str, Any]] = []
    seen_symbols: set[str] = set()
    for item in buys:
        symbol = str(item["symbol"])
        if symbol in seen_symbols:
            continue
        seen_symbols.add(symbol)
        selected_buys.append(item)
        if len(selected_buys) == allocation_slots:
            break
    return [*exits, *selected_buys]


def aggregate_ranked_signals(
    signals: list[dict[str, Any]],
    *,
    allocation_slots: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Rank signals and surface ambiguous account-level exits without choosing one."""

    exit_strategy_ids_by_symbol: dict[str, list[str]] = {}
    for signal in signals:
        if signal.get("direction") != "sell":
            continue
        exit_strategy_ids_by_symbol.setdefault(str(signal["symbol"]), []).append(
            str(signal["strategy_id"])
        )
    blockers = [
        "promoted_strategy_exit_signal_conflict:"
        f"{symbol}:{','.join(sorted(set(strategy_ids)))}"
        for symbol, strategy_ids in sorted(exit_strategy_ids_by_symbol.items())
        if len(strategy_ids) > 1
    ]
    return (
        select_ranked_signals(signals, allocation_slots=allocation_slots),
        blockers,
    )


def board_buy_blocker(
    symbol: str,
    permission_evidence: Any,
    decision_date: str,
) -> str | None:
    """Resolve a stock's current buy permission independently of UI projection."""
    identity = normalize_a_share_members([symbol])
    board = identity[0]["board"] if identity else "unknown"
    if board == "unknown":
        return "board_permission_unknown"
    if board not in _RESTRICTED_BOARDS:
        return None
    evidence = permission_evidence if isinstance(permission_evidence, Mapping) else {}
    current = (
        evidence.get("status") == "current"
        and evidence.get("resolved_for_date") == decision_date
        and _prefixed_sha256(evidence.get("evidence_fingerprint"))
        and isinstance(evidence.get("boards"), Mapping)
    )
    permission = evidence["boards"].get(board) if current else None
    if permission != "enabled":
        return (
            "board_permission_disabled"
            if permission == "disabled"
            else "board_permission_unknown"
        )
    if board == "star":
        # The downstream account allocator still rounds STAR orders to
        # 100 shares; STAR's minimum buy order is 200 shares.
        return "unsupported_trade_unit"
    return None


def account_eligible_signals(
    signals: list[dict[str, Any]],
    *,
    config: Any,
    decision_date: str,
    portfolio: Mapping[str, Any],
    policy: MarketUniversePolicy,
    cash_buffer_ratio: Decimal,
    db: Any = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Keep research signals intact while choosing only affordable account buys."""
    signals, profile_blocked = policy_entry_signals(
        signals, portfolio=portfolio, decision_date=decision_date, db=db
    )
    # Sealed portfolios keep their reviewed cost model and grant. A manual
    # source, alone or mixed, always uses the same account budget and slots.
    buys = [row for row in signals if row.get("direction") == "buy"]
    if buys and all(row.get("portfolio_policy_id") for row in buys):
        selected, blocked, _ = _portfolio_account_signals(
            signals,
            portfolio=portfolio,
            cash_buffer_ratio=cash_buffer_ratio,
            decision_date=decision_date,
            db=db,
        )
    else:
        selected, blocked = allocate_ranked_account_signals(
            signals,
            ranked_buys=sorted(buys, key=liquidity_rank),
            config=config,
            decision_date=decision_date,
            portfolio=portfolio,
            policy=policy,
            cash_buffer_ratio=cash_buffer_ratio,
            db=db,
        )
    return selected, [*profile_blocked, *blocked]


def policy_entry_signals(signals, *, portfolio, decision_date, db):
    """Apply the frozen entry universe before ranking, preserving exit maintenance."""
    from domain.instrument import entry_board_symbols
    from domain.research_targets import FORMULA_PORTFOLIO_POLICY_ID
    from server.contracts.recommendation_publication import validate_entry_board_policy
    from server.services.account.account_board_permissions import (
        entry_board_policy_blocker,
    )

    selected, blocked = [], []
    profiles: dict[str, tuple[dict[str, Any] | None, str | None]] = {}
    for row in signals:
        if row.get("direction") != "buy" or not row.get("portfolio_policy_id"):
            selected.append(row)
            continue
        identity = str(row["strategy_id"])
        if identity not in profiles:
            try:
                if row["portfolio_policy_id"] != FORMULA_PORTFOLIO_POLICY_ID:
                    raise ValueError("portfolio_policy_conflict")
                state = db.get_strategy_promotion_state_sync(identity)
                payload = json_object(state.get("payload_json"))
                profile = validate_entry_board_policy(
                    payload["readiness"]["deployment_validation"].get(
                        "entry_board_policy"
                    )
                )
                permissions = portfolio.get("board_buy_permissions")
                blocker = entry_board_policy_blocker(
                    profile, permissions, decision_date=decision_date
                )
                profiles[identity] = profile, blocker
            except (
                AttributeError,
                KeyError,
                LookupError,
                TypeError,
                ValueError,
            ) as exc:
                profiles[identity] = None, str(exc)
        bound_profile, blocker = profiles[identity]
        if bound_profile is None:
            blocker = blocker or "portfolio_policy_conflict"
        elif not blocker and str(row["symbol"]) not in entry_board_symbols(
            bound_profile["allowed_boards"], [str(row["symbol"])]
        ):
            blocker = "frozen_entry_board_policy"
        if blocker:
            blocked.append(
                {
                    "strategy_id": identity,
                    "symbol": str(row["symbol"]),
                    "reason": blocker,
                }
            )
        else:
            selected.append(row)
    return selected, blocked


def liquidity_rank(row):
    return (
        -float(row["ranking_liquidity"]),
        str(row["symbol"]),
        str(row["strategy_id"]),
    )


def _reserved_weight(quantity: Decimal, price: Decimal, equity: Decimal) -> float:
    """Keep a whole lot through legacy float weights, bounded by the exact share cap."""
    amount = quantity * price
    weight = float(amount / equity)
    return (
        math.nextafter(weight, math.inf)
        if Decimal(str(weight)) * equity < amount
        else weight
    )


def _account_resources(portfolio):
    """Read one valuation for manual, policy and mixed-source reservations."""
    cash = nonnegative_decimal(portfolio.get("cash"))
    equity = nonnegative_decimal(portfolio.get("total_equity"))
    if (
        portfolio.get("fact_authority") != "persisted_valuation_snapshot"
        or cash is None
        or not equity
    ):
        return cash, equity, {}, "cash_evidence_missing"
    held = portfolio.get("stock_symbols") or []
    values = portfolio.get("stock_position_market_values")
    if values is None and not held:
        values = {}
    if not isinstance(values, Mapping):
        return cash, equity, {}, "position_value_evidence_missing"
    positions = {}
    for symbol, value in values.items():
        parsed = nonnegative_decimal(value)
        if parsed is None:
            return cash, equity, {}, "position_value_evidence_missing"
        if parsed:
            positions[str(symbol)] = parsed
    if any(str(s) not in positions for s in held):
        return cash, equity, {}, "position_value_evidence_missing"
    return cash, equity, positions, None


def allocate_ranked_account_signals(
    signals,
    *,
    ranked_buys,
    config,
    decision_date,
    portfolio,
    policy,
    cash_buffer_ratio,
    db,
):
    """Reserve one shared account budget in the caller's explicit priority order."""
    from domain.instrument import make_research_stock
    from domain.research_targets import allocate_formula_targets

    exits = [row for row in signals if row.get("direction") == "sell"]
    exit_symbols = {str(row["symbol"]) for row in exits}
    cash, equity, position_values, reason = _account_resources(portfolio)
    available = (
        max(Decimal(0), cash - equity * cash_buffer_ratio)
        if cash is not None and equity is not None
        else Decimal(0)
    )
    if len(position_values) >= policy.allocation_slots:
        # No sale has filled. Keep an explicit reason even when there are
        # no exits or accepted entries to show on the decision report.
        reason = reason or "position_limit"
    selected, blocked, seen = [], [], set()
    for row in ranked_buys:
        symbol = str(row["symbol"])
        if symbol in seen:
            continue
        seen.add(symbol)
        blocker = reason or (
            "account_exit_signal_conflict" if symbol in exit_symbols else None
        )
        if blocker or equity is None:
            blocked.append(
                {
                    "strategy_id": str(row["strategy_id"]),
                    "symbol": symbol,
                    "reason": blocker or "cash_evidence_missing",
                }
            )
            continue
        current_portfolio = {
            **portfolio,
            "cash": available,
            "stock_position_market_values": position_values,
            "stock_symbols": list(position_values),
        }
        if row.get("portfolio_policy_id"):
            accepted, rejected, allocation = _portfolio_account_signals(
                [row],
                portfolio=current_portfolio,
                cash_buffer_ratio=Decimal(0),
                decision_date=decision_date,
                db=db,
            )
            selected.extend(accepted)
            blocked.extend(rejected)
        else:
            board_reason = board_buy_blocker(
                symbol, portfolio.get("board_buy_permissions"), decision_date
            )
            if board_reason:
                identity = normalize_a_share_members([symbol])
                blocked.append(
                    {
                        "strategy_id": row["strategy_id"],
                        "symbol": symbol,
                        "board": identity[0]["board"] if identity else "unknown",
                        "reason": board_reason,
                    }
                )
                continue
            if len(position_values) >= policy.allocation_slots:
                continue
            price = nonnegative_decimal(row.get("frozen_close"))
            weight = nonnegative_decimal(
                row.get("target_weight", Decimal(1) / policy.allocation_slots)
            )
            if (
                price is None
                or price <= 0
                or weight is None
                or weight <= 0
                or weight > 1
            ):
                blocked.append(
                    {
                        "strategy_id": str(row["strategy_id"]),
                        "symbol": symbol,
                        "reason": "frozen_price_or_target_invalid",
                    }
                )
                continue

            def cost(instrument, quote_price, quantity):
                paid = modeled_stock_amount(
                    config, instrument, quote_price, quantity, direction="buy"
                )
                if paid is None:
                    return None
                return max(paid, quote_price * quantity * (1 + policy.fee_buffer_rate))

            lot = max(
                make_research_stock(symbol, symbol).lot_size, Decimal(policy.lot_size)
            )
            weight = min(weight, Decimal(1) / policy.allocation_slots)
            allocation = allocate_formula_targets(
                entries=[symbol],
                exits=sorted(exit_symbols),
                position_values=position_values,
                prices={symbol: price},
                liquidity={symbol: Decimal(str(row["ranking_liquidity"]))},
                lot_sizes={symbol: lot},
                cash=available,
                equity=equity,
                buy_cost=cost,
                max_positions=policy.allocation_slots,
                max_symbol_weight=weight,
                cash_buffer_ratio=Decimal(0),
            )
            quantity = allocation["entry_quantities"].get(symbol)
            why: str | None
            if quantity is None:
                why = allocation["rejected_entries"].get(symbol, "already_held")
                if why == "cash_or_lot_constraint":
                    minimum = cost(symbol, price, lot)
                    if minimum is None:
                        why = "cost_quote_unavailable"
                    elif available < minimum:
                        why = "insufficient_cash_for_one_lot"
            else:
                why = entry_cost_blocker(config, symbol, price, quantity)
            if why or quantity is None:
                blocked.append(
                    {
                        "strategy_id": row["strategy_id"],
                        "symbol": symbol,
                        "reason": why or "cash_or_lot_constraint",
                    }
                )
                continue
            # Tasks persist weights as floats. For a partial reservation the
            # nearest float can round below the exact lot (e.g. 1000/10500).
            # Use the first representable weight covering the reserved amount,
            # bounded by the original cap. The plan also caps the share count.
            task_weight = float(weight)
            if (quantity + lot) * price <= weight * equity:
                task_weight = min(
                    task_weight, _reserved_weight(quantity, price, equity)
                )
            selected.append(
                {
                    **row,
                    "target_weight": task_weight,
                    "allocation_quantity": int(quantity),
                }
            )
        if allocation is not None and symbol in allocation["entry_quantities"]:
            # A policy-selected but account-blocked top name keeps its slot;
            # replacing it with another name would change the validated ranking.
            position_values[symbol] = allocation["entry_quantities"][symbol] * Decimal(
                str(row["frozen_close"])
            )
            available -= allocation["purchase_costs"][symbol]
    return [*exits, *selected], blocked


def cash_buffer_ratio(config: Any) -> Decimal:
    configured = getattr(config, "trading_plan_min_cash_buffer_ratio", None)
    if configured is None:
        configured = getattr(config, "min_cash_buffer_ratio", None)
    ratio = nonnegative_decimal(configured)
    return ratio if ratio is not None and ratio <= 1 else FORMULA_CASH_BUFFER


def buy_candidates_cash_requirement(
    buys: Sequence[Mapping[str, Any]],
    *,
    config: Any,
    policy: Any,
    live_quotes_by_symbol: Mapping[str, Decimal],
    live_equity: Decimal,
) -> Decimal | None:
    """Compute fee-inclusive cash required by candidate buys without netting sells."""
    from domain.instrument import make_research_stock

    total_required = Decimal("0")
    policy_lot_size = int(getattr(policy, "lot_size", 100) or 100)
    config_lot_size = getattr(config, "lot_size", None)
    for row in buys:
        symbol = str(row["symbol"])
        price = (
            live_quotes_by_symbol.get(symbol)
            or nonnegative_decimal(row.get("frozen_close"))
            or Decimal("0")
        )
        if price <= 0:
            return None
        lot_size = make_research_stock(symbol, symbol).lot_size
        if (
            isinstance(config_lot_size, int)
            and not isinstance(config_lot_size, bool)
            and config_lot_size > 0
        ):
            lot_size = max(lot_size, Decimal(config_lot_size))
        lot_size = max(lot_size, Decimal(policy_lot_size))
        planned_qty = nonnegative_decimal(
            row.get("allocation_quantity") or row.get("quantity")
        )
        quantity = (
            max(planned_qty, Decimal(lot_size))
            if planned_qty is not None and planned_qty > 0
            else Decimal(lot_size)
        )
        if "allocation_quantity" in row and (not planned_qty or planned_qty % lot_size):
            return None
        if "allocation_quantity" in row and not row.get("portfolio_policy_id"):
            if (
                price * lot_size > live_equity / policy.allocation_slots
                or entry_cost_blocker(config, symbol, price, planned_qty)
            ):
                return None
            paid = modeled_stock_amount(
                config, symbol, price, planned_qty, direction="buy"
            )
            if paid is None:
                return None
            total_required += paid
            continue
        gross = price * quantity
        asset_class = str(row.get("asset_class") or "stock").strip().lower() or "stock"
        fee = resolve_manual_trade_fee_breakdown(
            config,
            asset_class=asset_class,
            direction="buy",
            quantity=float(quantity),
            price=float(price),
            symbol=symbol,
        )
        configured_fee = nonnegative_decimal(fee.total_fee) if fee is not None else None
        if configured_fee is None:
            return None
        total_required += gross + configured_fee
    return total_required


def _prefixed_sha256(value: Any) -> bool:
    text = str(value or "")
    return (
        len(text) == 71
        and text.startswith("sha256:")
        and all(character in "0123456789abcdef" for character in text[7:])
    )


def _portfolio_account_signals(
    signals, *, portfolio, cash_buffer_ratio, decision_date, db
):
    """The same complete-capital kernel, adapted to current account facts."""
    from domain.instrument import make_research_stock
    from domain.research_targets import (
        FORMULA_PORTFOLIO_POLICY_ID,
        allocate_formula_targets,
    )
    from server.persistence.strategy_research import StrategyResearchAuditStore
    from server.services.account.reviewed_fee_schedule import (
        resolve_frozen_deployment_fee_schedule,
    )

    exits = [row for row in signals if row["direction"] == "sell"]
    buys: dict[str, dict[str, Any]] = {}
    blocked = []
    cash, equity, values, reason = _account_resources(portfolio)
    calculators, capitals, validated_limits = {}, [], []
    for row in sorted(
        signals,
        key=lambda item: (
            -float(item.get("ranking_liquidity", 0)),
            str(item["symbol"]),
            str(item["strategy_id"]),
        ),
    ):
        if row["direction"] != "buy":
            continue
        symbol = row["symbol"]
        blocker = reason
        if row.get("portfolio_policy_id") != FORMULA_PORTFOLIO_POLICY_ID:
            blocker = blocker or "portfolio_policy_conflict"
        if blocker is None:
            try:
                identity = row["strategy_id"]
                if identity not in calculators:
                    state = db.get_strategy_promotion_state_sync(identity)
                    payload = json_object(state.get("payload_json"))
                    validation = payload["readiness"]["deployment_validation"]
                    final = StrategyResearchAuditStore(db._path).get_sealed_test(
                        validation["final_evaluation_id"]
                    )
                    binding = final["evidence"]["reservation"]
                    resolution = resolve_frozen_deployment_fee_schedule(
                        db, binding["fee_schedule"], tuple(r["symbol"] for r in signals)
                    )
                    if not (
                        date.fromisoformat(resolution.review.effective_start_date)
                        <= date.fromisoformat(decision_date)
                        <= date.fromisoformat(resolution.review.effective_end_date)
                    ):
                        blocker = "reviewed_fee_schedule_action_date_not_covered"
                    else:
                        capital = nonnegative_decimal(validation["initial_cash"])
                        limits = binding["publication_grant"]["risk_limits"]
                        if (
                            not capital
                            or not permits_formula_targets(limits)
                            or resolution.commission_calc is None
                        ):
                            raise ValueError("invalid_publication_binding")
                        calculators[identity] = resolution.commission_calc
                        capitals.append(capital)
                        validated_limits.append(limits)
                if blocker is None:
                    buys.setdefault(symbol, row)
            except (ValueError, KeyError, TypeError, LookupError, AttributeError):
                blocker = "validated_account_execution_binding_unavailable"
        if blocker:
            blocked.append(
                {
                    "strategy_id": str(row["strategy_id"]),
                    "symbol": str(symbol),
                    "reason": blocker,
                }
            )
    if not buys or equity is None or cash is None:
        return exits, blocked, None
    scoped_equity = min(equity, *capitals)
    held_values = values.values()
    for limits in validated_limits:
        if (
            len(held_values) > limits["max_positions"]
            or sum(held_values, Decimal(0)) / scoped_equity
            > Decimal(str(limits["max_gross_weight"]))
            or max(held_values, default=Decimal(0)) / scoped_equity
            > Decimal(str(limits["max_symbol_weight"]))
        ):
            blocked.extend(
                {
                    "strategy_id": str(row["strategy_id"]),
                    "symbol": symbol,
                    "reason": "current_portfolio_exceeds_publication_risk_bounds",
                }
                for symbol, row in buys.items()
            )
            return exits, blocked, None
    prices = {symbol: Decimal(str(row["frozen_close"])) for symbol, row in buys.items()}
    instruments = {symbol: make_research_stock(symbol, symbol) for symbol in buys}

    from server.services.backtest.backtest_costs import quote_formula_purchase

    def cost(symbol, price, quantity):
        return quote_formula_purchase(
            calculators[buys[symbol]["strategy_id"]],
            instruments[symbol],
            symbol,
            price,
            quantity,
        )

    try:
        decision = allocate_formula_targets(
            entries=list(buys),
            exits=[row["symbol"] for row in exits],
            position_values=values,
            prices=prices,
            liquidity={
                s: Decimal(str(row["ranking_liquidity"])) for s, row in buys.items()
            },
            lot_sizes={s: item.lot_size for s, item in instruments.items()},
            cash=cash,
            equity=scoped_equity,
            buy_cost=cost,
            cash_buffer_ratio=cash_buffer_ratio,
        )
    except ValueError as exc:
        blocked.extend(
            {
                "strategy_id": str(row["strategy_id"]),
                "symbol": symbol,
                "reason": "validated_cost_or_portfolio_constraint:" + str(exc),
            }
            for symbol, row in buys.items()
        )
        return exits, blocked, None
    selected = []
    for symbol in decision["selected_entries"]:
        selected.append(
            {
                **buys[symbol],
                "allocation_quantity": int(decision["entry_quantities"][symbol]),
                "target_weight": _reserved_weight(
                    decision["entry_quantities"][symbol], prices[symbol], equity
                ),
            }
        )
    blocked.extend(
        {"strategy_id": str(buys[s]["strategy_id"]), "symbol": s, "reason": why}
        for s, why in decision["rejected_entries"].items()
    )
    return [*exits, *selected], blocked, decision
