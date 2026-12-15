from decimal import Decimal

from analytics.paper_performance import evaluate_paper_health, paper_book_performance
from tests.backtest.test_paper_replay import DAYS, _bar, _cost, _replay, _target


def _book(replay):
    rows = replay["sessions"]
    for row in rows:
        row["benchmark"] = {"equity": replay["initial_cash"]}
    return {
        "id": replay["book_id"],
        "version": 1,
        "initial_cash": replay["initial_cash"],
        "evaluation_start": replay["evaluation_start"],
        "last_settled_session": replay["through_session"],
        "steps": [{"projection": row} for row in rows],
        "state": rows[-1],
        "fills": replay["fills"],
        "attempts": replay["attempts"],
        "policy": {
            "benchmark": {"policy_id": "sanitized_cash_comparator"},
            "corporate_action_mode": "price_only",
            "limitations": [],
        },
    }


def test_initial_cash_peak_and_fee_slippage_are_counted_once():
    replay = _replay(
        [_bar(day) for day in DAYS[:2]],
        [_target(1)],
        initial_cash=Decimal("2050"),
        cost_config=_cost(minimum="5", slip="1"),
    )
    report = paper_book_performance(_book(replay))
    assert report["equity"] == "1945"
    assert report["net_pnl"] == "-105"
    assert report["fees_paid"] == "5"
    assert report["slippage_cost"] == "100"
    assert Decimal(report["net_return"]) == Decimal("-0.051219512195")
    assert Decimal(report["max_drawdown"]) == -Decimal(report["net_return"])
    assert report["position_contributions"][0]["net_pnl"] == "-105"
    assert report["pnl_reconciliation_residual"] == "0"
    assert report["equity_series"][0]["equity"] == "2050"
    assert report["corporate_action_coverage_complete"] is False


def test_health_requires_enough_settled_evidence_and_pauses_only_simulation():
    report = paper_book_performance(
        _book(
            _replay(
                [_bar(day) for day in DAYS[:2]],
                [_target(1)],
                initial_cash=Decimal("2050"),
                cost_config=_cost(minimum="5", slip="1"),
            )
        )
    )
    policy = {
        "mode": "pause_on_breach",
        "minimum_settled_sessions": 2,
        "maximum_drawdown": "0.01",
        "minimum_net_excess_return": "-0.01",
    }
    assert evaluate_paper_health(report, policy)["status"] == "insufficient_evidence"
    policy["minimum_settled_sessions"] = 1
    health = evaluate_paper_health(report, policy)
    assert health["status"] == "threshold_breached"
    assert health["action"] == "pause_paper_target_acceptance"
    assert health["account_authority"] is False
    assert health["qualification_authority"] is False
    unavailable = {**report, "benchmark_status": "unavailable"}
    assert evaluate_paper_health(unavailable, policy)["action"] == "none"


def test_cash_days_before_any_accepted_target_cannot_satisfy_health_sample_requirement():
    report = paper_book_performance(_book(_replay([_bar(day) for day in DAYS[:3]], [])))
    policy = {
        "mode": "pause_on_breach",
        "minimum_settled_sessions": 1,
        "maximum_drawdown": "1",
        "minimum_net_excess_return": "0",
    }
    assert report["settled_sessions"] == 2
    assert report["accepted_publication_count"] == 0
    assert evaluate_paper_health(report, policy)["status"] == "insufficient_evidence"
    assert evaluate_paper_health(report, policy)["action"] == "none"


def test_frozen_paper_reviews_reuse_the_accepted_session_prefix():
    from datetime import date, timedelta

    from analytics.paper_reviews import paper_review_progress

    steps = []
    book = {
        "id": "separate-book",
        "initial_cash": "10000",
        "version": 2,
        "steps": steps,
        "evaluation_start": "2026-05-01",
        "policy": {"benchmark": {"policy_id": "same_market"}, "limitations": []},
    }
    for i in range(24):
        day = (date(2026, 5, 1) + timedelta(days=i)).isoformat()
        row = {
            "session": day,
            "cash": "5000",
            "positions": {},
            "dividend_income": "0",
            "dividend_receivable": "0",
            "equity": str(10000 - max(i - 2, 0) * 10),
            "benchmark": {"equity": "10000"},
        }
        if i in (3, 10):
            row["attempts"] = [
                {"session": day, "status": "filled", "publication_id": str(i)}
            ]
            row["fills"] = [
                {
                    "commission": "5",
                    "slippage": "1",
                    "fill_price": "10",
                    "fill_quantity": "100",
                }
            ]
        if i == 15:
            row.pop("benchmark")
        steps.append({"session": day, "book_version": 2, "projection": row})

    def replay(n):
        prefix = steps[:n]
        current = {
            **book,
            "steps": prefix,
            "state": prefix[-1]["projection"],
            "last_settled_session": prefix[-1]["session"],
            **{
                key: [v for step in prefix for v in step["projection"].get(key, [])]
                for key in ("fills", "attempts")
            },
        }
        current["performance"] = paper_book_performance(current)
        return paper_review_progress(current)

    assert replay(3)["sessions"] == 0
    assert replay(7)["reviews"] == []
    first = replay(8)
    assert first["waiting_sessions"] == 3
    assert first["next_review"] == 10
    assert first["reviews"][0]["fees_paid"] == "5"
    assert first["reviews"][0]["net_return"] == "-0.005"
    final = replay(24)
    assert final["reviews"][0] == first["reviews"][0]
    assert [r["sessions"] for r in final["reviews"]] == [5, 10, 20]
    assert final["reviews"][1]["net_excess_return"] == "-0.01"
    assert final["reviews"][1]["fees_paid"] == "10"
    assert final["reviews"][2]["net_excess_return"] is None
    assert "benchmark_unavailable" in final["reviews"][2]["flags"]
    assert final["qualification_authority"] is final["account_authority"] is False


def test_early_drawdown_is_opt_in_and_cannot_assess_excess_or_grant_authority():
    replay = _replay(
        [_bar(day) for day in DAYS[:2]],
        [_target(1)],
        initial_cash=Decimal("2050"),
        cost_config=_cost(minimum="5", slip="1"),
    )
    measured = paper_book_performance(_book(replay))
    measured.update(
        sessions_since_first_accepted_target=5, benchmark_status="unavailable"
    )
    rule = {
        "mode": "pause_on_breach",
        "minimum_settled_sessions": 60,
        "maximum_drawdown": "0.04",
        "minimum_net_excess_return": "0",
    }
    assert evaluate_paper_health(measured, rule)["action"] == "none"
    rule["drawdown_after_sessions"] = 5
    assert (
        evaluate_paper_health(
            {**measured, "sessions_since_first_accepted_target": 4}, rule
        )["action"]
        == "none"
    )
    result = evaluate_paper_health(measured, rule)
    assert result["action"] == "pause_paper_target_acceptance"
    assert result["breaches"] == ["maximum_drawdown"]
    assert not result["qualification_authority"]
    rule["mode"] = "report_only"
    assert evaluate_paper_health(measured, rule)["action"] == "review"
