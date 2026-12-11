from __future__ import annotations

import asyncio
import json
from datetime import datetime
from types import SimpleNamespace

import pytest

from server.contracts.content_identity import content_fingerprint
from server.services.decision import daily_decision_morning_supplement as supplement
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
    DAILY_CANDIDATE_BACKGROUND_SCHEDULE_SCHEMA_VERSION,
    DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE,
    DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
    MORNING_SUPPLEMENT_SCHEMA,
)

DAY = "2026-12-11"
NOW = datetime.fromisoformat(f"{DAY}T10:30:00+08:00")


def schedule(status="already_attempted"):
    return {
        "schema_version": DAILY_CANDIDATE_BACKGROUND_SCHEDULE_SCHEMA_VERSION,
        "status": status,
        "run_date": DAY,
    }


def prior_attempt(status="interrupted_fail_closed"):
    return {
        "status": status,
        "finished_at": NOW.isoformat(),
        "source_ref": None,
        "payload_json": json.dumps(
            {
                "result_run_id": None,
                "evidence_refs": {"scan_run_ids": [], "daily_evidence_run_ids": []},
            }
        ),
    }


class DB:
    def __init__(self, rows=None):
        self.rows = rows or {}

    def list_automation_runs_sync(self, *, run_type, run_date, limit, offset):
        assert run_date == DAY
        return self.rows.get(run_type, [])


def test_morning_recovery_only_after_missed_or_clean_failed_early_attempt():
    db = DB({DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE: [prior_attempt()]})
    assert supplement.project_morning_supplement_schedule(
        db=db, schedule=schedule(), now=NOW
    )["due"]
    assert not supplement.project_morning_supplement_schedule(
        db=db, schedule=schedule(), now=NOW.replace(hour=11, minute=30)
    )["due"]
    assert not supplement.project_morning_supplement_schedule(
        db=db, schedule=schedule("due"), now=NOW
    )["due"]
    db.rows[DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE] = [{"status": "completed"}]
    assert not supplement.project_morning_supplement_schedule(
        db=db, schedule=schedule(), now=NOW
    )["due"]
    assert supplement.project_morning_supplement_schedule(
        db=DB(), schedule=schedule("missed_decision_window"), now=NOW
    )["due"]
    assert not supplement.project_morning_supplement_schedule(
        db=DB(
            {DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE: [prior_attempt("completed")]}
        ),
        schedule=schedule(),
        now=NOW,
    )["due"]


def interrupted_supplement():
    payload = {
        "schema_version": MORNING_SUPPLEMENT_SCHEMA,
        "run_date": DAY,
        "status": "interrupted",
        "preview_only": True,
        "authorizes_execution": False,
        "qualifies_reviewed_early_window": False,
        "creates_action_tasks": False,
        "risk_evaluation_performed": False,
        "selected_signals": [],
        "finished_at": NOW.isoformat(),
    }
    payload["evidence_fingerprint"] = content_fingerprint(payload)
    return {
        "run_id": f"automation:daily-candidate-morning-supplement:{DAY}",
        "status": "interrupted",
        "finished_at": NOW.isoformat(),
        "payload_json": json.dumps(payload),
    }


def test_interrupted_readonly_supplement_may_retry_once_without_overwriting():
    first = interrupted_supplement()
    db = DB(
        {
            DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE: [prior_attempt()],
            DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE: [first],
        }
    )
    result = supplement.project_morning_supplement_schedule(
        db=db, schedule=schedule(), now=NOW
    )
    assert result["due"] and result["attempt"] == 2
    db.rows[DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE].append(
        {**first, "run_id": first["run_id"] + ":retry"}
    )
    assert not supplement.project_morning_supplement_schedule(
        db=db, schedule=schedule(), now=NOW
    )["due"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stale", [False, True])
async def test_supplement_uses_two_readonly_scans_and_requires_fresh_exact_quotes(
    monkeypatch, stale
):
    calls = []

    class Scanner:
        def run_once(self, **kwargs):
            calls.append(kwargs)
            assert kwargs["persist_actions"] is False
            return {
                "status": "blocked",
                "preview_only": True,
                "action_tasks": [],
                "blockers": ["strategy_scan_outside_reviewed_decision_window"],
                "selected_signals": [{"symbol": "600001", "direction": "buy"}],
                "signal_selection_fingerprint": "selection",
                "input_fingerprint": "input",
                "output_fingerprint": "output",
                "raw_signal_count": 2,
                "market_date": "2026-12-10",
            }

        def current_input_blockers(self, **kwargs):
            return []

    class Freezer:
        def __init__(self, **kwargs):
            pass

        async def run_once(self, prepared, *, capture_scope):
            assert capture_scope == "supplement-test"
            return {
                "status": "complete",
                "run_id": "quote-run",
                "blockers": [],
                "quote_results": [
                    {
                        "symbol": "600001",
                        "quote_timestamp": NOW.replace(minute=0).isoformat()
                        if stale
                        else NOW.isoformat(),
                    }
                ],
            }

    async def read_plan(state):
        return {
            "decision_date": DAY,
            "summary": {"portfolio": {}, "market_data": {"source_health": "live"}},
        }, {"plan_date": DAY}

    monkeypatch.setattr(supplement, "DailyCandidateQuoteFreezeService", Freezer)
    monkeypatch.setattr(
        supplement, "current_account_action_evidence_blockers", lambda **kwargs: []
    )
    monkeypatch.setattr(
        supplement,
        "build_daily_candidate_preparation_check",
        lambda *args, **kwargs: {"status": "ready_for_window_time_evidence"},
    )
    monkeypatch.setattr(
        supplement,
        "verify_daily_candidate_preparation_check",
        lambda *args, **kwargs: True,
    )
    state = SimpleNamespace(db=DB(), trading_controls=None, scanner=Scanner())
    result = await supplement._preview_morning_supplement(
        state=state,
        run_date=DAY,
        run_id="supplement-test",
        plan_reader=read_plan,
        quote_refresher=None,
        clock=lambda: NOW,
    )
    assert len(calls) == 2
    assert calls[1]["expected_signal_selection_fingerprint"] == "selection"
    assert result["status"] == ("blocked" if stale else "completed_preview")
    assert len(result["selected_signals"]) == (0 if stale else 1)


@pytest.mark.asyncio
async def test_cancelled_supplement_persists_terminal_claim_before_retry(monkeypatch):
    class ClaimDB(DB):
        def claim_automation_run_once_sync(self, **kwargs):
            row = {
                "run_id": kwargs["run_id"],
                "run_type": kwargs["run_type"],
                "run_date": kwargs["run_date"],
                "started_at": kwargs["claimed_at"],
                "execution_mode": kwargs["execution_mode"],
                "status": "claimed",
                "payload_json": json.dumps(kwargs["payload"]),
            }
            self.rows.setdefault(kwargs["run_type"], []).append(row)
            return {"claimed": True, "run": row}

        def upsert_automation_run_sync(self, row):
            self.rows[row["run_type"]][-1] = {
                **row,
                "payload_json": json.dumps(row["payload"]),
            }

    async def cancelled(**kwargs):
        raise asyncio.CancelledError

    monkeypatch.setattr(supplement, "_preview_morning_supplement", cancelled)
    db = ClaimDB({DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE: [prior_attempt()]})
    with pytest.raises(asyncio.CancelledError):
        await supplement.run_morning_supplement(
            state=SimpleNamespace(db=db),
            schedule=schedule(),
            plan_reader=None,
            quote_refresher=None,
            clock=lambda: NOW,
        )
    row = db.rows[DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE][0]
    assert row["status"] == "interrupted"
    assert json.loads(row["payload_json"])["authorizes_execution"] is False
    assert (
        supplement.project_morning_supplement_schedule(
            db=db, schedule=schedule(), now=NOW
        )["attempt"]
        == 2
    )
    row["status"] = "claimed"
    assert (
        supplement.project_morning_supplement_schedule(
            db=db, schedule=schedule(), now=NOW
        )["status"]
        == "claim_unresolved"
    )
