"""Read-only buy screening results for a bound scan or rehearsal."""

from typing import Any

from server.services.market.market_universe_truth import unresolved_member_count


def buy_screening_summary(
    scan: dict[str, Any], *, preview_ready: bool = False
) -> dict[str, Any] | None:
    """Explain entry coverage independently of the actions that survived filtering."""
    truths = scan.get("full_market_truths")
    if not isinstance(truths, list) or not truths:
        return None
    if not all(
        isinstance(t, dict) and t.get("status") in ("complete", "blocked")
        for t in truths
    ):
        return None
    incomplete = [t for t in truths if t["status"] == "blocked"]
    gaps = []
    for truth in incomplete:
        counts = truth.get("excluded_reason_counts")
        if not isinstance(counts, dict) or any(
            type(v) is not int or v < 0 for v in counts.values()
        ):
            counts = {}
        gaps.append(
            {
                "strategy_id": truth.get("strategy_id"),
                "unresolved": unresolved_member_count(counts) or None,
            }
        )
    if incomplete:
        status = "incomplete" if len(incomplete) == len(truths) else "partial"
    elif scan.get("status") == "blocked" and not preview_ready:
        return None
    elif any(
        s.get("direction") == "buy"
        for s in scan.get("selected_signals") or []
        if isinstance(s, dict)
    ):
        status = "selected"
    elif scan.get("account_blocked_buys"):
        status = "account_blocked"
    elif scan.get("status") in ("completed", "completed_no_signal") or preview_ready:
        status = "no_signal"
    else:
        return None
    return {
        "status": status,
        "market_date": scan.get("market_date"),
        "strategy_count": len(truths),
        "gaps": gaps,
    }
