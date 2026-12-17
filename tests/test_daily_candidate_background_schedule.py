from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from server.db import AppDatabase
from server.services.decision import (
    daily_decision_evidence_automation as automation_module,
)
from server.services.decision.daily_decision_evidence_automation import (
    DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
    DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
    DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
    DailyDecisionEvidenceAutomationService,
    project_daily_candidate_background_schedule,
    run_daily_decision_evidence_automation_loop,
)
from server.services.decision.daily_decision_evidence_composition import (
    build_daily_decision_evidence_automation_service,
)
from server.services.decision.daily_decision_evidence_orchestration import (
    DailyCandidateRetryWindowClosed,
    InitialDailyCandidateReadConflict,
    run_claimed_background_attempt,
)

RUN_DATE = "2026-07-01"
DECISION_TIME = datetime(2026, 7, 1, 1, 36, tzinfo=timezone.utc)
PREPARATION_TIME = datetime(2026, 7, 1, 0, 45, tzinfo=timezone.utc)


def _seed_calendar(db: AppDatabase, *, is_trading_day: bool = True) -> None:
    trading_dates = {"2026-07-02"}
    if is_trading_day:
        trading_dates.add(RUN_DATE)
    current = date(2026, 1, 1)
    calendar_days = []
    while current.year == 2026:
        market_date = current.isoformat()
        trading = market_date in trading_dates
        calendar_days.append(
            {
                "date": market_date,
                "is_trading_day": trading,
                "day_type": "trading_day" if trading else "closed",
                "reason_code": "trading_day" if trading else "closed",
            }
        )
        current += timedelta(days=1)
    source_fingerprint = "a" * 64
    db.upsert_market_calendar_snapshot_sync(
        {
            "exchange": "SSE",
            "year": 2026,
            "provider": "fixture",
            "schema_version": "karkinos.market_calendar.v1",
            "status": "available",
            "trading_day_count": len(trading_dates),
            "closed_day_count": len(calendar_days) - len(trading_dates),
            "source_fingerprint": source_fingerprint,
            "days": calendar_days,
        }
    )
    db.update_market_calendar_verification_sync(
        exchange="SSE",
        year=2026,
        source_fingerprint=source_fingerprint,
        verification_status="verified",
        official_source_url="https://example.test/calendar",
        official_source_fingerprint="b" * 64,
        verified_by="fixture",
    )


@pytest.mark.asyncio
async def test_slow_schedule_read_does_not_claim_elapsed_decision_window(
    tmp_path, monkeypatch
):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    clock = [DECISION_TIME]
    reads = []
    original = automation_module.project_daily_candidate_background_schedule

    def delayed_read(*, db, now: datetime):
        result = original(db=db, now=now)
        reads.append(result["status"])
        if result["due"]:
            clock[0] = DECISION_TIME.replace(minute=46)
        return result

    monkeypatch.setattr(
        automation_module, "project_daily_candidate_background_schedule", delayed_read
    )

    async def stop(_seconds):
        raise asyncio.CancelledError

    state = SimpleNamespace(db=db, trading_controls=None, notifier=None)
    with pytest.raises(asyncio.CancelledError):
        await run_daily_decision_evidence_automation_loop(
            state=state, interval_seconds=1, clock=lambda: clock[0], sleep=stop
        )
    assert reads == ["due", "missed_decision_window"]
    assert (
        state.daily_candidate_schedule_state["latest_schedule_status"]
        == "missed_decision_window"
    )
    assert not db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE, run_date=RUN_DATE
    )


def _record_daily_run(db: AppDatabase) -> None:
    db.upsert_automation_run_sync(
        {
            "run_id": "daily-candidate:fixture",
            "run_type": DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
            "run_date": RUN_DATE,
            "status": "no_candidates",
            "execution_mode": "paper_shadow",
            "started_at": DECISION_TIME.isoformat(),
            "finished_at": DECISION_TIME.isoformat(),
            "source_ref": None,
            "payload": {},
        }
    )


def _preparation_result(*, blocked: bool = True) -> dict[str, object]:
    blockers = ["account_truth_not_fresh"] if blocked else []
    gates = [
        {
            "gate": gate,
            "status": ("blocked" if blocked and gate == "account_truth" else "pass"),
            "blockers": blockers if gate == "account_truth" else [],
        }
        for gate in (
            "automation_policy",
            "account_truth",
            "portfolio_valuation",
            "reviewed_fees",
            "strategy",
            "execution_closure",
        )
    ]
    core = {
        "schema_version": "karkinos.daily_candidate_preparation_check.v1",
        "status": "blocked" if blocked else "ready_for_window_time_evidence",
        "run_date": RUN_DATE,
        "gates": gates,
        "blockers": blockers,
        "blocker_count": len(blockers),
        "blockers_truncated": False,
        "first_blocking_gate": "account_truth" if blocked else None,
        "first_safe_action": (
            "complete_current_account_truth_evidence_review"
            if blocked
            else "persist_current_market_quotes_and_build_reviewed_window_plan"
        ),
        "valuation_recovery_incidents": [],
        "deferred_window_time_gates": [
            "market_data",
            "decision_plan",
            "runtime_window",
        ],
        "permits_risk_or_paper_shadow": False,
        "changes_attempt_eligibility": False,
        "permits_retry_or_backfill": False,
        "qualifies_forward_trial": False,
        "provider_contact_performed": False,
        "database_writes_performed": False,
        "manual_confirmation_required": True,
        "does_not_create_oms_order": True,
        "does_not_mutate_production_ledger": True,
        "broker_submission_enabled": False,
        "authorizes_execution": False,
        "changes_capital_authority": False,
        "profitability_claim": "not_established",
    }
    return {
        **core,
        "preparation_fingerprint": automation_module._fingerprint_json(core),
    }


def test_background_schedule_exposes_one_preparation_check_before_window(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)

    early = project_daily_candidate_background_schedule(
        db=db,
        now=datetime(2026, 7, 1, 0, 44, tzinfo=timezone.utc),
    )
    due = project_daily_candidate_background_schedule(db=db, now=PREPARATION_TIME)

    assert early["preparation_check_due"] is False
    assert early["background_writes_enabled"] is False
    assert due["status"] == "waiting_for_decision_window"
    assert due["due"] is False
    assert due["preparation_check_due"] is True
    assert due["preparation_check_writes_enabled"] is True
    assert due["background_attempt_writes_enabled"] is False
    assert due["background_writes_enabled"] is True
    assert due["preparation_check_changes_attempt_eligibility"] is False
    assert due["preparation_check_permits_retry_or_backfill"] is False
    assert due["broker_submission_enabled"] is False
    assert due["authorizes_execution"] is False
    assert due["changes_capital_authority"] is False

    claim = db.claim_automation_run_once_sync(
        run_id=f"automation:daily-candidate-preparation:{RUN_DATE}",
        run_type=DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
        run_date=RUN_DATE,
        claimed_at=PREPARATION_TIME.isoformat(),
        execution_mode="read_only_preparation",
        payload={"status": "claimed"},
    )
    replay = project_daily_candidate_background_schedule(
        db=db,
        now=PREPARATION_TIME,
    )

    assert claim["claimed"] is True
    assert replay["preparation_check_due"] is False
    assert replay["preparation_check_existing_run_id"] == (
        f"automation:daily-candidate-preparation:{RUN_DATE}"
    )
    assert replay["background_writes_enabled"] is False


def test_preparation_projection_is_deterministic_read_only_and_fail_closed(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    result = automation_module.build_daily_candidate_preparation_check(
        SimpleNamespace(db=db, trading_controls=None),
        run_date=RUN_DATE,
    )

    assert automation_module.verify_daily_candidate_preparation_check(
        result,
        run_date=RUN_DATE,
    )
    assert result["status"] == "blocked"
    assert result["permits_risk_or_paper_shadow"] is False
    assert result["provider_contact_performed"] is False
    assert result["database_writes_performed"] is False
    assert result["does_not_create_oms_order"] is True
    assert result["broker_submission_enabled"] is False
    assert result["authorizes_execution"] is False
    assert result["changes_capital_authority"] is False
    assert result["profitability_claim"] == "not_established"
    assert not db.list_automation_runs_sync()
    assert not db.list_automation_alerts_sync()


def test_ready_preparation_uses_run_audit_without_open_alert(tmp_path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    result = automation_module._record_daily_candidate_preparation_alert(
        db=db,
        run_date=RUN_DATE,
        preparation=_preparation_result(blocked=False),
        error_type=None,
    )

    assert result == {
        "status": "not_required",
        "recorded": False,
        "reason": "preparation_gates_ready",
    }
    assert not db.list_automation_alerts_sync()


def test_background_loop_records_one_preparation_reminder_without_attempt(
    tmp_path,
    monkeypatch,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    projection_calls = 0
    notifications: list[tuple[str, str]] = []

    def project_preparation(state, *, run_date):
        nonlocal projection_calls
        assert state.db is db
        assert run_date == RUN_DATE
        projection_calls += 1
        return _preparation_result()

    class Notifier:
        def send(self, *, title, message):
            notifications.append((title, message))
            return "provider_accepted"

    monkeypatch.setattr(
        automation_module,
        "build_daily_candidate_preparation_check",
        project_preparation,
    )
    sleeps = 0

    async def stop_after_second_poll(_: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps >= 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_daily_decision_evidence_automation_loop(
                state=SimpleNamespace(
                    db=db,
                    trading_controls=None,
                    notifier=Notifier(),
                ),
                interval_seconds=1,
                clock=lambda: PREPARATION_TIME,
                sleep=stop_after_second_poll,
            )
        )

    assert projection_calls == 1
    assert len(notifications) == 1
    assert "盘前检查未通过" in notifications[0][0]
    assert "account_truth_not_fresh" not in str(notifications)
    assert not db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
        run_date=RUN_DATE,
    )
    assert not db.list_automation_runs_sync(
        run_type=DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
        run_date=RUN_DATE,
    )
    preparation_runs = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
        run_date=RUN_DATE,
    )
    assert len(preparation_runs) == 1
    assert preparation_runs[0]["status"] == "blocked"
    payload = json.loads(preparation_runs[0]["payload_json"])
    assert payload["preparation"]["first_blocking_gate"] == "account_truth"
    assert payload["preparation"]["changes_attempt_eligibility"] is False
    assert payload["preparation"]["permits_retry_or_backfill"] is False
    assert payload["preparation"]["qualifies_forward_trial"] is False
    assert payload["preparation"]["provider_contact_performed"] is False
    assert payload["preparation"]["broker_submission_enabled"] is False
    assert payload["notification"] == {"status": "provider_accepted", "sent": True}
    alerts = db.list_automation_alerts_sync(status="open")
    assert len(alerts) == 1
    assert alerts[0]["category"] == "daily_candidate_preparation"
    alert_payload = json.loads(alerts[0]["payload_json"])
    assert "account_truth_not_fresh" in alert_payload["blockers"]
    assert alert_payload["changes_attempt_eligibility"] is False
    assert alert_payload["provider_contact_performed"] is False
    assert alert_payload["broker_submission_enabled"] is False


def test_background_loop_waits_for_collector_after_daily_snapshot_roll_forward(
    tmp_path,
    monkeypatch,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    roll_forward_calls = 0
    preparation_calls = 0

    def roll_forward(*, state, run_date):
        del state
        nonlocal roll_forward_calls
        assert run_date == RUN_DATE
        roll_forward_calls += 1
        return SimpleNamespace(
            status="rolled_forward" if roll_forward_calls == 1 else "unchanged"
        )

    def project_preparation(state, *, run_date):
        del state
        nonlocal preparation_calls
        assert run_date == RUN_DATE
        preparation_calls += 1
        return _preparation_result()

    monkeypatch.setattr(
        automation_module,
        "roll_forward_daily_broker_statement_for_state",
        roll_forward,
    )
    monkeypatch.setattr(
        automation_module,
        "build_daily_candidate_preparation_check",
        project_preparation,
    )
    sleeps = 0

    async def stop_after_second_poll(_: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps >= 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_daily_decision_evidence_automation_loop(
                state=SimpleNamespace(
                    db=db,
                    notifier=None,
                    trading_controls=None,
                ),
                interval_seconds=1,
                clock=lambda: PREPARATION_TIME,
                sleep=stop_after_second_poll,
            )
        )

    assert roll_forward_calls == 2
    assert preparation_calls == 1
    preparation_runs = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
        run_date=RUN_DATE,
    )
    assert len(preparation_runs) == 1


def test_background_loop_bounds_polling_and_observes_runtime_interval_changes(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    config = SimpleNamespace(live_poll_interval=3600)
    observed_intervals: list[float] = []

    async def update_interval_then_stop(interval: float) -> None:
        observed_intervals.append(interval)
        if len(observed_intervals) == 1:
            config.live_poll_interval = 7
            return
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_daily_decision_evidence_automation_loop(
                state=SimpleNamespace(db=db, config=config),
                interval_seconds=3600,
                clock=lambda: datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc),
                sleep=update_interval_then_stop,
            )
        )

    assert observed_intervals == [60.0, 7.0]


def test_oversized_poll_interval_cannot_skip_the_decision_window(
    tmp_path,
    monkeypatch,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    db.upsert_automation_run_sync(
        {
            "run_id": "daily-candidate-preparation:fixture",
            "run_type": DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
            "run_date": RUN_DATE,
            "status": "ready_for_window_time_evidence",
            "execution_mode": "provider_free_preparation_only",
            "started_at": PREPARATION_TIME.isoformat(),
            "finished_at": PREPARATION_TIME.isoformat(),
            "source_ref": None,
            "payload": {},
        }
    )
    run_calls = 0

    class FakeService:
        async def run_once(self, *, expected_plan_date):
            nonlocal run_calls
            run_calls += 1
            assert expected_plan_date == RUN_DATE
            return {
                "run_id": "daily-candidate:bounded-poll",
                "plan_date": RUN_DATE,
                "status": "no_candidates",
                "decision_outcome": "no_action",
                "input_fingerprint": "a" * 64,
                "no_action_reasons": ["no_strategy_candidate"],
                "manual_ticket_candidate_count": 0,
            }

        async def _send_no_action_notification(self, *, result):
            assert result["decision_outcome"] == "no_action"
            return {"status": "not_configured", "sent": False}

    monkeypatch.setattr(
        automation_module,
        "build_daily_decision_evidence_automation_service",
        lambda state: FakeService(),
    )
    current_time = {"value": datetime(2026, 7, 1, 1, 34, 59, tzinfo=timezone.utc)}
    observed_intervals: list[float] = []

    async def advance_once_then_stop(interval: float) -> None:
        observed_intervals.append(interval)
        if len(observed_intervals) == 1:
            current_time["value"] += timedelta(seconds=interval)
            return
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_daily_decision_evidence_automation_loop(
                state=SimpleNamespace(
                    db=db,
                    config=SimpleNamespace(live_poll_interval=3600),
                ),
                interval_seconds=3600,
                clock=lambda: current_time["value"],
                sleep=advance_once_then_stop,
            )
        )

    assert observed_intervals == [60.0, 60.0]
    assert current_time["value"] == datetime(2026, 7, 1, 1, 35, 59, tzinfo=timezone.utc)
    assert run_calls == 1
    attempts = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
        run_date=RUN_DATE,
    )
    assert len(attempts) == 1


def test_background_preparation_contract_drift_fails_closed_without_retry(
    tmp_path,
    monkeypatch,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    projection_calls = 0
    notifications = 0

    def invalid_projection(state, *, run_date):
        nonlocal projection_calls
        assert state.db is db
        assert run_date == RUN_DATE
        projection_calls += 1
        result = _preparation_result(blocked=False)
        result["authorizes_execution"] = True
        return result

    class Notifier:
        def send(self, *, title, message):
            del title, message
            nonlocal notifications
            notifications += 1

    monkeypatch.setattr(
        automation_module,
        "build_daily_candidate_preparation_check",
        invalid_projection,
    )
    sleeps = 0

    async def stop_after_second_poll(_: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps >= 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_daily_decision_evidence_automation_loop(
                state=SimpleNamespace(
                    db=db,
                    trading_controls=None,
                    notifier=Notifier(),
                ),
                interval_seconds=1,
                clock=lambda: PREPARATION_TIME,
                sleep=stop_after_second_poll,
            )
        )

    assert projection_calls == 1
    assert notifications == 0
    run = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
        run_date=RUN_DATE,
    )[0]
    assert run["status"] == "failed_closed"
    payload = json.loads(run["payload_json"])
    assert payload["preparation"] is None
    assert payload["notification"] is None
    assert payload["error_type"] == "ValueError"
    assert payload["operator_alert"]["severity"] == "critical"
    alert = db.list_automation_alerts_sync(status="open")[0]
    assert alert["category"] == "daily_candidate_preparation"
    alert_payload = json.loads(alert["payload_json"])
    assert alert_payload["preparation_status"] == "failed_closed"
    assert alert_payload["error_type"] == "ValueError"
    assert alert_payload["permits_retry_or_backfill"] is False
    assert alert_payload["broker_submission_enabled"] is False
    assert alert_payload["authorizes_execution"] is False


def test_background_schedule_is_due_only_inside_verified_trading_window(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)

    before = project_daily_candidate_background_schedule(
        db=db,
        now=datetime(2026, 7, 1, 1, 34, tzinfo=timezone.utc),
    )
    due = project_daily_candidate_background_schedule(db=db, now=DECISION_TIME)
    missed = project_daily_candidate_background_schedule(
        db=db,
        now=datetime(2026, 7, 1, 1, 45, tzinfo=timezone.utc),
    )

    assert before["status"] == "waiting_for_decision_window"
    assert before["due"] is False
    assert before["next_reviewed_window"]["market_date"] == RUN_DATE
    assert before["next_reviewed_window"]["window_start"] == (
        "2026-07-01T09:35:00+08:00"
    )
    assert before["next_reviewed_window"]["is_current_market_date"] is True
    assert due["status"] == "due"
    assert due["due"] is True
    assert due["background_writes_enabled"] is True
    assert due["broker_submission_enabled"] is False
    assert missed["status"] == "missed_decision_window"
    assert missed["blockers"] == ["daily_candidate_background_window_missed"]
    assert missed["next_reviewed_window"]["market_date"] == "2026-07-02"
    assert missed["next_reviewed_window"]["is_current_market_date"] is False
    assert missed["next_reviewed_window"]["provider_contact_performed"] is False
    assert missed["next_reviewed_window"]["database_writes_performed"] is False
    assert missed["next_reviewed_window"]["authorizes_execution"] is False


def test_background_schedule_exposes_unresolved_claim_after_window(tmp_path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    db.claim_daily_candidate_background_attempt_sync(
        run_date=RUN_DATE,
        claimed_at=DECISION_TIME.isoformat(),
        payload={"schema_version": "karkinos.daily_candidate_background_attempt.v1"},
    )

    in_window = project_daily_candidate_background_schedule(db=db, now=DECISION_TIME)
    after_window = project_daily_candidate_background_schedule(
        db=db,
        now=datetime(2026, 7, 1, 1, 45, tzinfo=timezone.utc),
    )

    assert in_window["status"] == "claim_in_progress"
    assert in_window["due"] is False
    assert after_window["status"] == "claim_unresolved_after_window"
    assert after_window["due"] is False
    assert after_window["blockers"] == ["daily_candidate_claim_unresolved"]


def test_background_schedule_skips_non_trading_and_already_recorded_days(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db, is_trading_day=False)

    closed = project_daily_candidate_background_schedule(db=db, now=DECISION_TIME)

    assert closed["status"] == "not_trading_day"
    assert closed["due"] is False
    assert closed["next_reviewed_window"]["market_date"] == "2026-07-02"

    _seed_calendar(db, is_trading_day=True)
    _record_daily_run(db)
    recorded = project_daily_candidate_background_schedule(db=db, now=DECISION_TIME)

    assert recorded["status"] == "already_recorded"
    assert recorded["existing_run_id"] == "daily-candidate:fixture"
    assert recorded["due"] is False
    assert recorded["next_reviewed_window"]["market_date"] == "2026-07-02"


def test_background_schedule_resolves_next_year_only_from_verified_calendar(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    source_fingerprints: dict[int, str] = {}
    for year, open_dates in (
        (
            2026,
            {"2026-12-31"},
        ),
        (
            2027,
            {"2027-01-04"},
        ),
    ):
        current = date(year, 1, 1)
        days = []
        while current.year == year:
            market_date = current.isoformat()
            is_trading_day = market_date in open_dates
            days.append(
                {
                    "date": market_date,
                    "is_trading_day": is_trading_day,
                    "day_type": "trading_day" if is_trading_day else "closed",
                    "reason_code": "trading_day" if is_trading_day else "closed",
                }
            )
            current += timedelta(days=1)
        source_fingerprint = ("a" if year == 2026 else "c") * 64
        source_fingerprints[year] = source_fingerprint
        db.upsert_market_calendar_snapshot_sync(
            {
                "exchange": "SSE",
                "year": year,
                "provider": "fixture",
                "schema_version": "karkinos.market_calendar.v1",
                "status": "available",
                "trading_day_count": len(open_dates),
                "closed_day_count": len(days) - len(open_dates),
                "source_fingerprint": source_fingerprint,
                "days": days,
            }
        )
        db.update_market_calendar_verification_sync(
            exchange="SSE",
            year=year,
            source_fingerprint=source_fingerprint,
            verification_status="verified",
            official_source_url="https://example.test/calendar",
            official_source_fingerprint="b" * 64,
            verified_by="fixture",
        )

    result = project_daily_candidate_background_schedule(
        db=db,
        now=datetime(2026, 12, 31, 1, 46, tzinfo=timezone.utc),
    )

    assert result["status"] == "missed_decision_window"
    assert result["next_reviewed_window"] == {
        "schema_version": "karkinos.daily_candidate_next_reviewed_window.v1",
        "status": "available",
        "market_date": "2027-01-04",
        "window_start": "2027-01-04T09:35:00+08:00",
        "window_end": "2027-01-04T09:45:00+08:00",
        "is_current_market_date": False,
        "official_calendar_verified": True,
        "blockers": [],
        "provider_contact_performed": False,
        "database_writes_performed": False,
        "permits_retry_or_backfill": False,
        "changes_attempt_eligibility": False,
        "broker_submission_enabled": False,
        "authorizes_execution": False,
        "changes_capital_authority": False,
    }

    db.update_market_calendar_verification_sync(
        exchange="SSE",
        year=2027,
        source_fingerprint=source_fingerprints[2027],
        verification_status="needs_review",
        official_source_url="https://example.invalid",
        verified_by="fixture",
        day_labels={},
    )
    blocked = project_daily_candidate_background_schedule(
        db=db,
        now=datetime(2026, 12, 31, 1, 46, tzinfo=timezone.utc),
    )

    assert blocked["next_reviewed_window"]["status"] == "unavailable"
    assert blocked["next_reviewed_window"]["blockers"] == [
        "next_verified_trading_day_not_available"
    ]
    assert blocked["due"] is False


def test_background_loop_fails_closed_when_result_plan_date_is_stale(
    tmp_path,
    monkeypatch,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    calls = 0
    notifications = 0

    class FakeService:
        async def run_once(self, *, expected_plan_date):
            nonlocal calls
            calls += 1
            assert expected_plan_date == RUN_DATE
            return {
                "run_id": "daily-candidate:stale-plan",
                "plan_date": "2026-06-30",
                "status": "no_candidates",
                "decision_outcome": "no_action",
                "input_fingerprint": "a" * 64,
                "no_action_reasons": ["decision_plan_date_mismatch"],
                "manual_ticket_candidate_count": 0,
            }

        async def _send_no_action_notification(self, *, result):
            nonlocal notifications
            notifications += 1
            assert result["decision_outcome"] == "no_action"
            return {"status": "sent", "sent": True}

    monkeypatch.setattr(
        automation_module,
        "build_daily_decision_evidence_automation_service",
        lambda state: FakeService(),
    )
    sleeps = 0

    async def stop_after_second_poll(_: float) -> None:
        nonlocal sleeps
        sleeps += 1
        if sleeps >= 2:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_daily_decision_evidence_automation_loop(
                state=SimpleNamespace(db=db),
                interval_seconds=1,
                clock=lambda: DECISION_TIME,
                sleep=stop_after_second_poll,
            )
        )

    assert calls == 1
    assert notifications == 0
    assert not db.list_automation_runs_sync(
        run_type=DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
        run_date=RUN_DATE,
    )
    attempts = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
        run_date=RUN_DATE,
    )
    assert len(attempts) == 1
    assert attempts[0]["status"] == "failed_closed"
    assert attempts[0]["source_ref"] is None
    attempt_payload = json.loads(attempts[0]["payload_json"])
    assert attempt_payload["decision_outcome"] is None
    assert attempt_payload["input_fingerprint"] is None
    assert attempt_payload["notification"] is None
    assert attempt_payload["result_plan_date"] == "2026-06-30"
    assert attempt_payload["error_type"] == "ResultPlanDateMismatch"
    assert attempt_payload["operator_alert"]["status"] == "recorded"
    alerts = db.list_automation_alerts_sync(status="open")
    assert len(alerts) == 1
    assert alerts[0]["alert_key"] == (
        f"daily_candidate_background:{RUN_DATE}:failed_closed"
    )
    assert alerts[0]["category"] == "daily_candidate_background"
    alert_payload = json.loads(alerts[0]["payload_json"])
    assert alert_payload["outcome"] == "failed_closed"
    assert alert_payload["error_type"] == "ResultPlanDateMismatch"
    assert alert_payload["broker_submission_enabled"] is False
    assert alert_payload["authorizes_execution"] is False
    assert alert_payload["changes_capital_authority"] is False


def test_background_alert_for_manual_ticket_is_read_only_and_non_authorizing(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    evidence = automation_module._record_daily_candidate_background_alert(
        db=db,
        run_date=RUN_DATE,
        outcome="manual_order_ticket_candidate",
        result={
            "run_id": "daily-candidate:ticket",
            "input_fingerprint": "b" * 64,
            "manual_ticket_candidate_count": 2,
            "no_action_reasons": [],
        },
        error_type=None,
    )

    assert evidence["status"] == "recorded"
    alert = db.list_automation_alerts_sync(status="open")[0]
    assert alert["severity"] == "warning"
    assert alert["title"] == "Daily candidate tickets require human review"
    payload = json.loads(alert["payload_json"])
    assert payload["manual_ticket_candidate_count"] == 2
    assert payload["suggested_action"] == ("review_read_only_daily_candidate_tickets")
    assert payload["does_not_create_oms_order"] is True
    assert payload["does_not_mutate_production_ledger"] is True


def test_background_alert_failure_does_not_raise_or_expose_error_detail() -> None:
    class BrokenAlertStore:
        def upsert_automation_alert_sync(self, **kwargs):
            del kwargs
            raise RuntimeError("private backend detail")

    evidence = automation_module._record_daily_candidate_background_alert(
        db=BrokenAlertStore(),
        run_date=RUN_DATE,
        outcome="no_action",
        result={"no_action_reasons": ["account_truth_not_fresh"]},
        error_type=None,
    )

    assert evidence == {
        "status": "alert_store_failed",
        "recorded": False,
        "error_type": "RuntimeError",
    }
    assert "private" not in str(evidence)


def test_background_attempt_claim_is_atomic_and_fail_closed(tmp_path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    payload = {
        "schema_version": "karkinos.daily_candidate_background_attempt.v1",
        "broker_submission_enabled": False,
    }

    first = db.claim_daily_candidate_background_attempt_sync(
        run_date=RUN_DATE,
        claimed_at=DECISION_TIME.isoformat(),
        payload=payload,
    )
    replay = db.claim_daily_candidate_background_attempt_sync(
        run_date=RUN_DATE,
        claimed_at=DECISION_TIME.isoformat(),
        payload=payload,
    )

    assert first["claimed"] is True
    assert replay["claimed"] is False
    assert first["run"]["run_id"] == replay["run"]["run_id"]
    assert (
        len(
            db.list_automation_runs_sync(
                run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
                run_date=RUN_DATE,
            )
        )
        == 1
    )


def test_initial_read_conflict_retries_within_one_claim(tmp_path, monkeypatch) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    monkeypatch.setattr(
        "server.services.decision.daily_decision_evidence_orchestration."
        "_INITIAL_READ_RETRY_DELAY_SECONDS",
        0,
    )

    class Service:
        calls = 0

        async def run_once(self, *, expected_plan_date):
            assert expected_plan_date == RUN_DATE
            self.calls += 1
            if self.calls == 1:
                raise InitialDailyCandidateReadConflict() from RuntimeError(
                    "persisted market facts changed while building the read snapshot"
                )
            return {
                "run_id": "daily-candidate:after-read-retry",
                "plan_date": RUN_DATE,
                "status": "no_candidates",
                "decision_outcome": "no_action",
            }

    service = Service()
    schedule = project_daily_candidate_background_schedule(db=db, now=DECISION_TIME)
    asyncio.run(
        run_claimed_background_attempt(
            db=db,
            service=service,
            schedule=schedule,
            clock=lambda: DECISION_TIME,
        )
    )

    assert service.calls == 2
    runs = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
        run_date=RUN_DATE,
    )
    assert len(runs) == 1
    assert runs[0]["status"] == "completed"
    payload = json.loads(runs[0]["payload_json"])
    assert payload["attempt_count"] == 2
    assert len(payload["retry_events"]) == 1
    assert payload["retry_events"][0]["failure_code"] == (
        "market_revision_changed_during_initial_read"
    )


def test_exhausted_initial_read_conflict_preserves_original_error_type(
    tmp_path, monkeypatch
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    monkeypatch.setattr(
        "server.services.decision.daily_decision_evidence_orchestration."
        "_INITIAL_READ_RETRY_DELAY_SECONDS",
        0,
    )

    class Service:
        calls = 0

        async def run_once(self, *, expected_plan_date):
            assert expected_plan_date == RUN_DATE
            self.calls += 1
            raise InitialDailyCandidateReadConflict() from HTTPException(
                status_code=503,
                detail=(
                    "persisted market facts changed while building the read snapshot"
                ),
            )

    service = Service()
    schedule = project_daily_candidate_background_schedule(db=db, now=DECISION_TIME)
    with pytest.raises(InitialDailyCandidateReadConflict):
        asyncio.run(
            run_claimed_background_attempt(
                db=db,
                service=service,
                schedule=schedule,
                clock=lambda: DECISION_TIME,
            )
        )
    assert service.calls == 2
    run = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
        run_date=RUN_DATE,
    )[0]
    payload = json.loads(run["payload_json"])
    assert run["status"] == "failed_closed"
    assert payload["attempt_count"] == 2
    assert len(payload["retry_events"]) == 2
    assert payload["failure_stage"] == "initial_plan_read"
    assert payload["error_type"] == "HTTPException"


def test_only_first_raw_plan_read_marks_market_revision_conflict(tmp_path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    state = SimpleNamespace(db=db, config=None, trading_controls=None, notifier=None)
    calls = 0

    async def read_plan(_state):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"decision_date": RUN_DATE}, {"plan_date": "2026-06-30"}
        raise HTTPException(
            status_code=503,
            detail="persisted market facts changed while building the read snapshot",
        )

    service = build_daily_decision_evidence_automation_service(
        state,
        plan_reader=read_plan,
        risk_runner=lambda _: None,
        quote_refresher=lambda *_args, **_kwargs: None,
        service_type=lambda **kwargs: SimpleNamespace(reader=kwargs["plan_reader"]),
    )
    assert asyncio.run(service.reader()) == (
        {"decision_date": RUN_DATE},
        {"plan_date": "2026-06-30"},
    )
    with pytest.raises(HTTPException):
        asyncio.run(service.reader())


def test_first_raw_plan_read_tags_only_exact_market_revision_conflict(tmp_path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    state = SimpleNamespace(db=db, config=None, trading_controls=None, notifier=None)

    async def read_plan(_state):
        raise HTTPException(
            status_code=503,
            detail="persisted market facts changed while building the read snapshot",
        )

    service = build_daily_decision_evidence_automation_service(
        state,
        plan_reader=read_plan,
        risk_runner=lambda _: None,
        quote_refresher=lambda *_args, **_kwargs: None,
        service_type=lambda **kwargs: SimpleNamespace(reader=kwargs["plan_reader"]),
    )
    with pytest.raises(InitialDailyCandidateReadConflict) as tagged:
        asyncio.run(service.reader())
    assert isinstance(tagged.value.__cause__, HTTPException)


def test_manual_daily_candidate_keeps_original_snapshot_http_503(tmp_path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    original = HTTPException(
        status_code=503,
        detail="persisted market facts changed while building the read snapshot",
    )

    async def read_plan():
        raise InitialDailyCandidateReadConflict() from original

    async def run_risk():
        raise AssertionError("risk should remain closed")

    service = DailyDecisionEvidenceAutomationService(
        db=db,
        trading_controls=None,
        notifier=None,
        plan_reader=read_plan,
        risk_runner=run_risk,
    )
    with pytest.raises(HTTPException) as raised:
        asyncio.run(service.run_once())
    assert raised.value is original


def test_initial_read_conflict_stops_at_window_cutoff(tmp_path, monkeypatch) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)
    monkeypatch.setattr(
        "server.services.decision.daily_decision_evidence_orchestration."
        "_INITIAL_READ_RETRY_DELAY_SECONDS",
        0,
    )

    class Service:
        calls = 0

        async def run_once(self, *, expected_plan_date):
            assert expected_plan_date == RUN_DATE
            self.calls += 1
            raise InitialDailyCandidateReadConflict()

    service = Service()
    times = iter(
        [
            DECISION_TIME,
            DECISION_TIME,
            datetime(2026, 7, 1, 1, 45, tzinfo=timezone.utc),
        ]
    )
    schedule = project_daily_candidate_background_schedule(db=db, now=DECISION_TIME)
    with pytest.raises(DailyCandidateRetryWindowClosed):
        asyncio.run(
            run_claimed_background_attempt(
                db=db,
                service=service,
                schedule=schedule,
                clock=lambda: next(times),
            )
        )

    assert service.calls == 1
    run = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
        run_date=RUN_DATE,
    )[0]
    payload = json.loads(run["payload_json"])
    assert run["status"] == "failed_closed"
    assert payload["failure_stage"] == "initial_plan_read"
    assert payload["failure_code"] == "reviewed_window_closed_before_retry"
    assert payload["attempt_count"] == 1


def test_delayed_first_background_read_fails_at_window_cutoff(tmp_path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)

    class Service:
        async def run_once(self, *, expected_plan_date):
            raise AssertionError(
                f"late generation must not start: {expected_plan_date}"
            )

    schedule = project_daily_candidate_background_schedule(db=db, now=DECISION_TIME)
    cutoff = datetime(2026, 7, 1, 1, 45, tzinfo=timezone.utc)
    with pytest.raises(DailyCandidateRetryWindowClosed):
        asyncio.run(
            run_claimed_background_attempt(
                db=db,
                service=Service(),
                schedule=schedule,
                clock=lambda: cutoff,
            )
        )
    run = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
        run_date=RUN_DATE,
    )[0]
    payload = json.loads(run["payload_json"])
    assert run["status"] == "failed_closed"
    assert payload["attempt_count"] == 0
    assert payload["failure_stage"] == "scheduling"
    assert payload["failure_code"] == "reviewed_window_closed_before_initial_read"


def test_background_unhandled_failure_finishes_attempt_and_opens_alert(
    tmp_path,
    monkeypatch,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _seed_calendar(db)

    class FailingService:
        async def run_once(self, *, expected_plan_date):
            assert expected_plan_date == RUN_DATE
            raise RuntimeError("private runtime detail")

    monkeypatch.setattr(
        automation_module,
        "build_daily_decision_evidence_automation_service",
        lambda state: FailingService(),
    )

    async def stop_after_failure(_: float) -> None:
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(
            run_daily_decision_evidence_automation_loop(
                state=SimpleNamespace(db=db),
                interval_seconds=1,
                clock=lambda: DECISION_TIME,
                sleep=stop_after_failure,
            )
        )

    attempt = db.list_automation_runs_sync(
        run_type=DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
        run_date=RUN_DATE,
    )[0]
    assert attempt["status"] == "failed_closed"
    attempt_payload = json.loads(attempt["payload_json"])
    assert attempt_payload["error_type"] == "RuntimeError"
    assert "private" not in json.dumps(attempt_payload)
    assert attempt_payload["operator_alert"]["status"] == "recorded"
    alert = db.list_automation_alerts_sync(status="open")[0]
    assert alert["severity"] == "critical"
    payload = json.loads(alert["payload_json"])
    assert payload["outcome"] == "failed_closed"
    assert payload["error_type"] == "RuntimeError"
    assert payload["broker_submission_enabled"] is False
    assert payload["authorizes_execution"] is False


def test_preparation_blocks_relevant_valuation_incident_passes_after_recovery_and_ignores_unrelated(
    tmp_path, monkeypatch
) -> None:
    import sqlite3

    from server.contracts.quote_ingestion import QuoteIngestionCommand
    from server.persistence.valuation_publication_recovery import (
        UNPUBLISHED_RECOVERY_CONFIRMATION,
        discard_proven_unpublished_quote_refreshes,
        unresolved_publications,
    )
    from server.persistence.valuation_recovery_preview import (
        preview_unpublished_quote_recovery,
    )
    from server.services.decision.daily_decision_evidence_orchestration import (
        record_daily_candidate_preparation_alert,
        send_daily_candidate_preparation_notification,
    )

    db = AppDatabase(tmp_path / "prep_recovery.db")
    db.init_sync()
    _seed_calendar(db)
    clock = [datetime(2026, 6, 30, 7, 0, 5, tzinfo=timezone.utc)]
    db._financial_facts._now = lambda tz=None: clock[0]
    monkeypatch.setattr(
        "server.persistence.event_log.datetime",
        SimpleNamespace(now=lambda *_args, **_kwargs: clock[0]),
    )
    db.save_portfolio_snapshot_sync(
        cash=10000.0,
        total_equity=15000.0,
        positions_json=json.dumps([]),
        allocation_json=json.dumps({}),
    )
    db.insert_ledger_entry_sync(
        entry_type="cash_deposit",
        timestamp="2026-06-30T09:00:00+08:00",
        amount=10000.0,
        created_at="2026-06-30T09:00:01+08:00",
    )
    db.insert_ledger_entry_sync(
        entry_type="trade_buy",
        symbol="018125",
        direction="buy",
        quantity=1000.0,
        price=1.80,
        amount=1800.0,
        gross_amount=1800.0,
        net_cash_impact=-1800.0,
        asset_class="open_end_fund",
        timestamp="2026-06-30T10:00:00+08:00",
        created_at="2026-06-30T10:00:01+08:00",
    )
    db.create_quote_fetch_run(
        run_id="seed-nav-018125",
        started_at="2026-06-30T15:00:00+08:00",
        trigger="fund_nav_sync",
        provider="akshare",
        asset_type="open_end_fund",
        symbol_count=1,
        status="running",
        metadata={
            "requested_symbols": ["018125"],
            "instrument_types": ["open_end_fund"],
        },
    )
    db.persist_quote_ingestion_sync(
        QuoteIngestionCommand(
            symbol="018125",
            asset_type="open_end_fund",
            price=1.8028,
            volume=0.0,
            quote_timestamp="2026-06-30T15:00:00+08:00",
            captured_at="2026-06-30T15:00:05+08:00",
            quote_source="eastmoney_fund_page",
            provider_name="akshare",
            quote_status="confirmed",
            nav_date="2026-06-30",
            fetch_run_id="seed-nav-018125",
        )
    )
    db.finish_quote_fetch_run(
        run_id="seed-nav-018125",
        finished_at="2026-06-30T15:00:06+08:00",
        status="success",
        success_count=1,
        failure_count=0,
        metadata={
            "requested_symbols": ["018125"],
            "instrument_types": ["open_end_fund"],
        },
    )

    fee_fp = "b" * 64
    source_fp = "c" * 64
    monkeypatch.setattr(
        "server.account_truth_gate.build_latest_account_truth_promotion_evidence",
        lambda _state: {
            "schema_version": "karkinos.account_truth.promotion_evidence.v1",
            "status": "clear",
            "gate_status": "pass",
            "data_freshness_status": "fresh",
            "reconciliation_status": "pass",
            "captured_at": "2026-07-01T08:30:00+08:00",
            "source_fingerprint": source_fp,
            "does_not_mutate_production_ledger": True,
            "does_not_issue_execution_authority": True,
            "broker_submission_enabled": False,
        },
    )
    monkeypatch.setattr(
        "server.services.account.reviewed_fee_schedule.build_reviewed_fee_schedule_review_status",
        lambda *_args, **_kwargs: {
            "status": "active",
            "persisted_facts_only": True,
            "provider_contacted": False,
            "database_writes_performed": False,
            "authorizes_execution": False,
            "changes_capital_authority": False,
            "review": {"review_fingerprint": fee_fp},
            "blockers": [],
        },
    )
    db.upsert_strategy_promotion_state_sync(
        strategy_id="dual_ma",
        stage="paper_shadow",
        gate_status="paper_shadow_enabled",
        live_like_enabled=False,
        missing_requirements=[],
        backtest_result_id=1,
        payload={},
    )
    monkeypatch.setattr(
        "server.services.research.strategy_promotion_pipeline.resolve_strategy_order_generation_gate",
        lambda _db, strategy_id, as_of_date=None: (
            {
                "status": "pass",
                "blockers": [],
                "persisted_facts_only": True,
                "provider_contact_performed": False,
                "does_not_create_order": True,
                "does_not_authorize_execution": True,
                "does_not_change_capital_authority": True,
                "broker_submission_enabled": False,
            },
            [],
        ),
    )

    state = SimpleNamespace(db=db, config=SimpleNamespace(watchlist=[]))

    # Create a real unpublished estimate incident affecting held fund 018125.
    db.create_quote_fetch_run(
        run_id="relevant-incident-018125",
        started_at="2026-07-01T08:30:00+08:00",
        trigger="fund_nav_sync",
        provider="akshare",
        asset_type="open_end_fund",
        symbol_count=1,
        status="running",
        metadata={
            "requested_symbols": ["018125"],
            "instrument_types": ["open_end_fund"],
        },
    )
    db.persist_quote_ingestion_sync(
        QuoteIngestionCommand(
            symbol="018125",
            asset_type="open_end_fund",
            price=1.8123,
            volume=0.0,
            quote_timestamp="2026-06-30T15:00:00+08:00",
            captured_at="2026-07-01T08:30:01+08:00",
            quote_source="sina_fund_estimate",
            provider_name="sina",
            nav_date="2026-06-30",
            fetch_run_id="relevant-incident-018125",
        )
    )
    failed = db.finish_quote_fetch_run(
        run_id="relevant-incident-018125",
        finished_at="2026-07-01T08:30:02+08:00",
        status="success",
        success_count=1,
        failure_count=0,
        metadata={
            "requested_symbols": ["018125"],
            "instrument_types": ["open_end_fund"],
        },
    )
    assert failed is not None and failed["status"] == "failed"
    with sqlite3.connect(db.path) as conn:
        incident_ref = unresolved_publications(conn)[0]["incident_ref"]

    # 1. Relevant unresolved incident blocks 08:46 preparation with incident_ref.
    blocked_prep = automation_module.build_daily_candidate_preparation_check(
        state, run_date=RUN_DATE
    )
    assert automation_module.verify_daily_candidate_preparation_check(
        blocked_prep, run_date=RUN_DATE
    )
    assert blocked_prep["status"] == "blocked"
    assert blocked_prep["first_blocking_gate"] == "portfolio_valuation"
    assert (
        blocked_prep["first_safe_action"]
        == "restore_complete_portfolio_valuation_snapshot"
    )
    assert blocked_prep["blockers"] == ["valuation_publication_recovery_required"]
    assert (
        blocked_prep["valuation_recovery_incidents"][0]["incident_ref"] == incident_ref
    )
    assert blocked_prep["deferred_window_time_gates"] == [
        "market_data",
        "decision_plan",
        "runtime_window",
    ]
    sent_messages: list[tuple[str, str]] = []
    notifier = SimpleNamespace(
        send=lambda *, title, message: sent_messages.append((title, message))
    )
    asyncio.run(
        send_daily_candidate_preparation_notification(
            notifier=notifier,
            preparation=blocked_prep,
            timeout_seconds=5,
        )
    )
    assert len(sent_messages) == 1 and "盘前检查未通过" in sent_messages[0][0]
    assert "本机" in sent_messages[0][1]
    assert incident_ref not in str(sent_messages)
    record_daily_candidate_preparation_alert(
        db=db, run_date=RUN_DATE, preparation=blocked_prep, error_type=None
    )
    alert_payload = json.loads(
        db.list_automation_alerts_sync(status="open")[0]["payload_json"]
    )
    assert (
        alert_payload["valuation_recovery_incidents"][0]["incident_ref"] == incident_ref
    )

    # 2. Recovering the relevant incident clears preparation while retaining window-time gates.
    preview = preview_unpublished_quote_recovery(db.path, incident_refs=[incident_ref])
    assert preview["status"] == "ready"
    discard_proven_unpublished_quote_refreshes(
        db.path,
        incident_refs=[incident_ref],
        expected_proof_fingerprint=str(preview["proof_fingerprint"]),
        actor="operator:prep_test",
        confirmation=UNPUBLISHED_RECOVERY_CONFIRMATION,
        now=datetime(2026, 7, 1, 0, 35, tzinfo=timezone.utc),
    )
    cleared_prep = automation_module.build_daily_candidate_preparation_check(
        state, run_date=RUN_DATE
    )
    assert automation_module.verify_daily_candidate_preparation_check(
        cleared_prep, run_date=RUN_DATE
    )
    assert cleared_prep["status"] == "ready_for_window_time_evidence"
    assert cleared_prep["blockers"] == []
    assert cleared_prep["valuation_recovery_incidents"] == []
    assert cleared_prep["deferred_window_time_gates"] == [
        "market_data",
        "decision_plan",
        "runtime_window",
    ]

    # 3. Unrelated symbol incident (600999 not in portfolio/watchlist/actions) follows formal risk scoping.
    db.create_quote_fetch_run(
        run_id="unrelated-incident-600999",
        started_at="2026-07-01T08:40:00+08:00",
        trigger="manual",
        provider="tencent",
        asset_type="stock",
        symbol_count=1,
        status="running",
        metadata={
            "requested_symbols": ["600999"],
            "instrument_types": ["stock"],
        },
    )
    db.finish_quote_fetch_run(
        run_id="unrelated-incident-600999",
        finished_at="2026-07-01T08:40:01+08:00",
        status="failed",
        success_count=0,
        failure_count=1,
        error_message="provider timeout",
        metadata={
            "requested_symbols": ["600999"],
            "instrument_types": ["stock"],
        },
    )
    unrelated_prep = automation_module.build_daily_candidate_preparation_check(
        state, run_date=RUN_DATE
    )
    assert unrelated_prep["status"] == "ready_for_window_time_evidence"
    assert unrelated_prep["blockers"] == []
    assert unrelated_prep["valuation_recovery_incidents"] == []
    assert unrelated_prep["deferred_window_time_gates"] == [
        "market_data",
        "decision_plan",
        "runtime_window",
    ]

    # 4. A new relevant incident arising after preparation is caught at formal in-window check.
    db.create_quote_fetch_run(
        run_id="late-post-prep-018125",
        started_at="2026-07-01T09:15:00+08:00",
        trigger="fund_nav_sync",
        provider="akshare",
        asset_type="open_end_fund",
        symbol_count=1,
        status="running",
        metadata={
            "requested_symbols": ["018125"],
            "instrument_types": ["open_end_fund"],
        },
    )
    db.persist_quote_ingestion_sync(
        QuoteIngestionCommand(
            symbol="018125",
            asset_type="open_end_fund",
            price=1.8199,
            volume=0.0,
            quote_timestamp="2026-06-30T15:00:00+08:00",
            captured_at="2026-07-01T09:15:01+08:00",
            quote_source="sina_fund_estimate",
            provider_name="sina",
            nav_date="2026-06-30",
            fetch_run_id="late-post-prep-018125",
        )
    )
    late_failed = db.finish_quote_fetch_run(
        run_id="late-post-prep-018125",
        finished_at="2026-07-01T09:15:02+08:00",
        status="success",
        success_count=1,
        failure_count=0,
        metadata={
            "requested_symbols": ["018125"],
            "instrument_types": ["open_end_fund"],
        },
    )
    assert late_failed is not None and late_failed["status"] == "failed"
    late_prep = automation_module.build_daily_candidate_preparation_check(
        state, run_date=RUN_DATE
    )
    assert late_prep["status"] == "blocked"
    assert late_prep["first_blocking_gate"] == "portfolio_valuation"
    assert late_prep["blockers"] == ["valuation_publication_recovery_required"]
