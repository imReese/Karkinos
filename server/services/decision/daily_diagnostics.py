"""Read the independent daily operating signals for the overview."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from datetime import date, datetime, timezone
from typing import Any

from data.dataset.catalog import DatasetCatalog
from data.market_daily_store import latest_stock_receipt_status, stock_receipt_ranges
from server.persistence.ai_shadow_research_worker_jobs import (
    AiShadowResearchWorkerJobStore,
)
from server.persistence.market_daily_call_budget import (
    market_daily_provider_call_budget_status,
)
from server.projections.system_readiness import build_system_readiness
from server.services.account.account_truth_evidence_readiness import (
    build_account_truth_evidence_readiness,
)
from server.services.ai_shadow.ai_shadow_research_worker_status import (
    build_ai_shadow_research_worker_status,
)
from server.services.decision.daily_decision_background_schedule import (
    project_daily_candidate_background_schedule,
)
from server.services.decision.daily_decision_evidence_contracts import SHANGHAI_TZ
from server.services.decision.daily_decision_evidence_values import object_dict
from server.services.decision.daily_decision_morning_supplement import (
    project_morning_supplement_schedule,
)
from server.services.decision.daily_decision_rehearsal import latest_rehearsal
from server.services.decision.daily_decision_report import list_daily_decision_reports
from server.services.market.market_universe_runs import (
    MARKET_UNIVERSE_AUTOMATION_RUN_TYPE,
)

logger = logging.getLogger(__name__)


def _read(name: str, reader: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return reader()
    except Exception:
        # One unavailable source must not hide unrelated operating evidence.
        logger.warning("Daily diagnostic unavailable: %s", name, exc_info=True)
        return {"status": "unavailable"}


def _session_status(data, expected, recovery):
    """Project the closed session independently of the history and source states."""
    session = object_dict(data.get("session_status"))
    failure = object_dict(data.get("error")).get("message")
    if not session and failure == "baostock_login_rejected":
        session = {"primary": "login_rejected"}
    public_status: dict[str, Any] = {
        key: session[key]
        for key in (
            "primary",
            "code",
            "retry_at",
            "cooling_down",
            "market_unresolved_count",
            "market_unresolved_symbols",
            "unresolved_count",
            "unresolved_symbols",
            "exchange_failures",
            "exchange_resolved_count",
        )
        if key in session
    }
    if comparison := object_dict(session.get("eastmoney")):
        public_status["eastmoney"] = {
            k: v
            for k, v in comparison.items()
            if k
            in {
                "status",
                "listed_count",
                "overlap_count",
                "confirmed_count",
                "closing_confirmed_count",
                "conflicts",
            }
        }
    if not session:
        return {}
    missing = session.get("market_unresolved_count", session.get("unresolved_count"))
    if not expected or not data.get("trade_date") or data.get("error"):
        verification = "unavailable"
    elif data["trade_date"] != expected:
        verification = "stale"
    elif type(missing) is not int or missing < 0:
        verification = "unavailable"
    elif missing or object_dict(session.get("eastmoney")).get("status") == "conflict":
        verification = "degraded"
    else:
        verification = "ready"
    public_status["verification"] = verification
    if recovery:
        public_status["last_recovery"] = recovery
    return public_status


def _research_ranges(root, observed):
    """One widest declared basket per ending year. Never sum overlapping datasets."""
    catalog = DatasetCatalog(root)
    if not catalog.path.exists():
        return {"status": "missing", "ranges": []}
    widest = {}
    for item in catalog.list_daily_bar_datasets(cutoff_lte=observed):
        if item.registered_at > observed:
            continue
        year = item.end_date.year
        if year not in widest or widest[year].instrument_count < item.instrument_count:
            widest[year] = item
    return {
        "status": "available",
        "ranges": [
            {
                "first_day": entry.start_date.isoformat(),
                "last_day": entry.end_date.isoformat(),
                "instruments": entry.instrument_count,
                "dataset_id": entry.ref.dataset_id,
            }
            for _, entry in sorted(widest.items(), reverse=True)
        ],
    }


def _coverage(db, expected):
    runs = db.list_automation_runs_sync(
        run_type=MARKET_UNIVERSE_AUTOMATION_RUN_TYPE, limit=30
    )
    if not runs:
        return {"status": "missing"}
    latest = runs[0]
    data = json.loads(latest["payload_json"])
    stats: dict[str, Any] = {}
    measured_at = None
    recovery = None
    # Do not present an older provider response as the latest attempt. A
    # recovered snapshot can still explain a later, local-only verification.
    snapshot = data.get("market_universe_snapshot_id")
    for row in runs:
        try:
            candidate = object_dict(json.loads(row["payload_json"]))
        except (ValueError, TypeError):
            continue
        if any(
            candidate.get(field) != data.get(field)
            for field in (
                "trade_date",
                "security_master_provider",
                "daily_bar_provider",
            )
        ):
            continue
        if (
            not stats
            and candidate.get("full_market_uncovered_symbol_session_count") is not None
        ):
            stats = candidate
            measured_at = row.get("finished_at")
        if (
            recovery is None
            and snapshot
            and candidate.get("market_universe_snapshot_id") == snapshot
        ):
            resolved = object_dict(candidate.get("session_status")).get(
                "exchange_resolved_count"
            )
            if type(resolved) is int and resolved > 0:
                recovery = {"resolved": resolved, "as_of": row.get("finished_at")}
        if stats and (not snapshot or recovery):
            break
    public_status = _session_status(data, expected, recovery)
    history = object_dict(data.get("history_recovery"))
    complete = (
        latest["status"] == "completed"
        and data.get("full_market_history_frozen") is True
    )
    return {
        "status": (
            "ready" if expected and data.get("trade_date") == expected else "stale"
        )
        if complete
        else "blocked",
        "trade_date": data.get("trade_date"),
        "as_of": latest.get("finished_at"),
        "last_success_at": next(
            (r["finished_at"] for r in runs if r["status"] == "completed"), None
        ),
        "reason": next(iter(data.get("blockers") or []), None),
        "measured_at": measured_at,
        "provider": stats.get("daily_bar_provider"),
        "coverage_start": stats.get("verified_history_start_date"),
        "uncovered": stats.get("full_market_uncovered_symbol_session_count"),
        "exchanges": stats.get("uncovered_symbol_sessions_by_exchange") or {},
        "halted": stats.get("verified_halt_session_count"),
        "archived_halts": stats.get("archived_halt_count"),
        "exchange_halts": stats.get("exchange_halt_count"),
        "no_transactions": stats.get("no_transaction_count"),
        "conflicts": stats.get("trading_status_conflict_count"),
        "missing_bars": stats.get("missing_bar_count"),
        "unverified": stats.get("unverified_session_count"),
        "latest_uncovered": stats.get("latest_session_uncovered"),
        "missing_exchanges": stats.get("missing_exchanges", []),
        "session_status": public_status,
        "recovery": {
            **{
                k: history[k]
                for k in ("attempted", "recovered_rows", "retry_at", "cooling_down")
                if k in history
            },
            "awaiting_status_days": len(object_dict(history.get("awaiting_status"))),
        },
    }


def _new_forward_window(db, now: datetime) -> dict[str, Any]:
    """Capacity warning for a new run only. Never certify sessions or change a grant."""
    from server.contracts.research_observation_automation import (
        read_simulation_validation_policy,
    )

    saved = db.get_automation_policy_sync("ai_shadow_research") or {}
    if not (saved.get("simulation_validation") or {}).get("enabled"):
        return {"status": "disabled"}
    policy = read_simulation_validation_policy(db, now=now)["statistical_policy"]
    from server.services.research.forward_window import (
        forward_window,
        next_start,
        required_sessions,
    )

    return forward_window(
        db,
        start=next_start(now),
        checkpoint=date.fromisoformat(policy["decision_checkpoint"]),
        minimum=required_sessions(policy),
    )


def _research(db, today):
    from server.contracts.ai_shadow_research_automation import (
        SHADOW_RESEARCH_POLICY_ID,
        ShadowResearchPolicy,
    )

    saved = db.get_automation_policy_sync(SHADOW_RESEARCH_POLICY_ID)
    if saved and ShadowResearchPolicy.from_mapping(saved).simulation_revoked:
        return {"status": "disabled", "reason": "simulation_policy_disabled"}
    jobs = build_ai_shadow_research_worker_status(
        AiShadowResearchWorkerJobStore(db.path)
    )["jobs"]
    # The next night may already be queued when today's window closes.
    current = next((job for job in jobs if job["run_date"] == today), None)
    pending = next((job for job in jobs if job["status"] == "pending"), None)
    job = (
        current
        or next((row for row in jobs if row["status"] == "leased"), None)
        or pending
    )
    if not job:
        return {"status": "missing"}
    result = job.get("last_result") or {}
    return {
        "status": job["status"],
        "run_date": job["run_date"],
        "attempts": job["attempt_count"],
        "first_blocker": (job.get("first_blocker") or {}).get("code"),
        "reason": result.get("failure_code") or result.get("run_status"),
        "start_before": (pending or job)["start_before"],
        "next_at": pending.get("available_at") if pending else None,
        "last_success_at": next(
            (j["finished_at"] for j in jobs if j["status"] == "completed"), None
        ),
    }


def _account(state, now):
    result = build_account_truth_evidence_readiness(state, clock=lambda: now)
    blockers = result.get("blockers")
    return {
        "status": result["status"],
        "reason": blockers[0] if isinstance(blockers, list) and blockers else None,
        "as_of": object_dict(result.get("snapshot_capture")).get("captured_at"),
        "manual_action": result.get("next_manual_action"),
    }


def _decision(db, now, schedule):
    today = now.astimezone(SHANGHAI_TZ).date()
    reports = list_daily_decision_reports(db, as_of=today, limit=20, summary_only=True)[
        "reports"
    ]
    current = next((r for r in reports if r["report_date"] == today.isoformat()), None)
    status = schedule["status"]
    if (
        current
        and current["status"] != "missing_run"
        and status not in {"claim_in_progress", "claim_unresolved_after_window"}
    ):
        status = current["status"]
    preview = project_morning_supplement_schedule(db=db, schedule=schedule, now=now)
    return {
        "status": status,
        "as_of": (current or {}).get("finished_at"),
        "reason": next(
            iter((current or {}).get("reason_codes") or schedule.get("blockers") or []),
            None,
        ),
        "last_success_at": next(
            (
                r["finished_at"]
                for r in reports
                if r["status"] in {"formal_candidate", "completed_no_signal"}
            ),
            None,
        ),
        "candidates": (current or {}).get("authoritative_candidate_count"),
        "buy_screening": (current or {}).get("buy_screening"),
        "supplement": preview["status"],
    }


def build_daily_diagnostics(
    state: Any, *, now: datetime | None = None
) -> dict[str, Any]:
    """Expose bounded projections only. No provider calls or task claims."""
    observed = now or datetime.now(timezone.utc)
    today = observed.astimezone(SHANGHAI_TZ).date().isoformat()
    db = state.db
    health = _read(
        "service",
        lambda: build_system_readiness(
            db.path,
            now=observed,
            api_observed=True,
            data_worker_enabled=getattr(
                state.config, "market_calendar_auto_sync", None
            ),
        ),
    )
    expected = health.get("market_session", {}).get("latest_completed_trade_date")
    subsystems = health.get("subsystems", {})
    workers = {
        name: {
            "status": subsystems.get(name, {}).get("status", "unavailable"),
            "as_of": subsystems.get(name, {}).get("as_of"),
            "revision": subsystems.get(name, {}).get("revision"),
            "reason": next(iter(subsystems.get(name, {}).get("blockers") or ()), None),
        }
        for name in (
            "api",
            "database",
            "background_worker",
            "research_worker",
            "valuation_read",
        )
    }
    schedule = _read(
        "schedule",
        lambda: project_daily_candidate_background_schedule(db=db, now=observed),
    )
    window = schedule.get("next_reviewed_window") or {}
    bars = (
        _read(
            "daily_bars",
            lambda: latest_stock_receipt_status(
                db.path.parent / "meta.db", through=expected
            ),
        )
        if expected
        else {"status": "unavailable"}
    )
    history = _read("history", lambda: _coverage(db, expected))
    if (
        bars.get("status") == "ready"
        and history.get("trade_date") == bars.get("trade_date")
        and history.get("provider") == bars.get("provider")
        and history.get("missing_exchanges")
    ):
        bars = {**bars, "status": "degraded", "reason": "full_market_exchange_missing"}
    return {
        "as_of": observed.isoformat(),
        "market_date": today,
        "runtime": {
            "status": "ready"
            if all(w["status"] in {"ready", "disabled"} for w in workers.values())
            else "degraded",
            "components": workers,
        },
        "account": _read("account", lambda: _account(state, observed)),
        "daily_bars": bars,
        "history": history,
        "receipt_inventory": _read(
            "receipt_inventory",
            lambda: {
                "status": "available",
                "ranges": stock_receipt_ranges(
                    db.path.parent / "meta.db", through=today
                ),
            },
        ),
        "research_inventory": _read(
            "research_inventory",
            lambda: _research_ranges(db.path.parent / "research", observed),
        ),
        "budget": _read(
            "budget",
            lambda: market_daily_provider_call_budget_status(
                db.path, now=observed, config=state.config
            ),
        ),
        "rehearsal": _read(
            "rehearsal",
            lambda: (
                latest_rehearsal(db, window.get("market_date")) or {"status": "pending"}
            ),
        ),
        "research": _read("research", lambda: _research(db, today)),
        "new_forward_window": _read(
            "new_forward_window", lambda: _new_forward_window(db, observed)
        ),
        "decision": _read("decision", lambda: _decision(db, observed, schedule)),
        "window": {
            k: window.get(k)
            for k in (
                "status",
                "window_start",
                "window_end",
                "official_calendar_verified",
            )
        },
        "read_only": True,
        "authorizes_execution": False,
    }
