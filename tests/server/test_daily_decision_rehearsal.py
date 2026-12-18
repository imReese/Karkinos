"""Closed-session diagnostics never consume the next morning's decision."""

import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from server.db import AppDatabase
from server.services.decision import daily_decision_rehearsal as owner
from server.services.decision.daily_decision_background_schedule import (
    project_daily_candidate_background_schedule,
)
from tests.server.test_post_close_stock_quotes import _install_verified_calendar

FRIDAY = datetime(2026, 5, 29, 16, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
TARGET = "2026-06-01"


@pytest.fixture
def rehearsal(tmp_path, monkeypatch):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    state = SimpleNamespace(db=db, config=SimpleNamespace(), trading_controls=None)
    schedule = project_daily_candidate_background_schedule(db=db, now=FRIDAY)
    assert schedule["next_reviewed_window"]["market_date"] == TARGET
    calls = []
    prepared = {
        "blockers": ["account_truth_not_captured_on_market_date"],
        "preparation_fingerprint": "fixture",
    }
    monkeypatch.setattr(
        owner, "build_daily_candidate_preparation_check", lambda *a, **kw: prepared
    )
    monkeypatch.setattr(
        owner, "verify_daily_candidate_preparation_check", lambda *a, **kw: True
    )
    monkeypatch.setattr(
        owner, "decision_portfolio_context", lambda state: {"quotes": {}}
    )
    monkeypatch.setattr(
        owner,
        "resolve_board_buy_permissions",
        lambda config, day: {"decision_date": day},
    )
    monkeypatch.setattr(
        owner,
        "portfolio_state_summary",
        lambda *a, **kw: {
            "valuation_snapshot_id": "fixture",
            "fact_authority": "persisted_valuation_snapshot",
            "symbols": ["600002", "000001"],
            "instrument_types": {"600002": "stock", "000001": "open_end_fund"},
        },
    )
    scan = {
        "decision_date": TARGET,
        "market_date": "2026-05-29",
        "status": "blocked",
        "blockers": [
            "strategy_scan_not_current_decision_date",
            "strategy_scan_outside_reviewed_decision_window",
        ],
        "raw_signal_count": 3,
        "portfolio_binding": {"valuation_snapshot_id": "fixture"},
        "account_blocked_buys": [{"reason": "board_permission_disabled"}],
        "selected_signals": [
            {"symbol": "600001", "direction": "buy"},
            {"symbol": "600002", "direction": "sell"},
        ],
        "preview_only": True,
        "action_tasks": [],
        "creates_oms_order": False,
        "submits_broker_order": False,
        "mutates_account_ledger": False,
        "changes_capital_authority": False,
        "input_fingerprint": "fixture-in",
        "output_fingerprint": "fixture-out",
    }

    class Scanner:
        def __init__(self, **kwargs):
            pass

        def run_once(self, **args):
            assert args["persist_actions"] is False
            assert (
                args["portfolio_summary"]["board_buy_permissions"]["decision_date"]
                == TARGET
            )
            assert args["decision_date"] == TARGET
            calls.append(args)
            return scan

    monkeypatch.setattr(owner, "PromotedStrategyUniverseScanService", Scanner)
    return SimpleNamespace(
        state=state, schedule=schedule, calls=calls, scan=scan, prepared=prepared
    )


def test_rehearsals_follow_verified_weekend_and_leave_formal_window_free(rehearsal):
    r = rehearsal

    def run(at):
        owner.run_evening_rehearsal(r.state, r.schedule, lambda: at)
        return owner.latest_rehearsal(r.state.db, TARGET)

    assert run(FRIDAY - timedelta(seconds=1)) is None
    close = run(FRIDAY)
    assert close["status"] == "signals"
    assert close["phase"] == "close"
    assert close["buy_count"] == close["sell_count"] == 1
    assert close["required_quote_symbols"] == ["600001", "600002"]
    assert close["pending_fund_nav_count"] == 1
    assert close["excluded_counts"] == {"board_permission_disabled": 1}
    assert (
        close["authorizes_execution"] is close["changes_attempt_eligibility"] is False
    )
    assert run(FRIDAY + timedelta(hours=2)) == close
    evening = run(FRIDAY + timedelta(hours=5))
    assert evening["phase"] == "nav"
    assert run(FRIDAY + timedelta(hours=5, minutes=3)) == evening
    assert len(r.calls) == 2
    run(FRIDAY + timedelta(hours=5, minutes=16))
    assert len(r.calls) == 3
    rows = r.state.db.list_automation_runs_sync(run_date=TARGET)
    assert len(rows) == 3 and all(row["run_type"] == owner.RUN_TYPE for row in rows)
    assert not r.state.db.get_action_tasks_sync()
    monday = FRIDAY.replace(month=6, day=1, hour=9, minute=36)
    schedule = project_daily_candidate_background_schedule(db=r.state.db, now=monday)
    assert schedule["due"] is True
    owner.run_evening_rehearsal(r.state, schedule, lambda: monday)
    assert len(r.calls) == 3


@pytest.mark.parametrize(
    "error",
    [
        "strategy_scan_kill_switch_not_clear",
        "full_market_daily_receipt_replay_failed",
        "valuation_snapshot_not_complete",
    ],
)
def test_genuine_blockers_are_kept_and_retried_without_displaying_trades(
    rehearsal, error
):
    r = rehearsal
    r.scan["blockers"].append(error)
    owner.run_evening_rehearsal(r.state, r.schedule, lambda: FRIDAY)
    result = owner.latest_rehearsal(r.state.db, TARGET)
    assert result["status"] == "blocked" and result["blockers"] == [error]
    assert "buy_count" not in result
    r.scan["blockers"].remove(error)
    owner.run_evening_rehearsal(
        r.state, r.schedule, lambda: FRIDAY + timedelta(minutes=15)
    )
    assert owner.latest_rehearsal(r.state.db, TARGET)["status"] == "signals"


def test_no_signal_account_filter_and_unsafe_scan_are_distinct(rehearsal):
    r = rehearsal

    def evaluate():
        return owner._evaluate(
            r.state,
            decision_date=TARGET,
            market_date="2026-05-29",
            clock=lambda: FRIDAY,
        )

    r.scan["selected_signals"] = []
    assert evaluate()["status"] == "filtered"
    r.scan.update(raw_signal_count=0, account_blocked_buys=[])
    assert evaluate()["status"] == "no_signal"
    r.scan["action_tasks"] = [{"id": 1}]
    assert evaluate()["blockers"] == ["rehearsal_scan_boundary_invalid"]
    r.prepared["blockers"].append("reviewed_fee_schedule_not_active")
    assert evaluate()["blockers"] == ["reviewed_fee_schedule_not_active"]


def test_tampered_summary_and_unverified_dates_never_signal_readiness(rehearsal):
    r = rehearsal
    window = r.schedule["next_reviewed_window"]
    window["official_calendar_verified"] = False
    owner.run_evening_rehearsal(r.state, r.schedule, lambda: FRIDAY)
    assert not r.calls
    window["official_calendar_verified"] = True
    owner.run_evening_rehearsal(r.state, r.schedule, lambda: FRIDAY)
    row = r.state.db.list_automation_runs_sync(run_date=TARGET)[0]
    row["payload"] = json.loads(row.pop("payload_json"))
    row["payload"]["buy_count"] = 999
    r.state.db.upsert_automation_run_sync(row)
    assert owner.latest_rehearsal(r.state.db, TARGET)["status"] == "unavailable"


@pytest.mark.parametrize("signals", [True, False])
def test_real_scan_of_frozen_friday_bars_only_persists_an_evening_summary(
    tmp_path, monkeypatch, signals
):
    from tests.server.test_promoted_strategy_universe_scan import (
        _service,
        _valuation_id,
    )

    db, scanner, _ = _service(tmp_path, produces_signals=signals)
    now = datetime(2026, 8, 21, 16, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    state = SimpleNamespace(db=db, config=scanner._config, trading_controls=None)
    monkeypatch.setattr(scanner, "_clock", lambda: now)
    monkeypatch.setattr(
        owner, "PromotedStrategyUniverseScanService", lambda **_: scanner
    )
    monkeypatch.setattr(
        owner,
        "build_daily_candidate_preparation_check",
        lambda *args, **kwargs: {"blockers": [], "preparation_fingerprint": "fixture"},
    )
    monkeypatch.setattr(
        owner, "verify_daily_candidate_preparation_check", lambda *args, **kwargs: True
    )
    monkeypatch.setattr(owner, "decision_portfolio_context", lambda _: {"quotes": {}})
    valuation = {
        "total_equity": 100000,
        "cash": 100000,
        "symbols": [],
        "instrument_types": {},
        "valuation_snapshot_id": _valuation_id(db),
        "valuation_status": "complete",
        "fact_authority": "persisted_valuation_snapshot",
    }
    monkeypatch.setattr(
        owner, "portfolio_state_summary", lambda *a, **kw: dict(valuation)
    )
    schedule = project_daily_candidate_background_schedule(db=db, now=now)
    owner.run_evening_rehearsal(state, schedule, lambda: now)
    receipt = owner.latest_rehearsal(db, "2026-08-24")
    assert receipt["status"] == ("signals" if signals else "no_signal"), receipt
    assert bool(receipt["required_quote_count"]) is signals
    assert not db.get_action_tasks_sync()
    assert [row["run_type"] for row in db.list_automation_runs_sync()] == [
        owner.RUN_TYPE
    ]
    assert not db.list_quote_fetch_runs(trigger="daily_candidate_signal_quote_freeze")


def test_exit_does_not_hide_pending_buy_coverage_and_rehearsal_rechecks(rehearsal):
    r = rehearsal
    r.scan["full_market_truths"] = [
        {
            "strategy_id": "fixture",
            "status": "blocked",
            "excluded_reason_counts": {"market_date_missing": 2},
            "blockers": ["full_market_evidence_incomplete"],
        }
    ]
    r.scan.update(
        selected_signals=r.scan["selected_signals"][1:],
        account_blocked_buys=[],
        raw_signal_count=1,
    )
    owner.run_evening_rehearsal(r.state, r.schedule, lambda: FRIDAY)
    preview = owner.latest_rehearsal(r.state.db, TARGET)
    assert preview["sell_count"] == 1 and preview["buy_count"] is None
    assert preview["buy_screening"]["status"] == "incomplete"
    r.scan["full_market_truths"] = [{"strategy_id": "fixture", "status": "complete"}]
    owner.run_evening_rehearsal(
        r.state, r.schedule, lambda: FRIDAY + timedelta(minutes=16)
    )
    result = owner.latest_rehearsal(r.state.db, TARGET)
    assert result["buy_count"] == 0 and result["buy_screening"]["status"] == "no_signal"
    assert all(
        row["run_type"] == owner.RUN_TYPE
        for row in r.state.db.list_automation_runs_sync()
    )
