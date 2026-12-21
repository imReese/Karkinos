"""Decision action selection and fail-closed risk application orchestration."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Callable

from fastapi import HTTPException

from core.types import Symbol
from data.market_data import is_fund_estimate_quote_source
from server.services.account.valuation_snapshot import is_asset_class_valuation_healthy
from server.services.decision.decision_candidate_market_evidence import (
    bind_candidate_market_evidence,
    candidate_market_evidence,
)
from server.services.decision.decision_contracts import (
    TRUSTED_DATA_STATUSES,
    action_sort_key,
    action_trade_date,
    int_or_none,
)


async def run_batch_pre_trade_risk(
    state: Any,
    *,
    portfolio_context_resolver: Callable[[Any], dict[str, Any]],
    read_action_tasks_resolver: Callable[..., list[dict[str, Any]]],
    action_filter_date_resolver: Callable[[dict[str, Any]], str | None],
    evidence_gate_resolver: Callable[..., dict[str, Any]],
    blocked_response_resolver: Callable[..., dict[str, Any]],
    allocate_actions_resolver: Callable[..., list[dict[str, Any]]],
) -> dict[str, Any]:
    """Run the canonical persisted-evidence batch risk gate for one app state."""

    from server.services.decision.pre_trade_batch import run_pre_trade_risk_batch
    from server.services.risk.live_context import LiveContextProvider

    if state.db is None:
        raise HTTPException(status_code=503, detail="database is unavailable")
    if state.trading_controls is None:
        raise HTTPException(
            status_code=503,
            detail="trading controls are unavailable",
        )
    portfolio_context = portfolio_context_resolver(state)
    tasks = read_action_tasks_resolver(
        state.db,
        decision_date=action_filter_date_resolver(portfolio_context),
    )
    candidate_evidence = candidate_market_evidence(state.db, tasks, state=state)
    portfolio_context = bind_candidate_market_evidence(
        portfolio_context,
        candidate_evidence,
    )
    evidence_gate = evidence_gate_resolver(
        state.db,
        portfolio_context=portfolio_context,
        tasks=tasks,
    )
    if not evidence_gate["ready"]:
        return blocked_response_resolver(
            tasks=tasks,
            evidence_gate=evidence_gate,
        )
    portfolio = portfolio_context.get("portfolio")
    positions = getattr(portfolio, "positions", {}) if portfolio is not None else {}
    risk_portfolio = SimpleNamespace(
        cash=getattr(portfolio, "cash", 0),
        positions={
            Symbol(str(symbol)): position
            for symbol, position in dict(positions or {}).items()
        },
        instruments={},
    )
    context_provider = LiveContextProvider(
        portfolio_getter=lambda: risk_portfolio,
        controls=state.trading_controls,
    )
    result = run_pre_trade_risk_batch(
        db=state.db,
        context_provider=context_provider,
        config=getattr(state, "config", None),
        tasks=allocate_actions_resolver(
            state,
            portfolio_context,
            tasks,
        ),
        evidence_binding=evidence_gate["evidence_binding"],
    )
    return {
        **result,
        **evidence_gate["evidence_binding"],
        "blockers": list(result.get("blockers") or []),
        "persisted_facts_only": True,
    }


def read_action_tasks(
    db: Any,
    *,
    decision_date: str | None = None,
) -> list[dict[str, Any]]:
    reader = getattr(db, "get_action_tasks_sync", None)
    if not callable(reader):
        return []
    rows = list(reader(statuses=["pending", "deferred"], limit=500, offset=0))
    row_dates = [
        trade_date
        for row in rows
        for trade_date in [action_trade_date(row)]
        if trade_date is not None
    ]
    effective_date = decision_date or (max(row_dates) if row_dates else None)
    filtered = [
        row
        for row in rows
        if effective_date is None or action_trade_date(row) in {None, effective_date}
    ]
    ordered = sorted(filtered, key=action_sort_key, reverse=True)
    deduplicated: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for row in ordered:
        identity = (
            str(row.get("symbol") or ""),
            str(row.get("strategy_id") or ""),
            str(row.get("asset_class") or ""),
        )
        if identity in seen:
            continue
        seen.add(identity)
        deduplicated.append(row)
    if effective_date:
        _bind_scan_entry_limits(db, deduplicated, effective_date)
    return deduplicated


def _bind_scan_entry_limits(
    db: Any, tasks: list[dict[str, Any]], decision_date: str
) -> None:
    """Reopen the original reservation before either planning or risk sizing."""
    from server.projections.account_action_recommendation import (
        resolve_latest_verified_promoted_strategy_scan,
    )
    from server.services.research.strategy_promotion_pipeline import (
        AI_SHADOW_STRATEGY_PREFIX,
    )

    entries = [
        task
        for task in tasks
        if task.get("direction") == "buy"
        and str(task.get("strategy_id") or "").startswith(AI_SHADOW_STRATEGY_PREFIX)
    ]
    if not entries:
        return
    scan = resolve_latest_verified_promoted_strategy_scan(
        db, decision_date=decision_date
    )
    ids, signals = scan["action_task_ids"], scan["selected_signals"]
    by_id = {}
    if (
        scan["verified"]
        and scan["status"] == "completed"
        and len(ids) == len(signals) == len(set(ids))
    ):
        by_id = dict(zip(ids, signals, strict=True))
    for task in entries:
        signal = by_id.get(str(task.get("id")))
        if not signal or any(
            signal.get(k) != task.get(k) for k in ("strategy_id", "symbol", "direction")
        ):
            task["reserved_buy_quantity"] = 0
        elif "allocation_quantity" in signal or signal.get("portfolio_policy_id"):
            # An older policy signal may have a weight but no signed share
            # reservation. It remains readable and cannot fund a new buy.
            qty = signal.get("allocation_quantity")
            task["reserved_buy_quantity"] = (
                qty if type(qty) is int and qty > 0 and qty % 100 == 0 else 0
            )


def trading_plan_positions(
    state: Any,
    *,
    portfolio_context: dict[str, Any] | None = None,
    portfolio_context_resolver: Callable[[Any], dict[str, Any]],
) -> dict[str, Any]:
    context = portfolio_context or portfolio_context_resolver(state)
    portfolio = context.get("portfolio")
    positions = getattr(portfolio, "positions", {}) if portfolio else {}
    return dict(positions) if isinstance(positions, dict) else {}


def allocate_decision_actions(
    state: Any,
    portfolio_context: dict[str, Any],
    actions: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    portfolio = portfolio_context.get("portfolio")
    if portfolio is None:
        return actions
    from server.services.portfolio.allocation import allocate_action_tasks

    require_persisted_quote_price = (
        portfolio_context.get("authority") == "persisted_valuation_snapshot"
    )
    quotes = portfolio_context.get("candidate_quotes")
    if not require_persisted_quote_price:
        quotes = quotes or portfolio_context.get("quotes")

    return allocate_action_tasks(
        actions,
        portfolio=portfolio,
        quotes=dict(quotes or {}),
        config=getattr(state, "config", None),
        require_persisted_quote_price=require_persisted_quote_price,
    )


def batch_pre_trade_risk_evidence_gate(
    db: Any,
    *,
    portfolio_context: dict[str, Any],
    tasks: list[dict[str, Any]],
    data_freshness_resolver: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """Require one complete persisted valuation identity before risk writes."""

    snapshot = portfolio_context.get("valuation_snapshot")
    authority = str(portfolio_context.get("authority") or "unknown")
    snapshot_payload = snapshot if isinstance(snapshot, dict) else {}
    valuation_status = str(snapshot_payload.get("status") or "missing").lower()
    snapshot_id = str(snapshot_payload.get("snapshot_id") or "") or None
    ledger_cutoff_id = int_or_none(snapshot_payload.get("ledger_cutoff_id")) or 0
    evidence_binding: dict[str, Any] = {
        "valuation_snapshot_id": snapshot_id,
        "ledger_cutoff_id": ledger_cutoff_id,
        "valuation_status": valuation_status,
        "fact_authority": authority,
    }
    blockers: list[dict[str, Any]] = []

    candidate_evidence = portfolio_context.get("candidate_market_evidence")
    if not isinstance(candidate_evidence, dict):
        candidate_evidence = {}
    evidence_binding.update(
        {
            "candidate_market_evidence_fingerprint": candidate_evidence.get(
                "fingerprint"
            ),
            "candidate_quote_bindings": list(candidate_evidence.get("bindings") or []),
        }
    )

    guard_reader = getattr(db, "capture_pre_trade_risk_guard_sync", None)
    if not callable(guard_reader):
        guard: dict[str, Any] = {
            "status": "blocked",
            "quote_current_revision": None,
            "action_task_bindings": [],
            "blockers": [{"code": "pre_trade_risk_write_guard_unavailable"}],
        }
    else:
        try:
            guard = guard_reader(tasks=tasks)
        except (RuntimeError, ValueError):
            guard = {
                "status": "blocked",
                "quote_current_revision": None,
                "action_task_bindings": [],
                "blockers": [{"code": "pre_trade_risk_write_guard_unavailable"}],
            }
    evidence_binding.update(
        {
            "quote_current_revision": guard.get("quote_current_revision"),
            "action_task_bindings": list(guard.get("action_task_bindings") or []),
        }
    )
    blockers.extend(list(guard.get("blockers") or []))
    if (
        guard.get("valuation_snapshot_id") is not None
        and guard.get("valuation_snapshot_id") != snapshot_id
    ):
        blockers.append({"code": "valuation_publication_snapshot_drift"})
    if (
        guard.get("ledger_cutoff_id") is not None
        and guard.get("ledger_cutoff_id") != ledger_cutoff_id
    ):
        blockers.append({"code": "valuation_publication_ledger_cutoff_drift"})

    if authority != "persisted_valuation_snapshot":
        blockers.append(
            {
                "code": "persisted_valuation_snapshot_required",
                "status": authority,
            }
        )
    if not snapshot_id:
        blockers.append({"code": "valuation_snapshot_identity_missing"})
    task_asset_classes = {
        str(task.get("asset_class") or "stock").strip().lower() for task in tasks
    } or {"stock"}
    if not all(
        is_asset_class_valuation_healthy(snapshot_payload, ac)
        for ac in task_asset_classes
    ):
        blockers.append(
            {
                "code": "valuation_snapshot_not_complete",
                "status": valuation_status,
            }
        )
    if ledger_cutoff_id <= 0:
        blockers.append({"code": "ledger_cutoff_missing"})

    if candidate_evidence.get("source_status") != "persisted_current_quotes":
        blockers.append({"code": "candidate_market_evidence_unavailable"})
    for task_id in candidate_evidence.get("invalid_task_ids") or []:
        blockers.append(
            {
                "code": "candidate_instrument_identity_missing",
                "action_id": task_id,
            }
        )
    for symbol in candidate_evidence.get("ambiguous_symbols") or []:
        blockers.append(
            {
                "code": "candidate_instrument_identity_ambiguous",
                "symbol": symbol,
            }
        )

    quotes = dict(portfolio_context.get("candidate_quotes") or {})
    for task in tasks:
        freshness = data_freshness_resolver(
            task,
            db,
            quotes=quotes,
            allow_direct_quote_fallback=False,
        )
        quote_source = str(freshness.get("quote_source") or "").lower()
        status = str(freshness.get("status") or "unknown").lower()
        if is_fund_estimate_quote_source(quote_source):
            status = "confirmed_nav_missing"
        if status in TRUSTED_DATA_STATUSES:
            continue
        blockers.append(
            {
                "code": "candidate_market_data_not_complete",
                "symbol": str(task.get("symbol") or ""),
                "status": status,
                "quote_source": freshness.get("quote_source"),
                "stale_reason": freshness.get("stale_reason"),
            }
        )

    return {
        "ready": not blockers,
        "evidence_binding": evidence_binding,
        "blockers": blockers,
    }


def blocked_batch_pre_trade_risk_response(
    *,
    tasks: list[dict[str, Any]],
    evidence_gate: dict[str, Any],
) -> dict[str, Any]:
    """Return an explainable, zero-write batch result for incomplete evidence."""

    binding = dict(evidence_gate.get("evidence_binding") or {})
    blockers = list(evidence_gate.get("blockers") or [])
    blocker_codes = list(
        dict.fromkeys(
            str(blocker.get("code") or "valuation_evidence_not_ready")
            for blocker in blockers
        )
    )
    return {
        "schema_version": "karkinos.pre_trade_risk_batch.v1",
        "status": "blocked_by_data_quality",
        "processed_count": 0,
        "passed_count": 0,
        "blocked_count": 0,
        "skipped_count": len(tasks),
        "candidate_count": len(tasks),
        "does_not_create_order": True,
        "does_not_submit_broker_order": True,
        "does_not_write_ledger": True,
        "risk_decision_writes_performed": False,
        "database_writes_performed": False,
        "default_execution_mode": "manual_confirmation",
        "persisted_facts_only": True,
        **binding,
        "evidence_binding": binding,
        "blockers": blockers,
        "results": [
            {
                "action_id": task.get("id"),
                "symbol": task.get("symbol"),
                "status": "skipped",
                "passed": None,
                "decision_id": None,
                "reasons": blocker_codes,
            }
            for task in tasks
        ],
    }
