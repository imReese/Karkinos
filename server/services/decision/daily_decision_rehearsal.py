"""Next-session diagnostic from closed inputs. Only its audit summary is stored."""

from __future__ import annotations

import json
import logging
from collections import Counter
from datetime import datetime, time, timedelta

from data.dataset.reader import daily_bar_dataset_read_scope
from server.projections.buy_screening import buy_screening_summary
from server.services.account.account_board_permissions import (
    resolve_board_buy_permissions,
)
from server.services.automation.automation_control import AutomationControlService
from server.services.decision.daily_decision_evidence_contracts import SHANGHAI_TZ
from server.services.decision.daily_decision_evidence_identity import fingerprint_json
from server.services.decision.daily_decision_preparation import (
    build_daily_candidate_preparation_check,
    verify_daily_candidate_preparation_check,
)
from server.services.decision.decision_portfolio_projection import (
    decision_portfolio_context,
    portfolio_state_summary,
)
from server.services.market.calendar import resolve_latest_verified_closed_trading_date
from server.services.market.fund_nav import is_confirmed_fund_nav_quote
from server.services.strategy_scan.promoted_strategy_universe_scan import (
    PromotedStrategyUniverseScanService,
)
from server.services.strategy_scan.universe.evaluation import (
    prior_verified_trading_date,
)

logger = logging.getLogger(__name__)
RUN_TYPE = "daily_candidate_evening_rehearsal"
_RETRY = timedelta(minutes=15)
_EXPECTED_WINDOW_BLOCKERS = {
    "strategy_scan_not_current_decision_date",
    "strategy_scan_outside_reviewed_decision_window",
}


def _phase(now):
    if now.time() >= time(21, 30):
        return "nav"
    if now.time() >= time(16, 30):
        return "close"
    return None


def latest_rehearsal(db, decision_date):
    """An independent diagnostic. A damaged summary cannot signal readiness."""
    if not decision_date:
        return None
    rows = db.list_automation_runs_sync(
        run_type=RUN_TYPE, run_date=decision_date, limit=1
    )
    if not rows:
        return None
    row = rows[0]
    try:
        payload = json.loads(row["payload_json"])
        digest = payload.pop("fingerprint")
        if (
            digest == fingerprint_json(payload)
            and payload["decision_date"] == decision_date == row["run_date"]
            and payload["status"] == row["status"]
            and payload["preview_only"] is True
            and payload["authorizes_execution"] is False
            and payload["changes_attempt_eligibility"] is False
        ):
            return payload
    except (KeyError, ValueError, TypeError, AttributeError):
        pass
    return {"status": "unavailable", "blockers": ["rehearsal_integrity_invalid"]}


@daily_bar_dataset_read_scope(join_existing=True)
def _evaluate(state, *, decision_date, market_date, clock):
    preparation = build_daily_candidate_preparation_check(state, run_date=decision_date)
    if not verify_daily_candidate_preparation_check(
        preparation, run_date=decision_date
    ) or preparation.get("blockers_truncated"):
        return {"status": "blocked", "blockers": ["rehearsal_preparation_invalid"]}
    # The next morning still requires a same-day account capture. It is
    # neither fabricated here nor removed from the formal preparation check.
    blockers = [
        item
        for item in preparation["blockers"]
        if item != "account_truth_not_captured_on_market_date"
    ]
    context = decision_portfolio_context(state)
    portfolio = portfolio_state_summary(state, portfolio_context=context)
    if portfolio.get(
        "fact_authority"
    ) != "persisted_valuation_snapshot" or not portfolio.get("valuation_snapshot_id"):
        blockers.append("valuation_snapshot_identity_missing")
    portfolio["board_buy_permissions"] = resolve_board_buy_permissions(
        state.config, decision_date
    )
    symbols = portfolio.get("symbols") or []
    types = portfolio.get("instrument_types") or {}
    holdings = {sym for sym in symbols if types.get(sym) == "stock"}
    pending_nav = sum(
        not is_confirmed_fund_nav_quote(
            context["quotes"].get(sym), target_date=market_date
        )
        for sym in symbols
        if types.get(sym) in {"open_end_fund", "fund"}
    )
    result = {
        "preparation_fingerprint": preparation["preparation_fingerprint"],
        "holding_count": len(holdings),
        "pending_fund_nav_count": pending_nav,
        "stock_valuation_id": portfolio.get("valuation_snapshot_id"),
        "blockers": blockers,
    }
    if blockers:
        return {**result, "status": "blocked"}
    controls = AutomationControlService(
        db=state.db, trading_controls=state.trading_controls
    )
    scanner = PromotedStrategyUniverseScanService(
        db=state.db,
        config=state.config,
        data_store=getattr(state, "data_store", None),
        safety_gate_reader=controls.get_status,
        clock=clock,
    )
    scan = scanner.run_once(
        decision_date=decision_date, portfolio_summary=portfolio, persist_actions=False
    )
    if (
        scan.get("preview_only") is not True
        or scan.get("action_tasks") != []
        or scan.get("decision_date") != decision_date
        or scan.get("market_date") != market_date
        or scan.get("status") != "blocked"
        or not _EXPECTED_WINDOW_BLOCKERS.issubset(scan.get("blockers") or [])
        or any(
            scan.get(k) is not False
            for k in (
                "creates_oms_order",
                "submits_broker_order",
                "mutates_account_ledger",
                "changes_capital_authority",
            )
        )
    ):
        return {
            **result,
            "status": "blocked",
            "blockers": ["rehearsal_scan_boundary_invalid"],
        }
    blockers.extend(b for b in scan["blockers"] if b not in _EXPECTED_WINDOW_BLOCKERS)
    if (
        scan.get("portfolio_binding", {}).get("valuation_snapshot_id")
        != portfolio["valuation_snapshot_id"]
    ):
        blockers.append("rehearsal_valuation_changed")
    raw_count = scan["raw_signal_count"]
    excluded = Counter(row["reason"] for row in scan["account_blocked_buys"])
    screening = buy_screening_summary(scan, preview_ready=not blockers)
    result.update(
        buy_screening=screening,
        raw_signal_count=raw_count,
        excluded_counts=dict(excluded),
        scan_input_fingerprint=scan["input_fingerprint"],
        scan_output_fingerprint=scan["output_fingerprint"],
    )
    if blockers:
        return {**result, "status": "blocked"}
    selected = scan["selected_signals"]
    if len(selected) > raw_count or any(
        row.get("direction") not in {"buy", "sell"} or not row.get("symbol")
        for row in selected
    ):
        return {
            **result,
            "status": "blocked",
            "blockers": ["rehearsal_scan_boundary_invalid"],
        }
    counts = Counter(row["direction"] for row in selected)
    requirements = holdings | {row["symbol"] for row in selected}
    return {
        **result,
        "status": "signals" if selected else "filtered" if raw_count else "no_signal",
        "buy_count": None
        if screening and screening["status"] == "incomplete"
        else counts["buy"],
        "sell_count": counts["sell"],
        "required_quote_count": len(requirements),
        "required_quote_symbols": sorted(requirements),
    }


def run_evening_rehearsal(state, schedule, clock, *, evaluated_at=None):
    """One receipt per phase, or a bounded new attempt after unavailable inputs."""
    instant = evaluated_at or clock()
    if instant.tzinfo is None or instant.utcoffset() is None:
        return
    now = instant.astimezone(SHANGHAI_TZ)
    phase = _phase(now)
    window = schedule.get("next_reviewed_window") or {}
    target = window.get("market_date")
    day = now.date().isoformat()
    if (
        not phase
        or schedule.get("due")
        or schedule.get("run_date") != day
        or window.get("official_calendar_verified") is not True
        or window.get("status") != "available"
        or not isinstance(target, str)
        or target <= day
    ):
        return
    db = state.db
    last = latest_rehearsal(db, target)
    if last and last.get("phase") == phase and last.get("market_date") == day:
        needs_coverage = (last.get("buy_screening") or {}).get("status") in (
            "incomplete",
            "partial",
        )
        if (
            not needs_coverage
            and last["status"] != "blocked"
            and not (phase == "nav" and last.get("pending_fund_nav_count"))
        ):
            return
        if now - datetime.fromisoformat(last["as_of"]) < _RETRY:
            return
    closed = resolve_latest_verified_closed_trading_date(db, now)
    if (
        not closed
        or closed.trade_date != day
        or prior_verified_trading_date(db, target) != day
    ):
        return
    try:
        outcome = _evaluate(state, decision_date=target, market_date=day, clock=clock)
    except Exception as exc:
        logger.warning(
            "Evening rehearsal unavailable for %s (%s)", target, type(exc).__name__
        )
        outcome = {"status": "blocked", "blockers": ["rehearsal_inputs_unavailable"]}
    finished = clock().astimezone(SHANGHAI_TZ)
    if finished < now or finished.date() != now.date() or _phase(finished) != phase:
        return
    payload = {
        "market_date": day,
        "decision_date": target,
        "phase": phase,
        "as_of": finished.isoformat(),
        "preview_only": True,
        "authorizes_execution": False,
        "manual_confirmation_required": True,
        "qualifies_forward_trial": False,
        "changes_attempt_eligibility": False,
        "provider_contact_performed": False,
        "broker_submission_enabled": False,
        "changes_capital_authority": False,
        "deferred_checks": ["same_day_account", "live_quotes", "pre_trade_risk"],
        **outcome,
    }
    slot = now.replace(minute=now.minute // 15 * 15, second=0, microsecond=0)
    db.insert_automation_run_if_absent_sync(
        {
            "run_id": f"automation:evening-rehearsal:{target}:{slot.isoformat()}",
            "run_type": RUN_TYPE,
            "run_date": target,
            "execution_mode": "read_only_preview",
            "status": payload["status"],
            "started_at": now.isoformat(),
            "finished_at": finished.isoformat(),
            "payload": {**payload, "fingerprint": fingerprint_json(payload)},
        }
    )
