"""Historical daily reports preserve failed, missing, and research-only days."""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timedelta
from typing import Any

import pytest

from server.contracts.content_identity import content_fingerprint
from server.services.decision import daily_decision_report as report
from server.services.decision.daily_decision_evidence_identity import (
    daily_candidate_input_fingerprint,
    daily_candidate_record_fingerprint,
)


def _calendar(year: int) -> dict[str, Any]:
    current = date(year, 1, 1)
    days = []
    while current.year == year:
        days.append(
            {"date": current.isoformat(), "is_trading_day": current.weekday() < 5}
        )
        current += timedelta(days=1)
    source = "a" * 64
    return {
        "exchange": "SSE",
        "year": year,
        "days_json": json.dumps(days),
        "trading_day_count": sum(item["is_trading_day"] for item in days),
        "closed_day_count": sum(not item["is_trading_day"] for item in days),
        "source_fingerprint": source,
        "verification_source_fingerprint": source,
        "official_source_fingerprint": "b" * 64,
        "official_source_url": "https://example.test/calendar",
        "official_verified_at": f"{year}-01-01T00:00:00+08:00",
        "official_verified_by": "test",
        "official_verification_status": "verified",
    }


def _run(
    run_type: str,
    status: str,
    payload: dict[str, Any],
    *,
    run_id: str | None = None,
    source_ref: str | None = None,
    run_date: str = "2026-09-24",
) -> dict[str, Any]:
    return {
        "run_id": run_id or f"{run_type}:{status}",
        "run_type": run_type,
        "run_date": run_date,
        "status": status,
        "started_at": f"{run_date}T09:36:00+08:00",
        "finished_at": f"{run_date}T09:37:00+08:00",
        "created_at": f"{run_date}T09:36:00+08:00",
        "source_ref": source_ref,
        "payload_json": json.dumps(payload),
    }


class _DB:
    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows = rows or []
        self.calendars = {2026: _calendar(2026)}

    def get_market_calendar_snapshot_sync(
        self, *, exchange: str, year: int
    ) -> dict[str, Any] | None:
        assert exchange == "SSE"
        return self.calendars.get(year)

    def list_automation_runs_sync(
        self, *, run_type: str, run_date: str, limit: int, offset: int
    ) -> list[dict[str, Any]]:
        assert limit == -1 and offset == 0
        return [
            row
            for row in self.rows
            if row["run_type"] == run_type and row["run_date"] == run_date
        ]


def _scan(
    *,
    status: str = "completed",
    run_id: str = "scan:one",
    signal_id: int = 41,
    action_id: int = 91,
    account_blocked_buys: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    blocked_buys = account_blocked_buys or []
    payload = {
        "status": status,
        "blockers": [],
        "normal_no_signal": status == "completed_no_signal" and not blocked_buys,
        "account_blocked_buys": blocked_buys,
        "market_date": "2026-09-23",
        "receipt_fingerprints": ["receipt:one"],
        "selected_signal_count": 1 if status == "completed" else 0,
        "selected_signals": (
            [
                {
                    "symbol": "600869",
                    "direction": "buy",
                    "strategy_id": "strategy:one",
                    "frozen_close": 22.03,
                    "frozen_market_date": "2026-09-23",
                }
            ]
            if status == "completed"
            else []
        ),
        "action_tasks": (
            [{"source_signal_id": signal_id, "action_id": action_id}]
            if status == "completed"
            else []
        ),
    }
    payload["raw_signals"] = [
        *payload["selected_signals"],
        *[
            {
                "symbol": item["symbol"],
                "strategy_id": item["strategy_id"],
                "direction": "buy",
                "frozen_close": 66.0,
                "frozen_market_date": "2026-09-23",
            }
            for item in blocked_buys
        ],
    ]
    payload["raw_signal_count"] = len(payload["raw_signals"])
    payload["output_fingerprint"] = "sha256:" + content_fingerprint(payload)
    return _run("promoted_strategy_universe_scan", status, payload, run_id=run_id)


def _evidence(
    *,
    outcome: str,
    action_ids: list[int],
    scan_run_id: str | None = "scan:one",
    gate_status: str = "pass",
) -> dict[str, Any]:
    payload = {
        "decision_outcome": outcome,
        "production_gate": {
            "status": gate_status,
            "blockers": [] if gate_status == "pass" else ["account_truth_blocked"],
        },
        "input_snapshot": {"promoted_strategy_scan_run_id": scan_run_id},
        "promoted_strategy_scan_run_id": scan_run_id,
        "manual_order_ticket_candidates": [
            {"action_id": action_id} for action_id in action_ids
        ],
        "no_action_reasons": [] if action_ids else ["no_strategy_action"],
    }
    payload["input_fingerprint"] = daily_candidate_input_fingerprint(payload)
    payload["production_record_fingerprint"] = daily_candidate_record_fingerprint(
        payload
    )
    return _run(
        "daily_decision_evidence",
        "paper_shadow_completed" if action_ids else "no_candidates",
        payload,
        run_id="daily:one",
    )


def _attempt(
    *,
    outcome: str = "manual_order_ticket_candidate",
    scan_run_id: str | None = "scan:one",
) -> dict[str, Any]:
    return _run(
        "daily_candidate_background_attempt",
        "completed",
        {
            "result_run_id": "daily:one",
            "decision_outcome": outcome,
            "promoted_strategy_scan_run_id": scan_run_id,
        },
        run_id="attempt:one",
        source_ref="daily:one",
    )


def test_missing_market_day_remains_visible_without_a_run(monkeypatch) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    db = _DB()

    index = report.list_daily_decision_reports(db, limit=2, as_of=date(2026, 9, 24))

    assert index["status"] == "complete"
    assert [item["report_date"] for item in index["reports"]] == [
        "2026-09-24",
        "2026-09-23",
    ]
    assert all(item["status"] == "missing_run" for item in index["reports"])
    assert index["calendar_evidence_refs"]


def test_failed_attempt_exposes_stage_without_claiming_no_signal(monkeypatch) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    failed = _run(
        "daily_candidate_background_attempt",
        "failed_closed",
        {
            "failure_stage": "portfolio_snapshot",
            "failure_code": "market_revision_conflict",
            "error_type": "PortfolioReadSnapshotRejected",
            "evidence_refs": ["snapshot:42"],
        },
    )

    daily = report.get_daily_decision_report(_DB([failed]), "2026-09-24")

    assert daily["status"] == "failed"
    assert daily["attempts"][0]["failure_stage"] == "portfolio_snapshot"
    assert daily["attempts"][0]["evidence_refs"] == ["snapshot:42"]
    assert daily["authoritative_candidate_count"] == 0


def test_morning_supplement_preserves_early_failure_and_never_counts_formal_candidate(
    monkeypatch,
):
    from server.services.decision.daily_decision_evidence_contracts import (
        MORNING_SUPPLEMENT_SCHEMA,
    )

    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    day = "2026-09-24"
    failed = _run(
        "daily_candidate_background_attempt",
        "interrupted_fail_closed",
        {"failure_code": "attempt_interrupted"},
    )
    payload = {
        "schema_version": MORNING_SUPPLEMENT_SCHEMA,
        "run_date": day,
        "status": "completed_preview",
        "preview_only": True,
        "authorizes_execution": False,
        "qualifies_reviewed_early_window": False,
        "creates_action_tasks": False,
        "risk_evaluation_performed": False,
        "raw_signal_count": 2,
        "selected_signals": [
            {
                "symbol": "600001",
                "direction": "buy",
                "quote_timestamp": f"{day}T10:00:00+08:00",
            }
        ],
        "blockers": [],
    }
    payload["evidence_fingerprint"] = content_fingerprint(payload)
    late = _run("daily_candidate_morning_supplement", "completed_preview", payload)
    daily = report.get_daily_decision_report(_DB([failed, late]), day)
    assert daily["status"] == "failed" and daily["authoritative_candidate_count"] == 0
    assert (
        daily["morning_supplements"][0]["selected_signals"]
        == payload["selected_signals"]
    )
    tampered = _run(
        "daily_candidate_morning_supplement",
        "completed_preview",
        {**payload, "authorizes_execution": True},
    )
    assert (
        report.get_daily_decision_report(_DB([failed, tampered]), day)[
            "morning_supplements"
        ][0]["status"]
        == "unavailable"
    )


def test_orphan_scan_is_visible_but_not_a_completed_daily_report(monkeypatch) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})

    daily = report.get_daily_decision_report(_DB([_scan()]), "2026-09-24")

    assert daily["status"] == "missing_run"
    assert daily["scans"][0]["run_id"] == "scan:one"
    assert daily["candidates"][0]["signal_id"] == 41
    assert daily["candidates"][0]["report_authoritative"] is False
    assert "promoted_scan_without_daily_attempt" in daily["reason_codes"]


def test_older_scan_without_raw_signal_details_keeps_its_valid_selected_signal(
    monkeypatch,
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    scan = _scan()
    payload = json.loads(scan["payload_json"])
    payload.pop("raw_signals")
    payload["raw_signal_count"] = 17
    payload.pop("output_fingerprint")
    payload["output_fingerprint"] = "sha256:" + content_fingerprint(payload)
    scan["payload_json"] = json.dumps(payload)

    daily = report.get_daily_decision_report(_DB([scan]), "2026-09-24")

    assert daily["scans"][0]["integrity_valid"] is True
    assert daily["candidates"][0]["symbol"] == "600869"
    assert daily["candidates"][0]["report_authoritative"] is False


def test_exact_completed_chain_identifies_formal_candidate(monkeypatch) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    db = _DB(
        [
            _scan(),
            _evidence(outcome="manual_order_ticket_candidate", action_ids=[91]),
            _attempt(),
        ]
    )

    daily = report.get_daily_decision_report(db, "2026-09-24")

    assert daily["status"] == "formal_candidate"
    assert daily["authoritative_candidate_count"] == 1
    assert daily["candidates"][0]["report_authoritative"] is True
    assert daily["candidates"][0]["frozen_price"] == 22.03
    assert daily["candidates"][0]["source_ref"] == "scan:one:signal:41"


def test_old_unbound_scan_cannot_become_formal_even_with_unique_action(
    monkeypatch,
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    db = _DB(
        [
            _scan(run_id="scan:one"),
            _evidence(
                outcome="manual_order_ticket_candidate",
                action_ids=[91],
                scan_run_id=None,
            ),
            _attempt(scan_run_id=None),
        ]
    )

    daily = report.get_daily_decision_report(db, "2026-09-24")

    assert daily["status"] == "blocked"
    assert daily["authoritative_candidate_count"] == 0
    assert daily["candidates"][0]["report_authoritative"] is False
    assert "final_scan_linkage_missing" in daily["reason_codes"]


def test_exact_scan_binding_selects_only_its_candidate_across_scans(
    monkeypatch,
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    db = _DB(
        [
            _scan(run_id="scan:one"),
            _scan(run_id="scan:two"),
            _evidence(outcome="manual_order_ticket_candidate", action_ids=[91]),
            _attempt(),
        ]
    )

    daily = report.get_daily_decision_report(db, "2026-09-24")

    assert daily["status"] == "formal_candidate"
    assert daily["authoritative_candidate_count"] == 1
    assert [
        (item["scan_run_id"], item["report_authoritative"])
        for item in daily["candidates"]
    ] == [
        ("scan:one", True),
        ("scan:two", False),
    ]


@pytest.mark.parametrize(
    "conflict", ["top_level_scan", "attempt_scan", "input_fingerprint"]
)
def test_conflicting_final_chain_cannot_create_formal_candidate(
    monkeypatch, conflict: str
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    evidence = _evidence(outcome="manual_order_ticket_candidate", action_ids=[91])
    attempt = _attempt()
    if conflict == "top_level_scan":
        payload = json.loads(evidence["payload_json"])
        payload["promoted_strategy_scan_run_id"] = "scan:two"
        evidence["payload_json"] = json.dumps(payload)
    elif conflict == "attempt_scan":
        payload = json.loads(attempt["payload_json"])
        payload["promoted_strategy_scan_run_id"] = "scan:two"
        attempt["payload_json"] = json.dumps(payload)
    else:
        payload = json.loads(evidence["payload_json"])
        payload["input_fingerprint"] = "stale"
        payload["production_record_fingerprint"] = daily_candidate_record_fingerprint(
            payload
        )
        evidence["payload_json"] = json.dumps(payload)

    daily = report.get_daily_decision_report(
        _DB([_scan(), evidence, attempt]), "2026-09-24"
    )

    assert daily["status"] == "blocked"
    assert daily["authoritative_candidate_count"] == 0
    assert daily["candidates"][0]["report_authoritative"] is False


def test_verified_completed_no_signal_is_distinct_from_missing_run(monkeypatch) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    db = _DB(
        [
            _scan(status="completed_no_signal"),
            _evidence(outcome="no_action", action_ids=[]),
            _attempt(outcome="no_action"),
        ]
    )

    daily = report.get_daily_decision_report(db, "2026-09-24")

    assert daily["status"] == "completed_no_signal"
    assert daily["candidates"] == []


def test_no_signal_with_blocked_production_gate_remains_blocked(monkeypatch) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    db = _DB(
        [
            _scan(status="completed_no_signal"),
            _evidence(outcome="no_action", action_ids=[], gate_status="blocked"),
            _attempt(outcome="no_action"),
        ]
    )

    daily = report.get_daily_decision_report(db, "2026-09-24")

    assert daily["status"] == "blocked"
    assert daily["authoritative_candidate_count"] == 0


def test_account_blocked_buy_is_not_normal_no_signal(monkeypatch) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    db = _DB(
        [
            _scan(
                status="completed_no_signal",
                account_blocked_buys=[
                    {
                        "symbol": "301251",
                        "strategy_id": "strategy:one",
                        "board": "chinext",
                        "reason": "board_permission_disabled",
                    }
                ],
            ),
            _evidence(outcome="no_action", action_ids=[]),
            _attempt(outcome="no_action"),
        ]
    )

    daily = report.get_daily_decision_report(db, "2026-09-24")

    assert daily["status"] == "blocked"
    assert daily["scans"][0]["account_blocked_buys"][0]["symbol"] == "301251"
    assert daily["blocked_signals"][0]["frozen_price"] == 66.0
    assert daily["blocked_signals"][0]["source_bound"] is True
    summary = report.list_daily_decision_reports(
        db, limit=1, as_of=date(2026, 9, 24), summary_only=True
    )["reports"][0]
    assert summary["status"] == daily["status"]
    assert summary["blocked_signal_count"] == 1 and "blocked_signals" not in summary
    page = report.get_daily_decision_report(
        db, "2026-09-24", blocked_limit=1, blocked_offset=1
    )
    assert page["blocked_signal_count"] == 1 and page["blocked_signals"] == []
    assert page["scans"][0]["account_blocked_buys"] == []
    assert page["blocked_reason_counts"] == {"board_permission_disabled": 1}
    assert daily["blocked_signals"][0]["report_authoritative"] is False
    assert (
        "account_buy_blocked:301251:board_permission_disabled" in daily["reason_codes"]
    )


def test_unverified_calendar_cannot_create_history(monkeypatch) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    db = _DB()
    db.calendars = {}

    index = report.list_daily_decision_reports(db, as_of=date(2026, 9, 24))

    assert index["status"] == "unavailable"
    assert index["reports"] == []
    with pytest.raises(LookupError, match="verified market calendar unavailable"):
        report.get_daily_decision_report(db, "2026-09-24")


def test_research_preview_does_not_change_generation_status(monkeypatch) -> None:
    preview = {
        "run_id": "research:one",
        "selection_id": "selection:one",
        "status": "no_selection",
        "research_only": True,
        "operations": [
            {"symbol": "301251", "operation": "buy_candidate", "research_only": True}
        ],
    }
    monkeypatch.setattr(
        report,
        "_research_by_date",
        lambda _db, _dates: {"2026-09-24": [preview]},
    )

    daily = report.get_daily_decision_report(_DB(), "2026-09-24")

    assert daily["status"] == "missing_run"
    assert daily["research_previews"][0]["operations"][0]["symbol"] == "301251"
    assert daily["authoritative_candidate_count"] == 0


def test_blocked_scan_with_empty_action_tasks_preserves_integrity_and_candidate_display(
    monkeypatch,
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    blocked_buys = [
        {
            "symbol": "301251",
            "strategy_id": "strategy:one",
            "board": "chinext",
            "reason": "board_permission_disabled",
        }
    ]
    raw_signals = [
        {
            "symbol": "600869",
            "direction": "buy",
            "strategy_id": "strategy:one",
            "frozen_close": 22.03,
            "frozen_market_date": "2026-09-23",
        },
        {
            "symbol": "301251",
            "direction": "buy",
            "strategy_id": "strategy:one",
            "frozen_close": 66.0,
            "frozen_market_date": "2026-09-23",
        },
    ]
    payload = {
        "status": "blocked",
        "blockers": ["daily_candidate_quote_freeze:quote_age_exceeded"],
        "normal_no_signal": False,
        "account_blocked_buys": blocked_buys,
        "market_date": "2026-09-23",
        "receipt_fingerprints": ["receipt:one"],
        "selected_signal_count": 1,
        "selected_signals": [raw_signals[0]],
        "action_tasks": [],
        "raw_signals": raw_signals,
        "raw_signal_count": 2,
    }
    payload["output_fingerprint"] = "sha256:" + content_fingerprint(payload)
    scan_row = _run(
        "promoted_strategy_universe_scan", "blocked", payload, run_id="scan:blocked"
    )

    daily = report.get_daily_decision_report(_DB([scan_row]), "2026-09-24")

    assert daily["scans"][0]["integrity_valid"] is True
    assert daily["scans"][0]["action_count"] == 0
    assert len(daily["candidates"]) == 1
    assert daily["candidates"][0]["symbol"] == "600869"
    assert daily["candidates"][0]["action_id"] is None
    assert daily["candidates"][0]["report_authoritative"] is False
    assert daily["blocked_signals"][0]["symbol"] == "301251"
    assert daily["blocked_signals"][0]["source_bound"] is True
    assert "promoted_scan_integrity_invalid" not in daily["reason_codes"]
    assert (
        "formal_signals_without_authoritative_daily_ticket" not in daily["reason_codes"]
    )


def test_blocked_scan_with_tampered_fingerprint_fails_integrity_and_clears_source_bound(
    monkeypatch,
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    blocked_buys = [
        {
            "symbol": "301251",
            "strategy_id": "strategy:one",
            "board": "chinext",
            "reason": "board_permission_disabled",
        }
    ]
    raw_signals = [
        {
            "symbol": "600869",
            "direction": "buy",
            "strategy_id": "strategy:one",
            "frozen_close": 22.03,
            "frozen_market_date": "2026-09-23",
        },
        {
            "symbol": "301251",
            "direction": "buy",
            "strategy_id": "strategy:one",
            "frozen_close": 66.0,
            "frozen_market_date": "2026-09-23",
        },
    ]
    payload = {
        "status": "blocked",
        "blockers": ["daily_candidate_quote_freeze:quote_age_exceeded"],
        "normal_no_signal": False,
        "account_blocked_buys": blocked_buys,
        "market_date": "2026-09-23",
        "receipt_fingerprints": ["receipt:one"],
        "selected_signal_count": 1,
        "selected_signals": [raw_signals[0]],
        "action_tasks": [],
        "raw_signals": raw_signals,
        "raw_signal_count": 2,
        "output_fingerprint": "sha256:corrupted_fingerprint",
    }
    scan_row = _run(
        "promoted_strategy_universe_scan", "blocked", payload, run_id="scan:corrupt"
    )

    daily = report.get_daily_decision_report(_DB([scan_row]), "2026-09-24")

    assert daily["scans"][0]["integrity_valid"] is False
    assert daily["blocked_signals"][0]["source_bound"] is False
    assert "promoted_scan_integrity_invalid" in daily["reason_codes"]


def test_blocked_scan_linked_to_attempt_does_not_falsely_report_final_scan_linkage_missing(
    monkeypatch,
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    payload = {
        "status": "blocked",
        "blockers": ["daily_candidate_quote_freeze:quote_age_exceeded"],
        "normal_no_signal": False,
        "account_blocked_buys": [],
        "market_date": "2026-09-23",
        "receipt_fingerprints": ["receipt:one"],
        "selected_signal_count": 1,
        "selected_signals": [
            {
                "symbol": "600869",
                "direction": "buy",
                "strategy_id": "strategy:one",
                "frozen_close": 22.03,
                "frozen_market_date": "2026-09-23",
            }
        ],
        "action_tasks": [],
        "raw_signals": [
            {
                "symbol": "600869",
                "direction": "buy",
                "strategy_id": "strategy:one",
                "frozen_close": 22.03,
                "frozen_market_date": "2026-09-23",
            }
        ],
        "raw_signal_count": 1,
    }
    payload["output_fingerprint"] = "sha256:" + content_fingerprint(payload)
    scan_row = _run(
        "promoted_strategy_universe_scan", "blocked", payload, run_id="scan:blocked"
    )

    evidence_row = _evidence(
        outcome="no_action",
        action_ids=[],
        scan_run_id="scan:blocked",
        gate_status="blocked",
    )
    attempt_row = _attempt(outcome="no_action", scan_run_id="scan:blocked")

    daily = report.get_daily_decision_report(
        _DB([scan_row, evidence_row, attempt_row]), "2026-09-24"
    )

    assert daily["status"] == "blocked"
    assert daily["authoritative_candidate_count"] == 0
    assert "final_scan_linkage_missing" not in daily["reason_codes"]
    assert "promoted_scan_integrity_invalid" not in daily["reason_codes"]


def test_blocked_scan_with_non_empty_action_tasks_fails_integrity(
    monkeypatch,
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    blocked_buys = [
        {
            "symbol": "301251",
            "strategy_id": "strategy:one",
            "board": "chinext",
            "reason": "board_permission_disabled",
        }
    ]
    raw_signals = [
        {
            "symbol": "600869",
            "direction": "buy",
            "strategy_id": "strategy:one",
            "frozen_close": 22.03,
            "frozen_market_date": "2026-09-23",
        },
        {
            "symbol": "301251",
            "strategy_id": "strategy:one",
            "direction": "buy",
            "frozen_close": 66.0,
            "frozen_market_date": "2026-09-23",
        },
    ]
    payload = {
        "status": "blocked",
        "blockers": ["daily_candidate_quote_freeze:quote_age_exceeded"],
        "normal_no_signal": False,
        "account_blocked_buys": blocked_buys,
        "market_date": "2026-09-23",
        "receipt_fingerprints": ["receipt:one"],
        "selected_signal_count": 1,
        "selected_signals": [raw_signals[0]],
        "action_tasks": [{"action_id": 1, "source_signal_id": 0}],
        "raw_signals": raw_signals,
        "raw_signal_count": 2,
    }
    payload["output_fingerprint"] = "sha256:" + content_fingerprint(payload)
    scan_row = _run(
        "promoted_strategy_universe_scan",
        "blocked",
        payload,
        run_id="scan:blocked_with_actions",
    )

    daily = report.get_daily_decision_report(_DB([scan_row]), "2026-09-24")

    assert daily["scans"][0]["integrity_valid"] is False
    assert len(daily["candidates"]) == 0
    assert daily["blocked_signals"][0]["source_bound"] is False
    assert "promoted_scan_integrity_invalid" in daily["reason_codes"]


def test_blocked_scan_with_non_list_action_tasks_fails_integrity(
    monkeypatch,
) -> None:
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    blocked_buys = [
        {
            "symbol": "301251",
            "strategy_id": "strategy:one",
            "board": "chinext",
            "reason": "board_permission_disabled",
        }
    ]
    raw_signals = [
        {
            "symbol": "600869",
            "direction": "buy",
            "strategy_id": "strategy:one",
            "frozen_close": 22.03,
            "frozen_market_date": "2026-09-23",
        },
        {
            "symbol": "301251",
            "strategy_id": "strategy:one",
            "direction": "buy",
            "frozen_close": 66.0,
            "frozen_market_date": "2026-09-23",
        },
    ]
    payload = {
        "status": "blocked",
        "blockers": ["daily_candidate_quote_freeze:quote_age_exceeded"],
        "normal_no_signal": False,
        "account_blocked_buys": blocked_buys,
        "market_date": "2026-09-23",
        "receipt_fingerprints": ["receipt:one"],
        "selected_signal_count": 1,
        "selected_signals": [raw_signals[0]],
        "action_tasks": "not_a_list",
        "raw_signals": raw_signals,
        "raw_signal_count": 2,
    }
    payload["output_fingerprint"] = "sha256:" + content_fingerprint(payload)
    scan_row = _run(
        "promoted_strategy_universe_scan",
        "blocked",
        payload,
        run_id="scan:blocked_non_list_actions",
    )

    daily = report.get_daily_decision_report(_DB([scan_row]), "2026-09-24")

    assert daily["scans"][0]["integrity_valid"] is False
    assert len(daily["candidates"]) == 0
    assert daily["blocked_signals"][0]["source_bound"] is False
    assert "promoted_scan_integrity_invalid" in daily["reason_codes"]


@pytest.fixture
def published_ticket(tmp_path, monkeypatch):
    from server.db import AppDatabase
    from server.services.decision.daily_decision_evidence_identity import (
        manual_ticket_candidate_fingerprint,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    signal = dict(
        timestamp="2026-09-24T09:37:00+08:00",
        symbol="600869",
        direction="buy",
        target_weight=0.25,
        strategy_id="strategy:one",
        price=22.03,
        asset_class="stock",
    )
    signal_id = db.save_signal_sync(**signal)
    action_id = db.upsert_action_task_sync(
        **signal,
        source_signal_id=signal_id,
        title="Entry",
        detail="Pullback",
        urgency="normal",
    )
    evidence = _evidence(
        outcome="manual_order_ticket_candidate", action_ids=[action_id]
    )
    payload = report._payload(evidence)
    ticket = payload["manual_order_ticket_candidates"][0]
    ticket.update(
        plan_date="2026-09-24",
        symbol="600869",
        side="buy",
        quantity=400,
        limit_price=22,
        estimated_gross_amount=8800,
        estimated_total_fee=5.2,
        estimated_net_cash_impact=-8805.2,
        manual_confirmation_required=True,
        authorizes_execution=False,
        broker_submission_enabled=False,
        order_type="limit",
        risk_gate_status="passed",
    )
    ticket["ticket_candidate_fingerprint"] = manual_ticket_candidate_fingerprint(ticket)

    def seal():
        payload["input_fingerprint"] = daily_candidate_input_fingerprint(payload)
        payload["production_record_fingerprint"] = daily_candidate_record_fingerprint(
            payload
        )
        evidence["payload_json"] = json.dumps(payload)

    seal()
    runs = _DB([_scan(signal_id=signal_id, action_id=action_id), evidence, _attempt()])
    monkeypatch.setattr(
        db, "get_market_calendar_snapshot_sync", runs.get_market_calendar_snapshot_sync
    )
    monkeypatch.setattr(db, "list_automation_runs_sync", runs.list_automation_runs_sync)
    monkeypatch.setattr(report, "_research_by_date", lambda *_: {})

    return db, signal, signal_id, runs, ticket, seal


def test_formal_ticket_review_separates_unconfirmed_human_and_linked_fills(
    published_ticket,
    monkeypatch,
):
    from server.services.decision.decision_outcome_review import (
        DECISION_OUTCOME_REVIEW_CONFIRMATION,
        DecisionOutcomeReviewRequest,
        DecisionOutcomeReviewService,
        DecisionOutcomeReviewStore,
    )

    db, signal, signal_id, runs, ticket, seal = published_ticket

    def comparison():
        daily = report.get_daily_decision_report(db, "2026-09-24")
        return daily["candidates"][0]["account_review"]

    assert comparison()["plan"]["quantity"] == 400
    assert comparison()["actual"] == {"status": "no_linked_record"}
    morning = datetime.fromisoformat("2026-09-24T09:38:00+08:00")
    from server.services.decision.daily_ticket_review import current_ticket_review

    scan = {
        "run_id": "scan:one",
        "verified": True,
        "status": "completed",
        "output_fingerprint": report._payload(runs.rows[0])["output_fingerprint"],
    }
    review = current_ticket_review(db, "2026-09-24", scan, morning)
    assert review and review["authorizes_execution"] is False
    assert review["entries"][0]["reference_close"] == 22.03
    assert review["entries"][0]["quantity"] == 400
    assert review["entries"][0]["limit_price"] == "22"
    assert review["entries"][0]["last_observation"] is None
    for change in (
        {"verified": False},
        {"output_fingerprint": "other"},
        {"run_id": "other"},
    ):
        assert (
            current_ticket_review(db, "2026-09-24", {**scan, **change}, morning) is None
        )
    assert report.tracked_ticket_symbols(db, morning) == {"600869"}
    assert report.tracked_ticket_symbols(db, morning - timedelta(minutes=2)) == set()
    assert report.tracked_ticket_symbols(db, morning.replace(hour=12)) == set()
    assert report.tracked_ticket_symbols(db, morning.replace(hour=15)) == set()
    assert report.tracked_ticket_symbols(db, morning + timedelta(days=1)) == set()

    def locked(**_):
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as patch:
        patch.setattr(db, "list_fills_sync", locked)
        assert comparison()["actual"] == {"status": "unavailable"}
    linked = dict(timestamp=signal["timestamp"], symbol=signal["symbol"], side="buy")

    def order(key, mode, source):
        db.record_order_sync(
            **linked,
            order_id=key,
            order_type="limit",
            quantity=400,
            price=22,
            execution_mode=mode,
            payload={"source_signal_id": source},
        )

    def fill(key, mode, qty, price):
        db.record_fill_sync(
            **linked,
            order_id=key,
            fill_id=f"{key}-{qty}",
            fill_quantity=qty,
            fill_price=price,
            execution_mode=mode,
        )

    order("shadow", "paper_shadow", signal_id)
    fill("shadow", "paper_shadow", 400, 22)
    order("other", "manual", signal_id + 1)
    fill("other", "manual", 400, 22)
    assert comparison()["actual"] == {"status": "no_linked_record"}
    service = DecisionOutcomeReviewService(
        db=db,
        store=DecisionOutcomeReviewStore(db.path),
        now=lambda: "2026-09-24T07:00:00+00:00",
    )
    service.review(
        signal_id,
        DecisionOutcomeReviewRequest(
            idempotency_key="manual-skip",
            reviewed_by="owner",
            user_decision="ignored",
            outcome="not_executed",
            note="No trade was entered for this signal.",
            expected_target_fingerprint=service.preview(signal_id).fingerprint,
            confirmation=DECISION_OUTCOME_REVIEW_CONFIRMATION,
        ),
    )
    assert comparison()["actual"] == {"status": "confirmed_not_executed"}
    order("linked", "manual", signal_id)
    assert comparison()["actual"] == {"status": "order_recorded_no_fill"}
    fill("linked", "manual", 100, 21.7)
    fill("linked", "manual", 200, 22)
    actual = comparison()["actual"]
    assert actual["status"] == "fills_linked" and actual["fill_count"] == 2
    assert float(actual["quantity"]) == 300
    assert float(actual["average_price"]) == 21.9

    ticket["quantity"] = 100
    seal()
    assert comparison() is None
    assert report.tracked_ticket_symbols(db, morning) == set()


def test_post_publication_observation_excludes_early_future_and_unhealthy_prices():
    from types import SimpleNamespace

    from server.services.decision.daily_ticket_review import add_ticket_observations

    quote = {
        "symbol": "600869",
        "asset_type": "stock",
        "quote_status": "live",
        "provider_name": "fixture",
        "provider_status": "live",
        "price": 22,
    }
    db = SimpleNamespace(
        get_latest_quote_sync=lambda *_: quote, get_automation_run_sync=lambda _: None
    )
    now = datetime.fromisoformat("2026-09-24T10:00:00+08:00")

    def mark(at):
        quote["quote_timestamp"] = at
        ticket = {
            "report_authoritative": True,
            "symbol": "600869",
            "account_review": {"plan": {"limit_price": "20"}},
        }
        daily = {
            "attempts": [_attempt()],
            "status": "formal_candidate",
            "report_date": "2026-09-24",
            "candidates": [ticket],
        }
        add_ticket_observations(db, daily, now)
        return ticket["last_observation"]

    assert mark("2026-09-24T09:36:59+08:00") is None
    assert mark("2026-09-24T10:00:01+08:00") is None
    assert mark("2026-09-24T01:38:00+00:00")["change_from_limit_pct"] == 10
    quote["quote_status"] = "stale"
    assert mark("2026-09-24T09:59:59+08:00") is None


def test_only_matching_completed_stock_poll_can_verify_a_later_ticket_quote(tmp_path):
    from decimal import Decimal

    from server.contracts.quote_ingestion import QuoteIngestionCommand
    from server.db import AppDatabase
    from server.persistence.daily_candidate_outcome_store import (
        verified_ticket_quote_run,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    stamp = datetime.fromisoformat("2026-09-24T09:36:27+08:00")
    db.create_quote_fetch_run(
        run_id="poll",
        started_at="2026-09-24T09:36:29",
        trigger="scheduler_poll",
        status="running",
        provider="fixture",
        asset_type="stock",
        symbol_count=1,
        metadata={"requested_symbols": ["600869"], "instrument_types": ["stock"]},
    )
    db.persist_quote_ingestion_sync(
        QuoteIngestionCommand(
            symbol="600869",
            asset_type="stock",
            price=22,
            volume=10,
            quote_timestamp=stamp.isoformat(),
            captured_at="2026-09-24T09:36:29+08:00",
            quote_source="fixture_live",
            provider_name="fixture",
            quote_status="live",
            provider_status="live",
            captured_reason="scheduler_poll",
            fetch_run_id="poll",
        )
    )
    args = dict(
        symbol="600869",
        stamp=stamp,
        source="fixture_live",
        price=Decimal("22.00"),
        published=stamp + timedelta(seconds=35),
    )
    assert verified_ticket_quote_run(db.path, **args) is None
    db.finish_quote_fetch_run(
        run_id="poll",
        finished_at="2026-09-24T09:36:30",
        status="success",
        success_count=1,
        metadata={
            "trigger": "scheduler_poll",
            "success_symbols": ["600869"],
            "asset_types": ["stock"],
            "symbols": ["600869"],
        },
    )
    assert verified_ticket_quote_run(db.path, **args) == "poll"
    for change in (
        {"published": stamp},
        {"stamp": stamp + timedelta(microseconds=1)},
        {"price": Decimal("22.01")},
        {"source": "other"},
        {"symbol": "600870"},
    ):
        assert verified_ticket_quote_run(db.path, **{**args, **change}) is None


@pytest.mark.parametrize("side", ["sell", "buy"])
def test_ticket_plan_replays_original_float_arithmetic_without_amount_tolerance(side):
    from decimal import Decimal
    from math import inf, nextafter

    from server.services.decision.daily_decision_evidence_contracts import (
        DAILY_CANDIDATE_MANUAL_TICKET_SCHEMA_VERSION,
    )
    from server.services.decision.daily_decision_evidence_identity import (
        manual_ticket_candidate_fingerprint,
    )
    from server.services.decision.daily_execution_review import verified_ticket_plan

    candidate = dict(
        decision_date="2026-09-24", symbol="600869", direction=side, action_id=43
    )
    gross = 9.71 * 100.0
    sign = 1 if side == "sell" else -1
    cash = sign * gross - 5.5
    ticket = dict(
        schema_version=DAILY_CANDIDATE_MANUAL_TICKET_SCHEMA_VERSION,
        asset_class="stock",
        plan_date=candidate["decision_date"],
        symbol=candidate["symbol"],
        side=side,
        action_id=candidate["action_id"],
        manual_confirmation_required=True,
        authorizes_execution=False,
        broker_submission_enabled=False,
        order_type="limit",
        risk_gate_status="passed",
        limit_price=9.71,
        quantity=100.0,
        estimated_total_fee=5.5,
        estimated_gross_amount=gross,
        estimated_net_cash_impact=cash,
    )

    def signed(**changes):
        raw = {**ticket, **changes}
        return {
            **raw,
            "ticket_candidate_fingerprint": manual_ticket_candidate_fingerprint(raw),
        }

    saved = signed()
    plan = verified_ticket_plan(candidate, saved)
    assert plan and Decimal(plan["gross_amount"]) == 971
    assert Decimal(plan["net_cash_impact"]) == sign * 971 - Decimal("5.5")
    assert saved == signed()
    assert (
        verified_ticket_plan(
            candidate, {**saved, "ticket_candidate_fingerprint": "invalid"}
        )
        is None
    )
    for invalid in (
        signed(estimated_gross_amount=nextafter(gross, inf)),
        signed(estimated_net_cash_impact=nextafter(cash, inf)),
        signed(estimated_net_cash_impact=cash + 0.01),
        signed(estimated_net_cash_impact=str(cash)),
        signed(estimated_gross_amount_decimal="971.01"),
        signed(
            estimated_gross_amount=971.01, estimated_net_cash_impact=sign * 971.01 - 5.5
        ),
    ):
        assert verified_ticket_plan(candidate, invalid) is None


def test_published_exit_preserves_incomplete_buy_screen_without_counting_policy_exclusions(
    monkeypatch,
):
    monkeypatch.setattr(report, "_research_by_date", lambda _db, _dates: {})
    scan = _scan()
    payload = json.loads(scan["payload_json"])
    payload.pop("output_fingerprint")
    for signal in (*payload["selected_signals"], *payload["raw_signals"]):
        signal["direction"] = "sell"
    payload["full_market_truths"] = [
        {
            "strategy_id": "strategy:one",
            "status": "blocked",
            "blockers": ["full_market_evidence_incomplete"],
            "excluded_reason_counts": {
                "market_date_missing": 3,
                "special_treatment_excluded": 2,
                "one_lot_not_feasible_under_local_policy": 70,
            },
        }
    ]
    payload["output_fingerprint"] = "sha256:" + content_fingerprint(payload)
    scan["payload_json"] = json.dumps(payload)
    db = _DB(
        [
            scan,
            _scan(run_id="scan:unrelated"),
            _attempt(),
            _evidence(outcome="manual_order_ticket_candidate", action_ids=[91]),
        ]
    )

    daily = report.get_daily_decision_report(db, "2026-09-24")
    summary = report.list_daily_decision_reports(
        db, as_of=date(2026, 9, 24), limit=1, summary_only=True
    )["reports"][0]
    assert daily["status"] == "formal_candidate"
    assert daily["authoritative_candidate_count"] == 1
    assert (
        summary["buy_screening"]
        == daily["buy_screening"]
        == {
            "market_date": "2026-09-23",
            "strategy_count": 1,
            "status": "incomplete",
            "gaps": [{"strategy_id": "strategy:one", "unresolved": 3}],
        }
    )
    payload["full_market_truths"][0]["status"] = "complete"
    scan["payload_json"] = json.dumps(payload)
    assert report.get_daily_decision_report(db, "2026-09-24")["buy_screening"] is None


def test_current_calendar_gap_preserves_verified_history_without_guessing_sessions():
    page = report.list_daily_decision_reports(
        _DB(), as_of=date(2027, 1, 4), limit=3, summary_only=True
    )
    assert page["status"] == "partial" and page["blockers"]
    assert [r["report_date"] for r in page["reports"]] == [
        "2026-12-31",
        "2026-12-30",
        "2026-12-29",
    ]


def test_ticket_feedback_is_append_only_and_bound_to_plan_and_previous_review(
    published_ticket, monkeypatch
):
    import asyncio
    from types import SimpleNamespace

    from fastapi import HTTPException

    from server.routes.signals import TicketFeedbackInput
    from tests.server.test_signal_journal_routes import _endpoint, _review_request

    db, _, signal_id, _, ticket, seal = published_ticket
    monkeypatch.setattr(
        "server.dependencies.get_app_state", lambda: SimpleNamespace(db=db)
    )
    record = _endpoint("/api/signals/journal/{signal_id}/review", method="POST")

    def current():
        return report.get_daily_decision_report(db, "2026-09-24")["candidates"][0][
            "account_review"
        ]

    def submit(key, target, **kwargs):
        body = _review_request(target["target_fingerprint"], key=key)
        body.ticket_feedback = TicketFeedbackInput(
            report_date="2026-09-24",
            ticket_fingerprint=target["ticket_fingerprint"],
            previous_review_id=target["previous_review_id"],
            **kwargs,
        )
        if kwargs["status"] != "not_executed":
            body.user_decision, body.outcome, body.note = (
                "acted",
                "inconclusive",
                "Manual report",
            )
        return asyncio.run(record(signal_id, body))

    target = current()["feedback_target"]
    fill = dict(status="partial", quantity=100, average_price="21.95", total_fee="5.00")
    for invalid in (
        dict(status="filled"),
        dict(quantity=401),
        dict(quantity=400),
        dict(status="not_executed"),
        dict(average_price="NaN"),
        dict(total_fee="-1"),
    ):
        with pytest.raises(HTTPException) as invalid_request:
            submit("invalid", target, **{**fill, **invalid})
        assert invalid_request.value.status_code == 422
    result = submit("partial", target, **fill)
    assert result["target_binding_valid"] and result["audit_replay"]["valid"]
    assert submit("partial", target, **fill)["reused"]
    assert current()["actual"] == {"status": "no_linked_record"}
    assert current()["feedback"]["quantity"] == 100
    assert current()["feedback"]["total_fee"] == "5.00"
    with pytest.raises(HTTPException) as stale:
        submit("old-tab", target, status="not_executed")
    assert stale.value.status_code == 409
    submit(
        "filled",
        current()["feedback_target"],
        status="filled",
        quantity=400,
        average_price="21.955",
    )
    assert current()["feedback"]["status"] == "filled"
    submit("correction", current()["feedback_target"], status="not_executed")
    assert current()["actual"]["status"] == "confirmed_not_executed"
    assert current()["feedback"]["note"].startswith("No order")
    assert not db.list_orders_sync() and not db.list_fills_sync()
    old = current()["feedback_target"]
    ticket.update(
        quantity=200, estimated_gross_amount=4400, estimated_net_cash_impact=-4405.2
    )
    from server.services.decision.daily_decision_evidence_identity import (
        manual_ticket_candidate_fingerprint,
    )

    ticket["ticket_candidate_fingerprint"] = manual_ticket_candidate_fingerprint(ticket)
    seal()
    assert current()["actual"]["status"] == "review_changed"
    with pytest.raises(HTTPException) as drift:
        submit("changed", old, **fill)
    assert drift.value.status_code == 409


def test_staged_trades_are_only_manual_suggestions_after_publication(published_ticket):
    from account_truth.broker_evidence import BrokerEvidenceRepository
    from account_truth.broker_statement import parse_broker_statement_csv
    from server.services.decision.daily_ticket_review import add_ticket_observations
    from tests.account_truth.test_broker_evidence_repository import (
        ALL_EVENT_TYPES_STATEMENT,
    )

    db, *_ = published_ticket
    header, buy, *_ = ALL_EVENT_TYPES_STATEMENT.splitlines()
    buy = (
        buy.replace("SYN001", "600869")
        .replace("2026-01-05", "2026-09-24")
        .replace("2026-01-06", "2026-09-25")
    )
    rows = [
        buy.replace("09:35", stamp).replace("buy-001", f"buy-{i}")
        for i, stamp in enumerate(("09:35", "09:39", "10:00", "11:00"))
    ]
    repo = BrokerEvidenceRepository(db.path)
    repo.save_preview(
        parse_broker_statement_csv("\n".join([header, *rows])),
        source_name="fixture.csv",
    )
    detail = report.get_daily_decision_report(db, "2026-09-24")
    add_ticket_observations(
        db,
        detail,
        datetime.fromisoformat("2026-09-24T10:30:00+08:00"),
        include_suggestions=True,
    )
    review = detail["candidates"][0]["account_review"]
    assert [m["occurred_at"][11:16] for m in review["broker_suggestions"]] == [
        "09:39",
        "10:00",
    ]
    assert review["actual"]["status"] == "no_linked_record"
    assert "feedback" not in review and not db.list_fills_sync()
