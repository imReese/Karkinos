"""Read-only, per-trading-day history of the persisted decision chain."""

from __future__ import annotations

import json
from collections import Counter
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from server.contracts.content_identity import content_fingerprint
from server.contracts.daily_strategy_artifacts import (
    PROMOTED_STRATEGY_UNIVERSE_SCAN_RUN_TYPE,
)
from server.persistence.database_identity import optional_database_path
from server.projections.buy_screening import buy_screening_summary
from server.services.ai_shadow.ai_shadow_research_daily_artifacts import (
    DailyStrategyArtifactStore,
)
from server.services.decision.daily_decision_background_schedule import next_trading_day
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
    DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE,
    DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
    DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
    MORNING_SUPPLEMENT_SCHEMA,
)
from server.services.decision.daily_decision_evidence_identity import (
    daily_candidate_input_fingerprint,
    daily_candidate_record_fingerprint,
)
from server.services.decision.daily_decision_evidence_values import (
    aware_datetime,
    in_daily_candidate_decision_window,
)
from server.services.decision.daily_execution_review import (
    account_execution_review,
    verified_ticket_plan,
)
from server.services.market.calendar import validate_verified_market_calendar
from server.services.market.hours import get_shanghai_now, is_cn_trading_session

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_RUN_TYPES = (
    DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE,
    DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE,
    DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE,
    PROMOTED_STRATEGY_UNIVERSE_SCAN_RUN_TYPE,
    DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE,
)


def list_daily_decision_reports(
    db: Any,
    *,
    limit: int = 20,
    offset: int = 0,
    as_of: date | None = None,
    summary_only: bool = False,
) -> dict[str, Any]:
    """List verified market sessions, including days without a run."""

    if not 1 <= limit <= 60 or not 0 <= offset <= 500:
        raise ValueError("daily report pagination is outside the supported range")
    today = as_of or datetime.now(_SHANGHAI).date()
    dates: list[str] = []
    calendar_refs: dict[str, str] = {}
    blockers: list[str] = []
    for year in range(today.year, max(today.year - 5, 0), -1):
        days, evidence_ref, errors = _verified_calendar(db, year)
        if errors:
            blockers.extend(errors)
            # A missing current calendar cannot erase last year's verified log.
            # Stop at the first gap once this contiguous historical page begins.
            if year == today.year and year > 1:
                continue
            break
        if evidence_ref is not None:
            calendar_refs[str(year)] = evidence_ref
        dates.extend(
            str(item["date"])
            for item in reversed(days)
            if item.get("is_trading_day") is True
            and str(item.get("date") or "") <= today.isoformat()
        )
        if len(dates) > offset + limit:
            break
    selected = dates[offset : offset + limit]
    research = {} if summary_only else _research_by_date(db, set(selected))
    reports = [
        _daily_report(
            db,
            report_date=run_date,
            calendar_ref=calendar_refs[run_date[:4]],
            research_previews=research.get(run_date, []),
            include_receipts=False,
            summary_only=summary_only,
        )
        for run_date in selected
    ]
    return {
        "schema_version": "karkinos.decision.daily_report_index.v1",
        "status": "complete"
        if not blockers
        else "unavailable"
        if not reports
        else "partial",
        "as_of_date": today.isoformat(),
        "reports": reports,
        "limit": limit,
        "offset": offset,
        "has_more": len(dates) > offset + limit,
        "calendar_evidence_refs": list(calendar_refs.values()),
        "blockers": list(dict.fromkeys(blockers)),
        "read_only": True,
        "authorizes_execution": False,
    }


def get_daily_decision_report(
    db: Any,
    report_date: str,
    *,
    blocked_limit: int | None = None,
    blocked_offset: int = 0,
    formal_only: bool = False,
) -> dict[str, Any]:
    """Read one date from its exact persisted runs, never from current /today."""

    if (
        blocked_offset < 0
        or (blocked_limit is None and blocked_offset)
        or (blocked_limit is not None and not 1 <= blocked_limit <= 100)
    ):
        raise ValueError("blocked signal pagination is outside the supported range")
    try:
        parsed = date.fromisoformat(report_date)
    except ValueError as exc:
        raise ValueError("daily report date must be ISO format") from exc
    if parsed.isoformat() != report_date:
        raise ValueError("daily report date must be ISO format")
    if parsed > datetime.now(_SHANGHAI).date():
        raise ValueError("future daily report is unavailable")
    days, evidence_ref, blockers = _verified_calendar(db, parsed.year)
    if blockers:
        raise LookupError(
            "verified market calendar unavailable: " + ", ".join(blockers)
        )
    if not any(
        item.get("date") == report_date and item.get("is_trading_day") is True
        for item in days
    ):
        raise ValueError("date is not a verified trading day")
    research = {} if formal_only else _research_by_date(db, {report_date})
    return _daily_report(
        db,
        report_date=report_date,
        calendar_ref=str(evidence_ref),
        research_previews=research.get(report_date, []),
        include_receipts=True,
        formal_only=formal_only,
        blocked_limit=blocked_limit,
        blocked_offset=blocked_offset,
    )


def ticket_publication(report: dict[str, Any]) -> datetime | None:
    """Require an unambiguous completed attempt before observing later prices."""
    attempts = report["attempts"]
    if report["status"] != "formal_candidate" or len(attempts) != 1:
        return None
    attempt = attempts[0]
    start = aware_datetime(attempt.get("started_at"))
    end = aware_datetime(attempt.get("finished_at"))
    if (
        start is None
        or end is None
        or end < start
        or not in_daily_candidate_decision_window(
            start, plan_date=report["report_date"]
        )
        or end.astimezone(_SHANGHAI).date().isoformat() != report["report_date"]
    ):
        return None
    return end


def tracked_ticket_symbols(db: Any, now: datetime) -> set[str]:
    """Rebuild today's temporary stock scope after restart, without reading account activity."""
    local = get_shanghai_now(now)
    day = local.date().isoformat()
    if not is_cn_trading_session(local):
        return set()
    days, ref, errors = _verified_calendar(db, local.year)
    if (
        errors
        or not ref
        or not any(
            row.get("date") == day and row.get("is_trading_day") is True for row in days
        )
    ):
        return set()
    report = _daily_report(
        db,
        report_date=day,
        calendar_ref=ref,
        research_previews=[],
        include_receipts=False,
        formal_only=True,
    )
    published = ticket_publication(report)
    if not published or local < published:
        return set()
    return {
        item["symbol"]
        for item in report["candidates"]
        if item.get("plan")
        and item["symbol"].isascii()
        and item["symbol"].isdigit()
        and len(item["symbol"]) == 6
    }


def _verified_calendar(
    db: Any, year: int
) -> tuple[list[dict[str, Any]], str | None, list[str]]:
    reader = getattr(db, "get_market_calendar_snapshot_sync", None)
    row = reader(exchange="SSE", year=year) if callable(reader) else None
    validation = validate_verified_market_calendar(row)
    if row is None or not validation.verified:
        return [], None, [f"{year}:{item}" for item in validation.blockers]
    raw_days = row.get("days", row.get("days_json"))
    days = raw_days if isinstance(raw_days, list) else json.loads(str(raw_days))
    return (
        [item for item in days if isinstance(item, dict)],
        validation.evidence_ref,
        [],
    )


def _daily_report(
    db: Any,
    *,
    report_date: str,
    calendar_ref: str,
    research_previews: list[dict[str, Any]],
    include_receipts: bool,
    summary_only: bool = False,
    formal_only: bool = False,
    blocked_limit: int | None = None,
    blocked_offset: int = 0,
) -> dict[str, Any]:
    reader = getattr(db, "list_automation_runs_sync", None)
    if not callable(reader):
        raise LookupError("automation run reader unavailable")
    rows = {
        run_type: sorted(
            reader(run_type=run_type, run_date=report_date, limit=-1, offset=0),
            key=lambda item: (
                str(item.get("started_at") or ""),
                str(item.get("created_at") or ""),
                str(item.get("run_id") or ""),
            ),
        )
        for run_type in _RUN_TYPES
    }
    preparations = [
        _preparation_summary(row)
        for row in rows[DAILY_CANDIDATE_PREPARATION_CHECK_RUN_TYPE]
    ]
    attempts = [
        _attempt_summary(row)
        for row in rows[DAILY_CANDIDATE_BACKGROUND_ATTEMPT_RUN_TYPE]
    ]
    evidence = [
        _evidence_summary(row)
        for row in rows[DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE]
    ]
    scans = [
        _scan_summary(
            row,
            include_receipts=include_receipts,
            include_blocked=not (summary_only or formal_only),
        )
        for row in rows[PROMOTED_STRATEGY_UNIVERSE_SCAN_RUN_TYPE]
    ]
    completed_attempts = [item for item in attempts if item["status"] == "completed"]
    linked_evidence = [
        item
        for item in evidence
        if item["integrity_valid"]
        and any(
            attempt.get("source_ref") == item["run_id"]
            and attempt.get("result_run_id") == item["run_id"]
            and attempt.get("result_plan_date") in {None, report_date}
            and attempt.get("decision_outcome") == item["decision_outcome"]
            and attempt.get("scan_run_id") in {None, item["scan_run_id"]}
            for attempt in completed_attempts
        )
    ]
    linked_scans = {
        run["run_id"]: run["scan_run_id"]
        for run in linked_evidence
        if run["status"] == "paper_shadow_completed"
        and run["decision_outcome"] == "manual_order_ticket_candidate"
        and run["production_gate_status"] == "pass"
        and run["scan_run_id"]
    }
    tickets: dict[tuple[int, str], list[dict[str, Any]]] = {}
    for row in rows[DAILY_DECISION_EVIDENCE_AUTOMATION_RUN_TYPE]:
        scan_id = linked_scans.get(row.get("run_id"))
        if not scan_id:
            continue
        raw_tickets = _payload(row).get("manual_order_ticket_candidates")
        if not isinstance(raw_tickets, list):
            continue
        for ticket in raw_tickets:
            if isinstance(ticket, dict) and str(ticket.get("action_id", "")).isdigit():
                key = (int(ticket["action_id"]), str(scan_id))
                tickets.setdefault(key, []).append(ticket)
    candidates = [
        {
            **candidate,
            "report_authoritative": (candidate["action_id"], candidate["scan_run_id"])
            in tickets,
        }
        for scan in scans
        if scan["integrity_valid"] and scan["status"] in {"completed", "blocked"}
        for candidate in scan["candidates"]
    ]
    if formal_only:
        candidates = [item for item in candidates if item["report_authoritative"]]
    if include_receipts or formal_only:
        published = (
            aware_datetime(completed_attempts[0]["finished_at"])
            if len(completed_attempts) == 1
            else None
        )
        for candidate in candidates:
            if candidate["report_authoritative"]:
                matches = tickets[(candidate["action_id"], candidate["scan_run_id"])]
                if len(matches) == 1:
                    if include_receipts:
                        candidate["account_review"] = account_execution_review(
                            db, candidate, matches[0], published=published
                        )
                    else:
                        candidate["plan"] = verified_ticket_plan(candidate, matches[0])
    blocked_signals = [item for scan in scans for item in scan["blocked_signals"]]
    authoritative_candidate_count = sum(
        item["report_authoritative"] for item in candidates
    )
    completed_scans = [
        scan
        for scan in scans
        if scan["integrity_valid"]
        and scan["status"] in {"completed", "completed_no_signal"}
    ]
    verified_no_signal = any(
        run["status"] == "no_candidates"
        and run["decision_outcome"] == "no_action"
        and run["production_gate_status"] == "pass"
        and bool(run["scan_run_id"])
        and any(
            scan["status"] == "completed_no_signal"
            and scan["normal_no_signal"] is True
            and scan["raw_signal_count"] == 0
            and scan["selected_signal_count"] == 0
            and scan["action_count"] == 0
            and not scan["account_blocked_buys"]
            and scan["run_id"] == run["scan_run_id"]
            for scan in completed_scans
        )
        for run in linked_evidence
    )
    failed = any(
        item["status"] in {"failed_closed", "interrupted_fail_closed"}
        for item in attempts
    )
    if failed:
        status = "failed"
    elif authoritative_candidate_count:
        status = "formal_candidate"
    elif completed_attempts and linked_evidence:
        status = "completed_no_signal" if verified_no_signal else "blocked"
    elif attempts or evidence:
        status = "blocked"
    else:
        status = "missing_run"
    reasons = [
        reason
        for item in [*preparations, *attempts, *evidence, *scans]
        for reason in item.get("reason_codes", [])
    ]
    reasons.extend(
        str(reason)
        for item in research_previews
        for reason in item.get("reason_codes", [])
    )
    if not attempts and scans:
        reasons.append("promoted_scan_without_daily_attempt")
    if completed_attempts and not linked_evidence:
        reasons.append("completed_attempt_final_evidence_unbound")
    formal_candidates = [
        item for item in candidates if item.get("action_id") is not None
    ]
    if formal_candidates and not authoritative_candidate_count:
        reasons.append("formal_signals_without_authoritative_daily_ticket")
    if any(
        item["integrity_valid"]
        and item["status"] in {"paper_shadow_completed", "no_candidates"}
        and not item["scan_run_id"]
        for item in linked_evidence
    ):
        reasons.append("final_scan_linkage_missing")
    if any(
        attempt.get("scan_run_id")
        and attempt.get("result_run_id") == item["run_id"]
        and attempt["scan_run_id"] != item["scan_run_id"]
        for attempt in completed_attempts
        for item in evidence
    ):
        reasons.append("daily_attempt_scan_link_conflicting")
    blocked_counts = Counter(
        item["reason"] for scan in scans for item in scan["account_blocked_buys"]
    )
    # Never use the latest unrelated scan to describe an earlier publication.
    bound_ids = {item["scan_run_id"] for item in linked_evidence if item["scan_run_id"]}
    bound = [scan for scan in scans if scan["run_id"] in bound_ids]
    screening = (
        bound[0]["buy_screening"] if len(bound) == 1 and len(bound_ids) == 1 else None
    )
    if summary_only:
        return {
            "buy_screening": screening,
            "report_date": report_date,
            "status": status,
            "authoritative_candidate_count": authoritative_candidate_count,
            "blocked_signal_count": sum(blocked_counts.values()),
            "has_supplement": bool(rows[DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE]),
            "reason_codes": list(dict.fromkeys(reasons))[:5],
            "finished_at": attempts[-1].get("finished_at") if attempts else None,
        }
    if blocked_limit is not None:
        blocked_signals = blocked_signals[
            blocked_offset : blocked_offset + blocked_limit
        ]
        for scan in scans:
            scan["account_blocked_buys"] = [
                {key: item[key] for key in ("symbol", "board", "strategy_id", "reason")}
                for item in blocked_signals
                if item["scan_run_id"] == scan["run_id"]
            ]
    reasons.extend(
        f"account_buy_blocked:{item['symbol']}:{item['reason']}"
        for scan in scans
        if not formal_only
        for item in scan["account_blocked_buys"]
    )
    return {
        "schema_version": "karkinos.decision.daily_report.v1",
        "report_date": report_date,
        "buy_screening": screening,
        "status": status,
        "calendar_evidence_ref": calendar_ref,
        "preparations": preparations,
        "attempts": attempts,
        "morning_supplements": [
            _morning_supplement_summary(row)
            for row in rows[DAILY_CANDIDATE_MORNING_SUPPLEMENT_RUN_TYPE]
        ],
        "daily_evidence_runs": evidence,
        "scans": [
            {
                key: value
                for key, value in scan.items()
                if key not in {"candidates", "blocked_signals"}
            }
            for scan in scans
        ],
        "candidates": candidates,
        "blocked_signals": blocked_signals,
        "blocked_signal_count": sum(blocked_counts.values()),
        "blocked_reason_counts": dict(blocked_counts),
        "blocked_signal_offset": blocked_offset,
        "research_previews": research_previews,
        "research_history_status": (
            "unavailable"
            if any(item.get("status") == "unavailable" for item in research_previews)
            else "complete"
        ),
        "authoritative_candidate_count": authoritative_candidate_count,
        "reason_codes": list(dict.fromkeys(reasons)),
        "read_only": True,
        "authorizes_execution": False,
    }


def _payload(row: dict[str, Any]) -> dict[str, Any]:
    try:
        value = json.loads(str(row.get("payload_json") or "{}"))
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _morning_supplement_summary(row: dict[str, Any]) -> dict[str, Any]:
    payload = _payload(row)
    expected = payload.pop("evidence_fingerprint", None)
    signals = payload.get("selected_signals", [])
    blockers = payload.get("blockers", [])
    raw_count = payload.get("raw_signal_count", 0)
    valid = (
        payload.get("schema_version") == MORNING_SUPPLEMENT_SCHEMA
        and payload.get("run_date") == row.get("run_date")
        and payload.get("status") == row.get("status")
        and payload.get("preview_only") is True
        and payload.get("authorizes_execution") is False
        and payload.get("qualifies_reviewed_early_window") is False
        and payload.get("creates_action_tasks") is False
        and payload.get("risk_evaluation_performed") is False
        and row.get("status")
        in {"completed_preview", "completed_no_candidate", "blocked", "interrupted"}
        and isinstance(signals, list)
        and all(
            isinstance(item, dict)
            and isinstance(item.get("symbol"), str)
            and item.get("direction") in {"buy", "sell"}
            and isinstance(item.get("quote_timestamp"), str)
            for item in signals
        )
        and isinstance(blockers, list)
        and all(isinstance(item, str) for item in blockers)
        and type(raw_count) is int
        and raw_count >= 0
        and isinstance(expected, str)
        and expected == content_fingerprint(payload)
    )
    return {
        **_run_identity(row),
        "status": row.get("status")
        if valid or row.get("status") == "claimed"
        else "unavailable",
        "preview_only": True,
        "authorizes_execution": False,
        "qualifies_reviewed_early_window": False,
        "raw_signal_count": raw_count if valid else 0,
        "selected_signals": signals
        if valid and row.get("status") == "completed_preview"
        else [],
        "blockers": blockers if valid else [],
        **(
            {"selection_change": payload["selection_change"]}
            if valid and isinstance(payload.get("selection_change"), dict)
            else {}
        ),
        "quote_fetch_run_id": payload.get("quote_fetch_run_id") if valid else None,
    }


def _run_identity(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "run_id": str(row.get("run_id") or ""),
        "status": str(row.get("status") or ""),
        "started_at": row.get("started_at"),
        "finished_at": row.get("finished_at"),
        "source_ref": row.get("source_ref"),
    }


def _preparation_summary(row: dict[str, Any]) -> dict[str, Any]:
    payload = _payload(row)
    preparation = payload.get("preparation")
    preparation = preparation if isinstance(preparation, dict) else {}
    return {
        **_run_identity(row),
        "reason_codes": [str(item) for item in preparation.get("blockers") or []],
        "error_type": payload.get("error_type"),
    }


def _attempt_summary(row: dict[str, Any]) -> dict[str, Any]:
    payload = _payload(row)
    failure_code = payload.get("failure_code") or payload.get("error_type")
    notification = payload.get("notification")
    delivery = notification.get("status") if isinstance(notification, dict) else None
    return {
        **_run_identity(row),
        # Older "sent" values include console writes. Do not infer a channel.
        "notification_status": delivery
        if delivery
        in (
            "console_only",
            "provider_accepted",
            "not_configured",
            "failed",
            "skipped_duplicate_evidence",
            "notifier_unavailable",
        )
        else "unverified",
        "decision_outcome": payload.get("decision_outcome"),
        "result_run_id": payload.get("result_run_id"),
        "result_plan_date": payload.get("result_plan_date"),
        "scan_run_id": payload.get("promoted_strategy_scan_run_id"),
        "failure_stage": payload.get("failure_stage"),
        "failure_code": failure_code,
        "error_type": payload.get("error_type"),
        "evidence_refs": [str(item) for item in payload.get("evidence_refs") or []],
        "attempt_count": payload.get("attempt_count"),
        "reason_codes": [
            *([str(failure_code)] if failure_code else []),
            *[str(item) for item in payload.get("no_action_reasons") or []],
        ],
    }


def _evidence_summary(row: dict[str, Any]) -> dict[str, Any]:
    payload = _payload(row)
    gate = payload.get("production_gate")
    gate = gate if isinstance(gate, dict) else {}
    expected = payload.get("production_record_fingerprint")
    integrity_valid = (
        bool(expected)
        and expected == daily_candidate_record_fingerprint(payload)
        and payload.get("input_fingerprint")
        == daily_candidate_input_fingerprint(payload)
    )
    tickets = payload.get("manual_order_ticket_candidates")
    tickets = tickets if isinstance(tickets, list) else []
    input_snapshot = payload.get("input_snapshot")
    input_snapshot = input_snapshot if isinstance(input_snapshot, dict) else {}
    if input_snapshot.get("plan_date") not in {None, row.get("run_date")}:
        integrity_valid = False
    scan_run_id = input_snapshot.get("promoted_strategy_scan_run_id")
    top_level_scan_run_id = payload.get("promoted_strategy_scan_run_id")
    if top_level_scan_run_id and top_level_scan_run_id != scan_run_id:
        integrity_valid = False
    return {
        **_run_identity(row),
        "integrity_valid": integrity_valid,
        "input_fingerprint": payload.get("input_fingerprint"),
        "production_record_fingerprint": expected,
        "scan_run_id": scan_run_id,
        "decision_outcome": payload.get("decision_outcome"),
        "production_gate_status": gate.get("status"),
        "candidate_count": payload.get("candidate_count"),
        "ticket_action_ids": [
            int(item["action_id"])
            for item in tickets
            if isinstance(item, dict) and str(item.get("action_id") or "").isdigit()
        ],
        "reason_codes": [
            *([] if integrity_valid else ["daily_evidence_fingerprint_invalid"]),
            *[str(item) for item in gate.get("blockers") or []],
            *[str(item) for item in payload.get("no_action_reasons") or []],
        ],
    }


def _scan_summary(
    row: dict[str, Any], *, include_receipts: bool, include_blocked: bool = True
) -> dict[str, Any]:
    payload = _payload(row)
    expected = payload.get("output_fingerprint")
    core = {key: value for key, value in payload.items() if key != "output_fingerprint"}
    integrity_valid = (
        expected == "sha256:" + content_fingerprint(core)
        and payload.get("status") == row.get("status")
        and payload.get("decision_date") in {None, row.get("run_date")}
    )
    actions = payload.get("action_tasks")
    actions = actions if isinstance(actions, list) else []
    selected = payload.get("selected_signals")
    selected = selected if isinstance(selected, list) else []
    raw_signals = payload.get("raw_signals")
    raw_signals = raw_signals if isinstance(raw_signals, list) else []
    account_blocked_buys = [
        {
            "symbol": str(item.get("symbol") or ""),
            "strategy_id": str(item.get("strategy_id") or ""),
            "board": str(item.get("board") or ""),
            "reason": str(item.get("reason") or ""),
        }
        for item in payload.get("account_blocked_buys") or []
        if isinstance(item, dict)
    ]
    blocked_signals: list[dict[str, Any]] = []
    # A duplicate match is ambiguous even if the two rows have equal prices.
    by_identity: dict[tuple[str, str], tuple[int, dict[str, Any]] | None] = {}
    if include_blocked and account_blocked_buys:
        for index, raw in enumerate(raw_signals):
            if not isinstance(raw, dict) or raw.get("direction") != "buy":
                continue
            if not isinstance(raw.get("strategy_id"), str) or not isinstance(
                raw.get("symbol"), str
            ):
                continue
            key = (raw["strategy_id"], raw["symbol"])
            by_identity[key] = None if key in by_identity else (index, raw)
    for blocked in account_blocked_buys if include_blocked else ():
        match = by_identity.get((blocked["strategy_id"], blocked["symbol"]))
        raw_index, frozen = match if match is not None else (None, {})
        blocked_signals.append(
            {
                "kind": "account_blocked_signal",
                "direction": "buy",
                "decision_date": str(row.get("run_date") or ""),
                "symbol": blocked["symbol"],
                "strategy_id": blocked["strategy_id"],
                "board": blocked["board"],
                "reason": blocked["reason"],
                "scan_run_id": str(row.get("run_id") or ""),
                "source_ref": (
                    f"{row.get('run_id')}:raw_signal:{raw_index}"
                    if raw_index is not None
                    else None
                ),
                "frozen_price": frozen.get("frozen_close"),
                "frozen_market_date": frozen.get("frozen_market_date"),
                "source_bound": raw_index is not None and integrity_valid,
                "report_authoritative": False,
            }
        )
    candidates: list[dict[str, Any]] = []
    raw_action_tasks = payload.get("action_tasks")
    if payload.get("status") == "blocked":
        if not isinstance(raw_action_tasks, list) or len(raw_action_tasks) != 0:
            integrity_valid = False
        for index, signal in enumerate(selected):
            if not isinstance(signal, dict):
                continue
            signal_id = signal.get("signal_id")
            candidates.append(
                {
                    "kind": "formal_signal",
                    "decision_date": str(row.get("run_date") or ""),
                    "frozen_market_date": signal.get("frozen_market_date"),
                    "symbol": str(signal.get("symbol") or ""),
                    "display_name": signal.get("display_name") or signal.get("name"),
                    "name": signal.get("name") or signal.get("display_name"),
                    "direction": str(signal.get("direction") or ""),
                    "strategy_id": str(signal.get("strategy_id") or ""),
                    "scan_run_id": str(row.get("run_id") or ""),
                    "signal_id": signal_id if isinstance(signal_id, int) else index,
                    "action_id": None,
                    "source_ref": (
                        f"{row.get('run_id')}:signal:{signal_id if isinstance(signal_id, int) else index}"
                    ),
                    "frozen_price": signal.get("frozen_close"),
                    "allocation_quantity": signal.get("allocation_quantity"),
                    "target_weight": signal.get("target_weight"),
                }
            )
        if (
            len(candidates) != len(selected)
            or payload.get("selected_signal_count") != len(selected)
            or (
                "raw_signals" in payload
                and payload.get("raw_signal_count") != len(raw_signals)
            )
        ):
            integrity_valid = False
    else:
        for signal, action in zip(selected, actions, strict=False):
            if not isinstance(signal, dict) or not isinstance(action, dict):
                continue
            signal_id = action.get("source_signal_id")
            action_id = action.get("action_id")
            if not isinstance(signal_id, int) or not isinstance(action_id, int):
                continue
            candidates.append(
                {
                    "kind": "formal_signal",
                    "decision_date": str(row.get("run_date") or ""),
                    "frozen_market_date": signal.get("frozen_market_date"),
                    "symbol": str(signal.get("symbol") or ""),
                    "display_name": signal.get("display_name") or signal.get("name"),
                    "name": signal.get("name") or signal.get("display_name"),
                    "direction": str(signal.get("direction") or ""),
                    "strategy_id": str(signal.get("strategy_id") or ""),
                    "scan_run_id": str(row.get("run_id") or ""),
                    "signal_id": signal_id,
                    "action_id": action_id,
                    "source_ref": f"{row.get('run_id')}:signal:{signal_id}",
                    "frozen_price": signal.get("frozen_close"),
                    "allocation_quantity": signal.get("allocation_quantity"),
                    "target_weight": signal.get("target_weight"),
                }
            )
        if (
            len(candidates) != len(selected)
            or len(actions) != len(selected)
            or payload.get("selected_signal_count") != len(selected)
            or (
                "raw_signals" in payload
                and payload.get("raw_signal_count") != len(raw_signals)
            )
        ):
            integrity_valid = False
    if not integrity_valid:
        for signal_row in blocked_signals:
            signal_row["source_bound"] = False
    return {
        **_run_identity(row),
        "integrity_valid": integrity_valid,
        "valuation_snapshot_id": (payload.get("portfolio_binding") or {}).get(
            "valuation_snapshot_id"
        )
        if isinstance(payload.get("portfolio_binding"), dict)
        else None,
        "market_date": payload.get("market_date"),
        **(
            {
                "receipt_fingerprints": [
                    str(item) for item in payload.get("receipt_fingerprints") or []
                ]
            }
            if include_receipts
            else {}
        ),
        "input_fingerprint": payload.get("input_fingerprint"),
        "output_fingerprint": expected,
        **(
            {"selection_change": payload["selection_change"]}
            if integrity_valid and isinstance(payload.get("selection_change"), dict)
            else {}
        ),
        "selected_signal_count": payload.get("selected_signal_count"),
        "raw_signal_count": payload.get("raw_signal_count"),
        "buy_screening": buy_screening_summary(payload) if integrity_valid else None,
        "normal_no_signal": payload.get("normal_no_signal") is True,
        "account_blocked_buys": account_blocked_buys,
        "blocked_signals": blocked_signals,
        "action_count": len(actions),
        "candidates": candidates,
        "reason_codes": [
            *([] if integrity_valid else ["promoted_scan_integrity_invalid"]),
            *[str(item) for item in payload.get("blockers") or []],
        ],
    }


def _research_by_date(
    db: Any, report_dates: set[str]
) -> dict[str, list[dict[str, Any]]]:
    path = optional_database_path(db)
    if not report_dates:
        return {}
    if path is None:
        return _unavailable_research(report_dates)
    store = DailyStrategyArtifactStore(path, path.parent / "strategy-research-backups")
    try:
        selections = store.list_selections(limit=-1)
    except Exception:
        return _unavailable_research(report_dates)
    result: dict[str, list[dict[str, Any]]] = {}
    for selection in selections:
        market_date = str(selection.get("market_date") or "")
        if market_date not in report_dates:
            continue
        run_id = str(selection.get("run_id") or "")
        try:
            verified = store.load_verified_research_artifacts(run_id=run_id)
        except Exception:
            result.setdefault(market_date, []).append(
                {
                    "run_id": run_id,
                    "selection_id": selection.get("selection_id"),
                    "status": "unavailable",
                    "reason_codes": ["research_artifact_integrity_unavailable"],
                    "operations": [],
                    "research_only": True,
                }
            )
            continue
        frozen = verified["selection"]
        recommendation = frozen.get("research_recommendation")
        recommendation = recommendation if isinstance(recommendation, dict) else {}
        preview = recommendation.get("research_operation_preview")
        preview = preview if isinstance(preview, dict) else {}
        target_market_date = _next_verified_session(db, market_date)
        operations = [
            {
                "kind": "research_preview",
                "market_date": market_date,
                "target_market_date": target_market_date,
                "signal_date": item.get("signal_date"),
                "symbol": item.get("symbol"),
                "operation": item.get("operation"),
                "source_ref": f"{frozen.get('selection_id')}:operation:{index}",
                "selection_id": frozen.get("selection_id"),
                "run_id": run_id,
                "dataset_snapshot_id": preview.get("dataset_snapshot_id"),
                "formula_fingerprint": preview.get("formula_fingerprint"),
                "frozen_price": None,
                "research_only": True,
                "report_authoritative": False,
            }
            for index, item in enumerate(preview.get("operations") or [])
            if isinstance(item, dict)
        ]
        result.setdefault(market_date, []).append(
            {
                "run_id": run_id,
                "selection_id": frozen.get("selection_id"),
                "status": frozen.get("status"),
                "normalized_research_status": recommendation.get("status"),
                "selection_fingerprint": frozen.get("selection_fingerprint"),
                "research_winner_candidate_id": recommendation.get(
                    "research_winner_candidate_id"
                ),
                "dataset_snapshot_id": preview.get("dataset_snapshot_id"),
                "formula_fingerprint": preview.get("formula_fingerprint"),
                "operations": operations,
                "reason_codes": list(frozen.get("blockers") or []),
                "research_only": True,
            }
        )
    return result


def _next_verified_session(db: Any, market_date: str) -> str | None:
    try:
        year = date.fromisoformat(market_date).year
    except ValueError:
        return None
    for candidate_year in (year, year + 1):
        days, _, blockers = _verified_calendar(db, candidate_year)
        if blockers:
            return None
        candidate = next_trading_day(
            days=days, run_date=market_date, include_current_date=False
        )
        if candidate:
            return candidate
    return None


def _unavailable_research(
    report_dates: set[str],
) -> dict[str, list[dict[str, Any]]]:
    return {
        day: [
            {
                "run_id": None,
                "selection_id": None,
                "status": "unavailable",
                "reason_codes": ["research_artifact_store_unavailable"],
                "operations": [],
                "research_only": True,
            }
        ]
        for day in report_dates
    }


__all__ = [
    "get_daily_decision_report",
    "list_daily_decision_reports",
    "ticket_publication",
    "tracked_ticket_symbols",
]
