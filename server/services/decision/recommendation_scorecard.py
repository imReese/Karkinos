"""Descriptive ticket outcomes. Windows overlap and never form a portfolio NAV."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import date, datetime, time
from decimal import Decimal
from statistics import fmean
from typing import Any

from server.persistence.daily_candidate_outcome_store import (
    read_candidate_outcome_receipts,
)
from server.persistence.database_identity import optional_database_path
from server.services.decision import daily_decision_report
from server.services.decision.daily_decision_evidence_contracts import SHANGHAI_TZ
from server.services.decision.daily_ticket_review import execution_state
from server.services.decision.ticket_analysis import add_ticket_analysis
from server.services.strategy_scan.outcomes import (
    evaluate_daily_candidate_outcomes,
    formal_directional_hits,
)


def _strategy_results(items: list[dict[str, Any]]) -> dict[str, Any]:
    results = formal_directional_hits(items)
    for horizon, result in results.items():
        observations = [row["horizons"][horizon] for row in items]
        buys = [
            row["horizons"][horizon]
            for row in items
            if row["direction"] == "buy"
            and row["horizons"][horizon]["status"] == "observed"
        ]
        excess = [r["excess_pct_points"] for r in buys if "excess_pct_points" in r]
        net = [
            r["quote_cost_scenario"]["net_move_pct"]
            for r in buys
            if r.get("quote_cost_scenario")
        ]
        gains = [n for n in net if n > 0]
        exits = [
            row["horizons"][horizon]["price_move_pct"]
            for row in items
            if row["direction"] == "sell"
            and row["horizons"][horizon]["status"] == "observed"
        ]
        losses = [-n for n in net if n < 0]
        drawdowns = [r["close_drawdown_pct"] for r in buys if "close_drawdown_pct" in r]
        result.update(
            pending=sum(r["status"] == "pending" for r in observations),
            unavailable=sum(r["status"] == "unavailable" for r in observations),
            buy_excess_count=len(excess),
            buy_mean_excess_pp=fmean(excess) if excess else None,
            buy_net_count=len(net),
            buy_net_win_count=len(gains),
            buy_net_win_rate=len(gains) / len(net) if net else None,
            sell_observed_count=len(exits),
            sell_mean_avoided_move_pct=-fmean(exits) if exits else None,
            buy_mean_net_pct=fmean(net) if net else None,
            buy_payoff_ratio=fmean(gains) / fmean(losses) if gains and losses else None,
            buy_drawdown_count=len(drawdowns),
            worst_buy_drawdown_pct=min(drawdowns, default=None),
        )
    return results


def _ranking_pairs(comparisons: list[dict[str, Any]]) -> dict[str, Any]:
    results = {}
    for horizon in ("T+5", "T+20"):
        differences = []
        over_budget = unavailable = pending = 0
        for review in comparisons:
            base = review["liquidity"][horizon]
            alternate = review["risk_adjusted_momentum"][horizon]
            if base["status"] == alternate["status"] == "observed":
                differences.append(alternate["net_pct"] - base["net_pct"])
            elif any(
                p.get("reason_code") == "ranking_entry_over_budget"
                for p in (base, alternate)
            ):
                over_budget += 1
            elif "unavailable" in (base["status"], alternate["status"]):
                unavailable += 1
            else:
                pending += 1
        results[horizon] = {
            "paired_days": len(differences),
            "over_budget_days": over_budget,
            "unavailable_days": unavailable,
            "pending_days": pending,
            "mean_delta_pp": fmean(differences) if differences else None,
        }
    return results


def _ticket_results(rows):
    """Keep modeled results and linked execution deltas on separate denominators."""
    result = {}
    for side in ("buy", "sell"):
        tickets = [r for r in rows if r["direction"] == side]
        attributions = [r.get("attribution", {}) for r in tickets]
        modeled = [a for a in attributions if "modeled_net" in a]
        linked = [a for a in attributions if "fill_vs_limit" in a]

        def total(group, key):
            return (
                str(sum((Decimal(a[key]) for a in group), Decimal(0)))
                if group
                else None
            )

        timing = [r.get("timing", {}) for r in tickets]
        pairs = [t for t in timing if t.get("status") == "paired"]
        result[side] = {
            "tickets": len(tickets),
            "paired": len(pairs),
            "pending": sum(t.get("status") == "pending" for t in timing),
            "unavailable": sum(
                t.get("status") not in {"paired", "pending"} for t in timing
            ),
            "first_within": sum(t["first"]["within_limit"] for t in pairs),
            "five_within": sum(t["five_minutes"]["within_limit"] for t in pairs),
            "returned_after_five": sum(bool(t["return_after_five"]) for t in pairs),
            "freeze_pairs": sum(
                t["reference_kind"] == "decision_freeze" for t in pairs
            ),
            "modeled_count": len(modeled),
            "modeled_gross": total(modeled, "modeled_gross"),
            "modeled_fee": total(modeled, "modeled_fee"),
            "modeled_net": total(modeled, "modeled_net"),
            "linked_count": len(linked),
            "fill_vs_limit": total(linked, "fill_vs_limit"),
        }
    return result


def recommendation_scorecard(
    db: Any, config: Any, *, as_of: date | None = None
) -> dict[str, Any]:
    """Use 40 verified dates so even the 20-session horizon can mature."""
    index = daily_decision_report.list_daily_decision_reports(
        db, limit=40, as_of=as_of, summary_only=True
    )
    days = index["reports"]
    sessions = Counter(day["status"] for day in days)
    executions: Counter[str] = Counter()
    strategies: dict[str, list[dict[str, Any]]] = defaultdict(list)
    comparisons = []
    tickets = []
    screening: Counter[str] = Counter()
    blocked_reasons: Counter[str] = Counter()
    now = datetime.now(SHANGHAI_TZ)
    if as_of is not None:
        now = min(now, datetime.combine(as_of, time.max, SHANGHAI_TZ))
    path = optional_database_path(db)
    market = path.parent / "meta.db" if path else None
    with (
        read_candidate_outcome_receipts(market)
        if market and market.is_file() and sessions["formal_candidate"]
        else nullcontext()
    ) as reader:
        # Include entry failures as soon as the following session is available.
        for later_sessions, day in enumerate(days):
            screening[(day.get("buy_screening") or {}).get("status") or "unknown"] += 1
            if day["status"] != "formal_candidate":
                continue
            report = daily_decision_report.get_daily_decision_report(
                db, day["report_date"], formal_only=True
            )
            candidates = report["candidates"]
            if (
                report["status"] != day["status"]
                or len(candidates) != day["authoritative_candidate_count"]
                or len({c["source_ref"] for c in candidates}) != len(candidates)
                or len({c["symbol"] for c in candidates}) != len(candidates)
            ):
                raise LookupError("daily_ticket_review_inputs_changed_or_ambiguous")
            outcomes = evaluate_daily_candidate_outcomes(
                db,
                report,
                config=config,
                as_of=date.fromisoformat(index["as_of_date"]),
                receipt_reader=reader,
                compare_priority=later_sessions >= 1
                and any(
                    c["direction"] == "buy" and c.get("account_review")
                    for c in candidates
                ),
            )
            add_ticket_analysis(db, report, outcomes, now)
            tickets.extend(candidates)
            linked_scans = {row.get("scan_run_id") for row in candidates}
            for scan in report["scans"]:
                if scan["integrity_valid"] and scan["run_id"] in linked_scans:
                    blocked_reasons.update(
                        row["reason"] for row in scan["account_blocked_buys"]
                    )
            for candidate, item in zip(candidates, outcomes["items"], strict=True):
                executions[execution_state(candidate)] += 1
                if candidate.get("account_review") and candidate.get("strategy_id"):
                    strategies[candidate["strategy_id"]].append(item)
            comparison = outcomes.get("ranking_review")
            if comparison and comparison["permitted"] == comparison["comparable"]:
                comparisons.append(comparison)
    return {
        "as_of_date": index["as_of_date"],
        "start_date": days[-1]["report_date"] if days else None,
        "status": index["status"],
        "session_count": len(days),
        "sessions": dict(sessions),
        "ticket_count": executions.total(),
        "ticket_results": _ticket_results(tickets),
        "buy_screening_counts": dict(screening),
        "blocked_buy_counts": dict(blocked_reasons),
        "execution_counts": dict(executions),
        "strategies": [
            {
                "strategy_id": strategy,
                "tickets": len(items),
                "horizons": _strategy_results(items),
            }
            for strategy, items in strategies.items()
        ],
        "ranking": _ranking_pairs(comparisons),
        "research_only": True,
        "read_only": True,
        "authorizes_execution": False,
    }
