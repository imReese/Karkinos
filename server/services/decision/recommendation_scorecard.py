"""Descriptive ticket outcomes. Windows overlap and never form a portfolio NAV."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import nullcontext
from datetime import date
from statistics import fmean
from typing import Any

from server.persistence.daily_candidate_outcome_store import (
    read_candidate_outcome_receipts,
)
from server.persistence.database_identity import optional_database_path
from server.services.decision import daily_decision_report
from server.services.decision.daily_ticket_review import execution_state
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
        losses = [-n for n in net if n < 0]
        drawdowns = [r["close_drawdown_pct"] for r in buys if "close_drawdown_pct" in r]
        result.update(
            pending=sum(r["status"] == "pending" for r in observations),
            unavailable=sum(r["status"] == "unavailable" for r in observations),
            buy_excess_count=len(excess),
            buy_mean_excess_pp=fmean(excess) if excess else None,
            buy_net_count=len(net),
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
        for review in comparisons:
            base = review["liquidity"][horizon]
            alternate = review["risk_adjusted_momentum"][horizon]
            if base["status"] == alternate["status"] == "observed":
                differences.append(alternate["net_pct"] - base["net_pct"])
        results[horizon] = {
            "paired_days": len(differences),
            "mean_delta_pp": fmean(differences) if differences else None,
        }
    return results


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
    path = optional_database_path(db)
    market = path.parent / "meta.db" if path else None
    with (
        read_candidate_outcome_receipts(market)
        if market and market.is_file() and sessions["formal_candidate"]
        else nullcontext()
    ) as reader:
        # The index is newest first and includes sessions without a run. Until
        # five later sessions exist neither ranking horizon can contribute.
        for later_sessions, day in enumerate(days):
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
                compare_priority=later_sessions >= 5
                and any(
                    c["direction"] == "buy" and c.get("account_review")
                    for c in candidates
                ),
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
