"""Replay visible morning quotes and execution facts on separate clocks."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from server.db import AppDatabase
from server.services.decision.recommendation_scorecard import _ticket_results
from server.services.decision.ticket_analysis import (
    add_ticket_analysis,
    intraday_delivery,
    morning_timing,
    price_attribution,
)
from tests.server.test_ticket_alerts import _publish

PUBLISHED = datetime.fromisoformat("2026-09-24T09:37:00+08:00")


def point(stamp, known, price):
    return (
        PUBLISHED + timedelta(seconds=stamp),
        PUBLISHED + timedelta(seconds=known),
        Decimal(price),
    )


def timing(points, seconds=600, side="buy"):
    return morning_timing(
        points,
        published=PUBLISHED,
        now=PUBLISHED + timedelta(seconds=seconds),
        side=side,
        limit=Decimal("22"),
    )


def test_checkpoint_uses_only_quotes_visible_then_and_bounds_adjacent_intervals():
    points = [
        point(20, 25, "22.10"),
        point(244, 250, "22.01"),
        point(298, 302, "22"),
        point(360, 368, "21.96"),
        None,
        point(420, 425, "21.90"),
    ]
    early = timing(points, 299)
    assert early["status"] == "pending" and early["five_minutes"] is None
    result = timing(points)
    assert result["status"] == "paired"
    assert result["first"]["delay_seconds"] == 25
    assert result["five_minutes"]["price"] == "22.01"
    assert result["first_within"] == result["return_after_five"]
    assert result["first_within"]["delay_seconds"] == 302
    assert result["within_samples"] == 3 and result["bracketed_seconds"] == 66
    sell = timing(points, side="sell")
    assert sell["first"]["within_limit"] and sell["five_minutes"]["within_limit"]
    assert sell["return_after_five"] is None


def test_late_or_missing_evidence_never_implies_an_observation_or_fill():
    assert timing([])["status"] == "incomplete"
    late = timing(
        [
            point(0, 10, "22"),
            point(1, 301, "21.5"),
            point(370, 380, "21.7"),
            point(7200, 7202, "21.3"),
        ],
        8000,
    )
    assert late["status"] == "incomplete" and late["five_minutes"] is None
    assert late["samples"] == 1 and late["first"]["delay_seconds"] == 380
    assert (
        timing([point(211, 212, "23"), None, point(351, 352, "20")])[
            "return_after_five"
        ]
        is None
    )
    assert (
        timing([point(1, 2, "23"), point(302, 303, "20")])["return_after_five"] is None
    )


@pytest.mark.parametrize(
    "side,price,improvement", [("buy", "21.9", "30"), ("sell", "21.9", "-30")]
)
def test_attribution_uses_actual_partial_shares_and_no_unlinked_cash(
    side, price, improvement
):
    actual = {
        "status": "fills_linked",
        "quantity": "300",
        "gross_amount": str(Decimal(price) * 300),
    }
    candidate = {
        "direction": side,
        "account_review": {
            "plan": {"limit_price": "22", "quantity": 400, "estimated_fee": "5.20"},
            "actual": actual,
        },
    }
    result = price_attribution(candidate, {"limit_close_difference": "-25.20"})
    assert Decimal(result["fill_vs_limit"]) == Decimal(improvement)
    assert Decimal(result["modeled_gross"]) == -20
    assert result["modeled_fee"] == "5.20"
    candidate["account_review"]["actual"] = {"status": "no_linked_record"}
    assert price_attribution(candidate, {}) == {}
    summary = _ticket_results([{"direction": side, "attribution": result}, candidate])
    assert summary[side]["linked_count"] == 1 and summary[side]["modeled_count"] == 1
    assert summary[side]["tickets"] == 2
    assert summary["sell" if side == "buy" else "buy"]["fill_vs_limit"] is None


def test_review_anchors_to_matching_verified_poll_and_rejects_cross_feed(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    before = PUBLISHED - timedelta(seconds=15)
    _publish(db, before, 22)
    _publish(db, PUBLISHED + timedelta(seconds=15), 22.1)
    _publish(
        db,
        PUBLISHED + timedelta(seconds=270),
        21.9,
        visible_at=PUBLISHED + timedelta(seconds=303),
    )
    _publish(db, PUBLISHED + timedelta(seconds=325), 21.95, source="another_feed")
    _publish(db, PUBLISHED + timedelta(seconds=390), 21.7)
    plan = dict(
        limit_price="22",
        quote_source="fixture_live",
        quote_timestamp=before.isoformat(),
        poll_run_id="poll:" + before.isoformat(),
    )
    row = dict(
        symbol="600869",
        direction="buy",
        source_ref="sample",
        report_authoritative=True,
        account_review={"plan": plan, "actual": {"status": "no_linked_record"}},
    )
    report = dict(
        status="formal_candidate",
        report_date="2026-09-24",
        attempts=[
            dict(started_at=before.isoformat(), finished_at=PUBLISHED.isoformat())
        ],
        candidates=[row],
    )

    def run():
        add_ticket_analysis(
            db, report, {"items": []}, PUBLISHED + timedelta(minutes=12)
        )
        return row["timing"]

    result = run()
    assert result["reference_kind"] == "scheduler_poll"
    assert result["samples"] == 3 and result["first"]["price"] == "22.1"
    assert result["five_minutes"]["price"] == "22.1"
    assert result["first_within"]["delay_seconds"] == 303
    assert result["return_after_five"]["delay_seconds"] == 303
    assert row["attribution"] == {}
    plan["limit_price"] = "21"
    assert run()["status"] == "unavailable"
    assert db.list_automation_runs_sync() == [] and db.list_orders_sync() == []


@pytest.mark.parametrize(
    "status,receipt,expected",
    [
        (
            "completed",
            {"status": "provider_accepted", "sent": True},
            "provider_accepted",
        ),
        (
            "not_sent",
            {"status": "failed", "sent": False, "error_type": "private"},
            "failed",
        ),
        ("completed", {"status": "provider_accepted", "sent": False}, "unverified"),
        ("not_sent", {"status": "expired", "sent": False}, "expired"),
        ("claimed", {}, "unverified"),
    ],
)
def test_intraday_receipt_cannot_claim_delivery_or_expose_provider_details(
    status, receipt, expected
):
    from types import SimpleNamespace

    day = "2026-09-24"
    row = {
        "run_type": "ticket_limit_notification",
        "execution_mode": "read_only_review",
        "run_date": day,
        "status": status,
        "payload_json": json.dumps(
            {"notification": receipt, "authorizes_execution": False}
        ),
    }
    db = SimpleNamespace(get_automation_run_sync=lambda _: row)
    assert intraday_delivery(db, day) == expected
    assert intraday_delivery(db, "2026-09-25") == "unverified"
    assert (
        intraday_delivery(SimpleNamespace(get_automation_run_sync=lambda _: None), day)
        == "no_attempt"
    )


def test_unreadable_notification_history_is_not_a_missing_attempt(tmp_path):
    # A readable database without the automation schema cannot prove non-delivery.
    db = AppDatabase(tmp_path / "uninitialized.db")
    assert intraday_delivery(db, "2026-09-24") == "unverified"


def test_second_sample_is_not_counted_when_a_quote_arrives_after_five_minutes():
    early = point(20, 30, "21.90")
    late = point(295, 302, "22.10")
    mark = timing([early, late], seconds=303)
    assert mark["five_minutes"]["price"] == "21.90"
    assert mark["within_samples"] == 1 and mark["samples"] == 2
    result = _ticket_results(
        [
            {
                "direction": "buy",
                "timing": {**mark, "reference_kind": "decision_freeze"},
            },
            {"direction": "buy", "timing": {"status": "incomplete"}},
            {"direction": "sell", "timing": {"status": "pending"}},
        ]
    )
    assert (
        result["buy"]["paired"],
        result["buy"]["five_within"],
        result["buy"]["unavailable"],
    ) == (1, 1, 1)
    assert result["sell"]["pending"] == 1 and result["sell"]["paired"] == 0


@pytest.mark.parametrize(
    "side,net,gross_delta,net_delta",
    [
        ("buy", "394.80", "-290", "-289.80"),
        ("sell", "-405.20", "290", "290.20"),
    ],
)
def test_close_comparison_accounts_for_unfilled_quantity_and_unknown_fees(
    side, net, gross_delta, net_delta
):
    candidate = {
        "direction": side,
        "account_review": {
            "plan": {"limit_price": "22", "quantity": 400, "estimated_fee": "5.20"},
            "actual": {"status": "no_linked_record"},
        },
    }
    outcome = {"limit_close_difference": net, "decision_quote": {"close": "23"}}
    assert "execution_gross_vs_plan" not in price_attribution(candidate, outcome)
    review = candidate["account_review"]
    review["feedback"] = {
        "status": "partial",
        "quantity": 100,
        "average_price": "21.90",
        "total_fee": None,
    }
    comparison = price_attribution(candidate, outcome)
    assert Decimal(comparison["execution_gross_vs_plan"]) == Decimal(gross_delta)
    assert "execution_net_vs_plan" not in comparison
    assert "fill_vs_limit" not in comparison
    review["feedback"]["total_fee"] = "5"
    assert Decimal(
        price_attribution(candidate, outcome)["execution_net_vs_plan"]
    ) == Decimal(net_delta)
    review["feedback"] = {"status": "not_executed"}
    assert Decimal(
        price_attribution(candidate, outcome)["execution_net_vs_plan"]
    ) == -Decimal(net)


def test_sequence_starts_use_consecutive_sessions_and_only_observed_evidence():
    from server.services.decision.recommendation_scorecard import _sequence_review

    def row(session, *, side="buy", execution="no_linked_record", weight=0.25, move=-1):
        return {
            "session": session,
            "decision_date": f"session-{session}",
            "symbol": "600869",
            "kind": "formal_signal",
            "report_authoritative": True,
            "direction": side,
            "execution": execution,
            "target_weight": weight,
            "source_ref": f"ref-{session}",
            "attribution": {},
            "horizons": {
                "T+1": {
                    "status": "observed",
                    "price_move_pct": move,
                    "from_quote_pct": 0.1,
                    "from_decision_close_pct": 1.2,
                    "excess_pct_points": -2,
                    "quote_cost_scenario": {"net_move_pct": -0.1},
                },
                "T+5": {"status": "pending"},
                "T+20": {"status": "unavailable"},
            },
        }

    result = _sequence_review(
        [
            row(0, weight=None),
            row(1, side="sell", weight=0),
            row(2, weight=0.15),
            row(3),
            row(4, execution="filled"),
            row(6, move=1),
            row(7, execution="reported_filled", move=1),
            row(8, move=1),
        ]
    )
    assert [r["sequence"] for r in reversed(result["entries"])] == [
        "first",
        "continuation",
        "reminder",
        "restart",
        "restart",
        "restart",
        "restart",
        "unclassified",
    ]
    assert result["symbols"] == 1 and result["starts"] == 5
    assert result["start_horizons"]["T+1"]["directional_hit_count"] == 2
    assert result["start_horizons"]["T+5"]["pending"] == 5
    assert result["groups"]["reminder"]["horizons"]["T+1"]["observed_count"] == 1
    topics = result["research_topics"]
    assert all(t["horizon"] == "T+1" and t["sample_fingerprint"] for t in topics)
    assert {t["metric"]: (t["adverse"], t["observed"]) for t in topics} == {
        "selection": (4, 4),
        "entry": (1, 4),
        "early_exit": (1, 1),
        "cost": (4, 4),
    }
