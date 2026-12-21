from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from server.services.decision.daily_decision_policy_gates import (
    manual_quote_blockers,
    manual_review_deadline,
)
from server.services.decision.plan import apply_account_review, build_daily_trading_plan


def test_review_requires_fresh_evidence_for_every_manual_intent():
    plan = _plan()
    original = plan["order_intents"][0]
    now = datetime.fromisoformat("2026-07-01T09:35:00+08:00")
    assert manual_quote_blockers(plan, now) == []
    plan["order_intents"].append(
        {
            **original,
            "action_id": 2,
            "market_quote_timestamp": "2026-07-01T09:29:59+08:00",
        }
    )
    reasons = manual_quote_blockers(plan, now)
    assert manual_review_deadline(plan) == "2026-07-01T09:34:59+08:00"
    assert reasons == ["market_quote_too_old_for_decision"]
    blocked = apply_account_review(plan, reasons)
    assert blocked["conclusion_status"] == "review_blocked"
    assert manual_review_deadline(blocked) is None
    assert blocked["manual_ready_count"] == 0 and blocked["blocked_count"] == 2
    assert all(
        i["submission_status"] == "blocked_by_account_review"
        for i in blocked["order_intents"]
    )
    assert original["submission_status"] == "manual_confirmation_required"
    assert apply_account_review(plan, [])["manual_ready_count"] == 1
    plan["order_intents"][1].update(market_quote_timestamp=None, market_quote_price=12)
    assert set(manual_quote_blockers(plan, now)) == {
        "market_quote_timestamp_missing_or_invalid",
        "market_quote_not_bound_to_intent",
    }


def _fee_config() -> SimpleNamespace:
    return SimpleNamespace(
        account_commission_rate=0.00015,
        account_min_commission=5.0,
        broker_fee_schedule=SimpleNamespace(
            stock_a_commission_rate=0.00015,
            stock_a_min_commission=5.0,
            fund_etf_commission_rate=0.00012,
            fund_etf_min_commission=3.0,
            stamp_tax_rate=0.0005,
            transfer_fee_rate=0.00001,
            other_fee_rate=0,
            limitations=("broker_regulatory_fees_assumed_absorbed",),
        ),
    )


def _plan(
    *,
    candidate: dict | None = None,
    cash: float = 30000.0,
    total_equity: float = 50000.0,
    portfolio_extra: dict | None = None,
    positions: dict | None = None,
) -> dict:
    portfolio = {
        "cash": cash,
        "total_equity": total_equity,
        "position_count": len(positions or {}),
    }
    portfolio.update(portfolio_extra or {})
    return build_daily_trading_plan(
        decision_payload={
            "decision_date": "2026-07-01",
            "decision": (candidate or {}).get("action", "buy"),
            "summary": {
                "candidate_count": 1,
                "ready_for_manual_confirmation_count": 1,
                "portfolio": portfolio,
                "account_truth": {"gate_status": "pass"},
                "market_data": {"source_health": "live"},
            },
            "candidates": [candidate or _candidate()],
        },
        config=_fee_config(),
        positions=positions or {},
    )


def _candidate(
    *,
    action_id: int = 1,
    action: str = "buy",
    symbol: str = "600519",
    display_name: str = "贵州茅台",
    asset_class: str = "stock",
    target_weight: float = 0.2,
    price: float = 10.0,
    allocation_quantity: float | None = 1000.0,
    risk_status: str = "passed",
    manual_status: str = "ready_for_manual_confirmation",
    risk_reasons: list[str] | None = None,
    risk_decision_id: str | None = None,
    account_truth_import_run_id: str | None = None,
) -> dict:
    return {
        "action_id": action_id,
        "action": action,
        "symbol": symbol,
        "display_name": display_name,
        "asset_class": asset_class,
        "title": f"{action} candidate",
        "target_weight": target_weight,
        "price": price,
        "allocation_quantity": allocation_quantity,
        "risk_gate_status": risk_status,
        "risk_gate_reasons": risk_reasons or [],
        "manual_confirmation_required": True,
        "manual_confirmation_status": manual_status,
        "evidence": {
            "strategy": {"strategy_id": "dual_ma"},
            "risk_gate": {
                "status": risk_status,
                "passed": risk_status == "passed",
                "decision_id": risk_decision_id,
            },
            "account_truth": {
                "gate_status": "pass",
                "import_run_id": account_truth_import_run_id,
            },
            "data_freshness": {
                "status": "live",
                "price": price,
                "quote_timestamp": "2026-07-01T09:30:00+08:00",
                "quote_source": "fixture",
            },
        },
    }


def test_trading_plan_carries_risk_and_account_truth_evidence_refs() -> None:
    plan = _plan(
        candidate=_candidate(
            risk_decision_id="RISK-123",
            account_truth_import_run_id="import-456",
        )
    )

    refs = plan["order_intents"][0]["evidence_refs"]
    assert "risk:RISK-123" in refs
    assert "account_truth:import-456" in refs


def test_daily_candidate_plan_rejects_etf_and_fund_candidates() -> None:
    for asset_class in ("etf", "fund"):
        plan = _plan(
            candidate=_candidate(
                symbol="510300",
                asset_class=asset_class,
            )
        )

        assert plan["order_intents"] == []
        assert plan["blockers"][0]["reason"] == (
            "asset_class_outside_daily_candidate_scope"
        )
        assert plan["blockers"][0]["target"] == "strategy-lab"


def test_trading_plan_blocker_summary_preserves_specific_risk_gate_reasons() -> None:
    plan = build_daily_trading_plan(
        decision_payload={
            "decision_date": "2026-07-01",
            "decision": "review_required",
            "summary": {
                "candidate_count": 2,
                "ready_for_manual_confirmation_count": 0,
                "portfolio": {"cash": 30000.0, "total_equity": 50000.0},
                "account_truth": {"gate_status": "pass"},
                "market_data": {"source_health": "live"},
            },
            "candidates": [
                _candidate(
                    action_id=1,
                    symbol="510300",
                    risk_status="blocked",
                    manual_status="blocked_by_risk_gate",
                    risk_reasons=["cash reserve would fall below min_cash_reserve"],
                ),
                _candidate(
                    action_id=2,
                    symbol="600519",
                    risk_status="blocked",
                    manual_status="blocked_by_risk_gate",
                    risk_reasons=[
                        "projected position weight exceeds max_position_weight"
                    ],
                ),
            ],
        },
        config=_fee_config(),
    )

    assert plan["conclusion_status"] == "risk_blocked"
    assert plan["blocker_summary"] == [
        {
            "category": "risk",
            "target": "risk",
            "count": 2,
            "reasons": [
                "cash reserve would fall below min_cash_reserve",
                "projected position weight exceeds max_position_weight",
            ],
            "sample_symbols": ["510300", "600519"],
        }
    ]


def _constraint_map(intent: dict) -> dict[str, dict]:
    return {item["id"]: item for item in intent["constraint_checks"]}


def test_trading_plan_turns_manual_ready_candidate_into_order_intent_preview() -> None:
    plan = build_daily_trading_plan(
        decision_payload={
            "decision_date": "2026-07-01",
            "decision": "buy",
            "summary": {
                "candidate_count": 1,
                "ready_for_manual_confirmation_count": 1,
                "portfolio": {
                    "cash": 30000.0,
                    "total_equity": 50000.0,
                    "position_count": 0,
                },
                "account_truth": {"gate_status": "pass"},
                "market_data": {"source_health": "live"},
            },
            "candidates": [_candidate(allocation_quantity=300.0)],
        },
        config=_fee_config(),
        positions={
            "600519": {
                "quantity": 200.0,
                "avg_cost": 8.0,
                "market_value": 2000.0,
            }
        },
    )

    assert plan["schema_version"] == "karkinos.daily_trading_plan.v1"
    assert plan["conclusion_status"] == "manual_confirmation_ready"
    assert plan["candidate_pool_count"] == 1
    assert plan["manual_ready_count"] == 1
    assert plan["order_intent_count"] == 1
    assert plan["account_truth"]["gate_status"] == "pass"
    assert plan["account_truth"]["has_evidence"] is True
    assert plan["account_truth"]["blocking_reasons"] == []

    intent = plan["order_intents"][0]
    assert intent["action_id"] == 1
    assert intent["symbol"] == "600519"
    assert intent["display_name"] == "贵州茅台"
    assert intent["side"] == "buy"
    assert intent["target_weight"] == pytest.approx(0.2)
    assert intent["estimated_price"] == pytest.approx(10.0)
    assert intent["market_quote_price"] == pytest.approx(10.0)
    assert intent["market_quote_timestamp"] == "2026-07-01T09:30:00+08:00"
    assert intent["market_quote_source"] == "fixture"
    assert intent["estimated_quantity"] == pytest.approx(300.0)
    assert intent["estimated_gross_amount"] == pytest.approx(3000.0)
    assert intent["fee_breakdown"]["commission"] == "5.00"
    assert intent["fee_breakdown"]["transfer_fee"] == "0.030000"
    assert intent["estimated_total_fee"] == pytest.approx(5.03)
    assert intent["estimated_net_cash_impact"] == pytest.approx(-3005.03)
    assert intent["quantity_basis"] == "portfolio_allocation_quantity"
    assert intent["position_effect"] == {
        "current_quantity": 200.0,
        "current_avg_cost": 8.0,
        "current_market_value": 2000.0,
        "estimated_quantity_after": 500.0,
        "estimated_avg_cost_after": pytest.approx((200 * 8 + 3000 + 5.03) / 500),
        "cost_basis_method": "weighted_average_preview",
    }
    assert intent["submission_status"] == "manual_confirmation_required"
    assert intent["cash_status"] == "sufficient"
    assert intent["cash_shortfall"] == 0.0
    checks = _constraint_map(intent)
    assert checks["trading_unit"]["status"] == "pass"
    assert checks["fee_tax_preview"]["status"] == "pass"
    assert checks["cash_buffer"]["status"] == "pass"
    assert checks["concentration"]["status"] == "pass"
    assert intent["does_not_submit_broker_order"] is True


@pytest.mark.parametrize("action", ["buy", "sell"])
@pytest.mark.parametrize("allocation_quantity", ["missing", None, 0.0])
def test_trading_plan_does_not_replace_missing_or_zero_allocation(
    action: str, allocation_quantity: str | float | None
) -> None:
    candidate = _candidate(action=action) | {
        "quantity": 1000.0,
        "shares": 1000.0,
        "current_quantity": 1000.0,
        "position_quantity": 1000.0,
    }
    if allocation_quantity == "missing":
        candidate.pop("allocation_quantity")
    else:
        candidate["allocation_quantity"] = allocation_quantity

    plan = _plan(
        candidate=candidate,
        positions={
            "600519": {
                "quantity": 200.0,
                "avg_cost": 8.0,
                "market_value": 2000.0,
            }
        },
    )

    assert plan["order_intents"] == []
    assert plan["manual_ready_count"] == 0
    assert plan["conclusion_status"] == "no_manual_action"
    assert plan["blocked_count"] == 1
    assert plan["blockers"][0]["reason"] == "insufficient_order_intent_inputs"


def test_zero_buy_allocation_keeps_the_portfolio_reason_in_the_public_plan():
    candidate = _candidate(allocation_quantity=0) | {
        "allocation_status": "no_buy_capacity_or_target_delta"
    }
    plan = apply_account_review(
        _plan(candidate=candidate), ["reserved_buy_unallocated"]
    )
    assert plan["manual_ready_count"] == 0
    assert plan["blockers"][0]["reason"] == "no_buy_capacity_or_target_delta"
    assert plan["blockers"][0]["manual_confirmation_status"] == "blocked"


def test_trading_plan_prices_allocated_quantity_with_current_quote() -> None:
    candidate = _candidate(price=10.0, allocation_quantity=800.0)
    candidate["evidence"]["data_freshness"]["price"] = 12.5

    plan = _plan(candidate=candidate)

    intent = plan["order_intents"][0]
    assert intent["estimated_price"] == pytest.approx(12.5)
    assert intent["market_quote_price"] == pytest.approx(12.5)
    assert intent["estimated_quantity"] == pytest.approx(800.0)
    assert intent["estimated_gross_amount"] == pytest.approx(10000.0)


def test_trading_plan_emits_paper_shadow_intent_before_manual_ticket() -> None:
    candidate = _candidate(manual_status="paper_shadow_review_required")
    candidate["evidence"]["strategy"]["order_generation_gate"] = {
        "status": "pass",
        "paper_shadow_evaluation_only": True,
        "does_not_authorize_execution": True,
        "promotion": {
            "strategy_advancement_gate_fingerprint": "advancement-fingerprint",
            "fee_schedule_binding": {
                "fee_schedule_review_fingerprint": "fee-review-fingerprint",
            },
        },
    }

    plan = _plan(candidate=candidate)

    assert plan["conclusion_status"] == "paper_shadow_required"
    assert plan["primary_target"] == "operations"
    assert plan["manual_ready_count"] == 0
    assert plan["paper_shadow_ready_count"] == 1
    assert plan["order_intent_count"] == 1
    assert plan["blocked_count"] == 0
    intent = plan["order_intents"][0]
    assert intent["submission_status"] == "paper_shadow_required"
    assert "strategy_advancement:advancement-fingerprint" in intent["evidence_refs"]
    assert "reviewed_fee_schedule:fee-review-fingerprint" in intent["evidence_refs"]
    assert intent["does_not_submit_broker_order"] is True


def test_trading_plan_blocks_paper_shadow_without_current_advancement_gate() -> None:
    candidate = _candidate(manual_status="paper_shadow_review_required")
    candidate["evidence"]["strategy"]["order_generation_gate"] = {
        "status": "blocked",
        "blockers": ["strategy_promotion_evidence_missing"],
    }

    plan = _plan(candidate=candidate)

    assert plan["conclusion_status"] == "no_manual_action"
    assert plan["manual_ready_count"] == 0
    assert plan["paper_shadow_ready_count"] == 0
    assert plan["order_intent_count"] == 0
    assert plan["blocked_count"] == 1
    assert plan["blockers"][0]["reason"] == ("strategy_advancement_review_required")
    assert plan["blockers"][0]["target"] == "strategy-lab"


def test_trading_plan_blocks_buy_intent_when_cash_is_insufficient() -> None:
    plan = build_daily_trading_plan(
        decision_payload={
            "decision_date": "2026-07-01",
            "decision": "buy",
            "summary": {
                "candidate_count": 1,
                "ready_for_manual_confirmation_count": 1,
                "portfolio": {
                    "cash": 1000.0,
                    "total_equity": 50000.0,
                    "position_count": 0,
                },
                "account_truth": {"gate_status": "pass"},
                "market_data": {"source_health": "live"},
            },
            "candidates": [_candidate()],
        },
        config=_fee_config(),
    )

    assert plan["conclusion_status"] == "cash_shortfall"
    assert plan["primary_target"] == "portfolio"
    assert plan["manual_ready_count"] == 0
    assert plan["order_intent_count"] == 1
    assert plan["blocked_count"] == 1

    intent = plan["order_intents"][0]
    assert intent["cash_status"] == "insufficient_cash"
    assert intent["cash_shortfall"] == pytest.approx(9005.1)
    assert intent["submission_status"] == "blocked_by_cash_shortfall"
    assert plan["blockers"][0]["reason"] == "insufficient_cash"
    assert plan["blockers"][0]["target"] == "portfolio"


def test_trading_plan_blocks_buy_intent_when_cash_buffer_would_be_breached() -> None:
    plan = _plan(cash=11500.0)

    assert plan["conclusion_status"] == "portfolio_blocked"
    assert plan["manual_ready_count"] == 0
    assert plan["blocked_count"] == 1

    intent = plan["order_intents"][0]
    assert intent["submission_status"] == "blocked_by_cash_buffer"
    assert intent["cash_status"] == "cash_buffer_breached"
    checks = _constraint_map(intent)
    assert checks["cash_buffer"]["status"] == "blocked"
    assert checks["cash_buffer"]["required_cash"] == pytest.approx(1500.0)
    assert plan["blockers"][0]["reason"] == "cash_buffer_breached"


def test_trading_plan_blocks_intent_when_concentration_limit_would_be_breached() -> (
    None
):
    plan = _plan(
        candidate=_candidate(target_weight=0.5, allocation_quantity=1500.0),
        cash=40000.0,
        positions={
            "600519": {
                "quantity": 1000.0,
                "avg_cost": 10.0,
                "market_value": 10000.0,
            }
        },
    )

    assert plan["conclusion_status"] == "portfolio_blocked"
    intent = plan["order_intents"][0]
    assert intent["submission_status"] == "blocked_by_concentration"
    checks = _constraint_map(intent)
    assert checks["concentration"]["status"] == "blocked"
    assert checks["concentration"]["estimated_weight_after"] > 0.35
    assert plan["blockers"][0]["reason"] == "concentration_limit_breached"


def test_trading_plan_blocks_sell_when_t1_available_quantity_is_insufficient() -> None:
    plan = _plan(
        candidate=_candidate(
            action="sell", target_weight=0.0, price=12.0, allocation_quantity=300.0
        ),
        positions={
            "600519": {
                "quantity": 300.0,
                "avg_cost": 8.0,
                "market_value": 3600.0,
                "t1_available_quantity": 100.0,
            }
        },
    )

    intent = plan["order_intents"][0]
    assert intent["submission_status"] == "blocked_by_t1_available_quantity"
    checks = _constraint_map(intent)
    assert checks["t1_available_quantity"]["status"] == "blocked"
    assert checks["t1_available_quantity"]["available_quantity"] == 100.0
    assert plan["blockers"][0]["reason"] == "t1_available_quantity_insufficient"


def test_trading_plan_blocks_sell_when_candidate_explicitly_has_zero_t1_available_quantity() -> (
    None
):
    for field in ("t1_available_quantity", "sellable_quantity", "available_quantity"):
        plan = _plan(
            candidate=_candidate(
                action="sell", target_weight=0.0, price=12.0, allocation_quantity=100.0
            )
            | {field: 0, "quantity": 100.0},
            positions={
                "600519": {
                    "quantity": 100.0,
                    "avg_cost": 8.0,
                    "market_value": 1200.0,
                }
            },
        )

        intent = plan["order_intents"][0]
        assert intent["submission_status"] == "blocked_by_t1_available_quantity"
        checks = _constraint_map(intent)
        assert checks["t1_available_quantity"]["status"] == "blocked"
        assert checks["t1_available_quantity"]["available_quantity"] == 0.0
        assert checks["t1_available_quantity"]["estimated_quantity"] == 100.0
        assert plan["blockers"][0]["reason"] == "t1_available_quantity_insufficient"


def test_trading_plan_blocks_china_market_price_and_status_constraints() -> None:
    scenarios = [
        (
            _candidate(action="buy", symbol="600001") | {"limit_status": "limit_up"},
            "blocked_by_limit_up",
            "limit_up_blocked",
        ),
        (
            _candidate(action="sell", symbol="600002", allocation_quantity=100.0)
            | {
                "limit_status": "limit_down",
                "quantity": 100,
                "t1_available_quantity": 100,
            },
            "blocked_by_limit_down",
            "limit_down_blocked",
        ),
        (
            _candidate(symbol="600003") | {"trading_status": "suspended"},
            "blocked_by_suspension",
            "security_suspended",
        ),
        (
            _candidate(symbol="600004", asset_class="stock")
            | {"special_treatment": True},
            "blocked_by_special_treatment",
            "special_treatment_risk",
        ),
    ]

    for candidate, submission_status, blocker_reason in scenarios:
        plan = _plan(candidate=candidate)
        intent = plan["order_intents"][0]
        assert intent["submission_status"] == submission_status
        assert plan["blockers"][0]["reason"] == blocker_reason


def test_trading_plan_blocks_when_drawdown_risk_threshold_is_breached() -> None:
    plan = _plan(portfolio_extra={"current_drawdown": 0.12})

    assert plan["conclusion_status"] == "risk_blocked"
    intent = plan["order_intents"][0]
    assert intent["submission_status"] == "blocked_by_drawdown"
    checks = _constraint_map(intent)
    assert checks["drawdown"]["status"] == "blocked"
    assert checks["drawdown"]["current_drawdown"] == pytest.approx(0.12)
    assert plan["blockers"][0]["reason"] == "drawdown_limit_breached"


def test_trading_plan_keeps_large_candidate_pool_out_of_manual_order_intents() -> None:
    candidates = [
        _candidate(
            action_id=index + 1,
            risk_status="not_checked",
            manual_status="awaiting_risk_gate",
        )
        for index in range(50)
    ]

    plan = build_daily_trading_plan(
        decision_payload={
            "decision_date": "2026-07-01",
            "decision": "review_required",
            "summary": {
                "candidate_count": 50,
                "ready_for_manual_confirmation_count": 0,
                "portfolio": {"cash": 30000.0, "total_equity": 50000.0},
                "account_truth": {"gate_status": "pass"},
                "market_data": {"source_health": "live"},
            },
            "candidates": candidates,
        },
        config=_fee_config(),
    )

    assert plan["candidate_pool_count"] == 50
    assert plan["manual_ready_count"] == 0
    assert plan["order_intent_count"] == 0
    assert plan["conclusion_status"] == "no_manual_action"
    assert plan["blocked_count"] == 50
    assert {item["reason"] for item in plan["blockers"]} == {"awaiting_risk_gate"}
    assert plan["blocker_summary"] == [
        {
            "category": "evidence_not_ready",
            "target": "risk",
            "count": 50,
            "reasons": ["awaiting_risk_gate"],
            "sample_symbols": ["600519"],
        }
    ]


def test_trading_plan_sell_intent_uses_current_position_for_remaining_quantity() -> (
    None
):
    plan = build_daily_trading_plan(
        decision_payload={
            "decision_date": "2026-07-01",
            "decision": "sell",
            "summary": {
                "candidate_count": 1,
                "ready_for_manual_confirmation_count": 1,
                "portfolio": {
                    "cash": 30000.0,
                    "total_equity": 50000.0,
                },
                "account_truth": {"gate_status": "pass"},
                "market_data": {"source_health": "live"},
            },
            "candidates": [
                _candidate(
                    action_id=3,
                    action="sell",
                    target_weight=0.0,
                    price=12.0,
                    allocation_quantity=300.0,
                )
            ],
        },
        config=_fee_config(),
        positions={
            "600519": {
                "quantity": 300.0,
                "avg_cost": 8.0,
                "market_value": 3600.0,
            }
        },
    )

    intent = plan["order_intents"][0]
    assert intent["side"] == "sell"
    assert intent["estimated_quantity"] == 300.0
    assert intent["estimated_net_cash_impact"] == pytest.approx(3593.164)
    assert intent["position_effect"] == {
        "current_quantity": 300.0,
        "current_avg_cost": 8.0,
        "current_market_value": 3600.0,
        "estimated_quantity_after": 0.0,
        "estimated_avg_cost_after": None,
        "cost_basis_method": "sell_reduces_position_preview",
    }


def test_trading_plan_blocks_manual_intents_when_account_truth_is_blocked() -> None:
    plan = build_daily_trading_plan(
        decision_payload={
            "decision_date": "2026-07-01",
            "decision": "review_required",
            "summary": {
                "candidate_count": 1,
                "ready_for_manual_confirmation_count": 1,
                "portfolio": {"cash": 30000.0, "total_equity": 50000.0},
                "account_truth": {"gate_status": "blocked"},
                "market_data": {"source_health": "live"},
            },
            "candidates": [_candidate()],
        },
        config=_fee_config(),
    )

    assert plan["manual_ready_count"] == 0
    assert plan["order_intent_count"] == 0
    assert plan["conclusion_status"] == "account_truth_blocked"
    assert plan["primary_target"] == "account-truth"
    assert plan["blockers"][0]["reason"] == "account_truth_blocked"
    assert plan["blocker_summary"] == [
        {
            "category": "account_truth",
            "target": "account-truth",
            "count": 1,
            "reasons": ["account_truth_blocked"],
            "sample_symbols": ["600519"],
        }
    ]


@pytest.mark.parametrize("side", ["sell", "buy"])
def test_stock_ticket_amounts_reconcile_at_the_quoted_decimal_price(side):
    from decimal import Decimal

    candidate = _candidate(action=side, price=9.71, allocation_quantity=100.0)
    plan = _plan(
        candidate=candidate, positions={"600519": {"quantity": 100.0, "avg_cost": 9.0}}
    )
    (intent,) = plan["order_intents"]
    assert intent["estimated_gross_amount"] == 971.0
    fee = Decimal(str(intent["estimated_total_fee"]))
    net = (Decimal(971) if side == "sell" else Decimal(-971)) - fee
    assert Decimal(str(intent["estimated_net_cash_impact"])) == net
    assert Decimal(str(intent["available_cash_after"])) == Decimal(30000) + net
    assert all(
        item["estimated_gross_amount"] == 971.0 for item in intent["constraint_checks"]
    )


def test_trade_preview_and_filled_book_share_buy_cost_and_cash():
    from datetime import datetime
    from decimal import Decimal

    from core.event_bus import EventBus
    from core.events import FillEvent
    from core.types import OrderSide, Symbol
    from domain.portfolio import Portfolio

    candidate = _candidate(allocation_quantity=300.0)
    plan = _plan(candidate=candidate)
    intent = plan["order_intents"][0]
    assert intent["submission_status"] == "manual_confirmation_required"
    book = Portfolio(EventBus(), initial_cash=Decimal(str(plan["available_cash"])))
    symbol = Symbol(candidate["symbol"])
    book.on_fill(
        FillEvent(
            timestamp=datetime.fromisoformat(intent["market_quote_timestamp"]),
            symbol=symbol,
            side=OrderSide.BUY,
            fill_id="actual",
            order_id="manual",
            fill_price=Decimal(str(intent["estimated_price"])),
            fill_quantity=Decimal(str(intent["estimated_quantity"])),
            commission=Decimal(str(intent["estimated_total_fee"])),
            fee_breakdown=intent["fee_breakdown"],
            slippage=Decimal(0),
        )
    )
    assert (
        float(book.positions[symbol].avg_cost)
        == intent["position_effect"]["estimated_avg_cost_after"]
    )
    assert book.cash == Decimal(str(intent["available_cash_after"]))


def test_unquoted_stock_fee_never_creates_a_free_confirmation(monkeypatch):
    monkeypatch.setattr(
        "server.services.decision.plan.resolve_manual_trade_fee_breakdown",
        lambda *a, **kw: None,
    )
    plan = _plan()
    assert not plan["order_intents"] and not plan["manual_ready_count"]
    assert plan["blocked_count"] == 1
