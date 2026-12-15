"""Descriptive progress from the same settled book, never final inference."""

from __future__ import annotations

from decimal import Decimal

from analytics.paper_performance import evaluate_paper_health, paper_book_performance

REVIEW_SESSIONS = (5, 10, 20)


def _prefix(book, through):
    # A single settlement can append several days. Never use today's fills,
    # positions or benchmark for an earlier review.
    steps = book["steps"][:through]
    last = steps[-1]
    return {
        **book,
        "version": last["book_version"],
        "last_settled_session": last["session"],
        "state": last["projection"],
        "steps": steps,
        **{
            key: [item for step in steps for item in step["projection"].get(key, [])]
            for key in ("fills", "attempts")
        },
    }


def paper_review_progress(book):
    """Review fixed prefixes once available, excluding the pre-target wait."""
    performance = book["performance"]
    days = performance["sessions_since_first_accepted_target"]
    waiting = performance["waiting_sessions_before_first_target"]
    if days < 0 or waiting < 0 or days + waiting != len(book["steps"]):
        raise ValueError("paper_review_session_count_mismatch")
    policy = book["policy"].get("health_policy")
    reviews = []
    for horizon in REVIEW_SESSIONS:
        if days < horizon:
            break
        snapshot = _prefix(book, waiting + horizon)
        metrics = paper_book_performance(snapshot)
        if metrics["sessions_since_first_accepted_target"] != horizon:
            raise ValueError("paper_review_session_count_mismatch")
        health = evaluate_paper_health(metrics, policy)
        blocked = sum(row["status"] == "blocked" for row in snapshot["attempts"])
        flags = []
        if not snapshot["fills"]:
            flags.append("no_fills")
        if blocked:
            flags.append("blocked_orders")
        if metrics["benchmark_status"] != "measured":
            flags.append("benchmark_unavailable")
        if horizon >= 20 and Decimal(metrics["net_return"]) < 0:
            flags.append("negative_net_return")
        if (
            horizon >= 20
            and metrics["benchmark_status"] == "measured"
            and Decimal(metrics["modeled_net_excess_return"]) < 0
        ):
            flags.append("negative_excess")
        reviews.append(
            {
                "sessions": horizon,
                "through_session": metrics["through_session"],
                "fill_count": len(snapshot["fills"]),
                "blocked_count": blocked,
                "fees_paid": metrics["fees_paid"],
                "slippage_cost": metrics["slippage_cost"],
                "turnover": metrics["turnover_notional_over_initial_cash"],
                "net_return": metrics["net_return"],
                "max_drawdown": metrics["max_drawdown"],
                "benchmark_net_return": metrics["benchmark_net_return"]
                if metrics["benchmark_status"] == "measured"
                else None,
                "net_excess_return": metrics["modeled_net_excess_return"]
                if metrics["benchmark_status"] == "measured"
                else None,
                "health_breaches": health["breaches"],
                "flags": flags,
            }
        )
    return {
        "sessions": days,
        "waiting_sessions": waiting,
        "next_review": next((n for n in REVIEW_SESSIONS if n > days), None),
        "reviews": reviews,
        "qualification_authority": False,
        "account_authority": False,
    }
