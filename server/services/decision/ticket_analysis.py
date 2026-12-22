"""Read-only post-publication timing and price attribution for formal tickets."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from server.persistence.daily_candidate_outcome_store import ticket_morning_polls
from server.persistence.database_identity import optional_database_path
from server.persistence.decision_outcome_reviews import DecisionReviewDatabaseError
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS,
    SHANGHAI_TZ,
)
from server.services.decision.daily_decision_evidence_values import aware_datetime
from server.services.decision.daily_decision_report import ticket_publication
from server.services.market.hours import cn_session_close

_AGE = timedelta(seconds=DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS)
_CHECK = timedelta(minutes=5)
Point = tuple[datetime, datetime, Decimal]


def _time(at: datetime) -> str:
    return at.astimezone(SHANGHAI_TZ).isoformat()


def morning_timing(
    points: list[Point | None],
    *,
    published: datetime,
    now: datetime,
    side: str,
    limit: Decimal,
) -> dict[str, Any]:
    """Evaluate only observed prices, on the clock on which each became visible."""
    end = cn_session_close(published)
    checkpoint = published + _CHECK
    if (
        end is None
        or published > now
        or checkpoint >= end
        or side not in {"buy", "sell"}
    ):
        return {"status": "unavailable"}

    def inside(p: Point) -> bool:
        return p[2] <= limit if side == "buy" else p[2] >= limit

    def mark(p: Point | None):
        if p is None:
            return None
        stamp, known, price = p
        return {
            "price": str(price),
            "timestamp": _time(stamp),
            "visible_at": _time(known),
            "within_limit": inside(p),
            "delay_seconds": int((known - published).total_seconds()),
        }

    usable = []
    returns = []
    previous = None
    intervals = timedelta()
    for point in points:
        if point is None:
            previous = None
            continue
        stamp, known, _ = point
        if known > now:
            continue
        if not (published < stamp <= known < min(stamp + _AGE, end)):
            previous = None
            continue
        usable.append(point)
        if (
            previous
            and previous[0] < stamp <= previous[0] + _AGE
            and previous[1] <= known
            and inside(point)
        ):
            if inside(previous):
                # Count only intervals bracketed by two in-limit observations.
                intervals += min(known, previous[0] + _AGE) - previous[1]
            elif known > checkpoint:
                returns.append(point)
        previous = point
    first = min(usable, key=lambda x: (x[1], x[0]), default=None)
    five = None
    if now >= checkpoint:
        five = max(
            (p for p in usable if p[1] <= checkpoint < p[0] + _AGE),
            key=lambda p: p[0],
            default=None,
        )
    paired = first is not None and first[1] <= checkpoint and five is not None
    return {
        "status": "pending"
        if now < checkpoint
        else "paired"
        if paired
        else "incomplete",
        "published_at": _time(published),
        "checkpoint_at": _time(checkpoint),
        "first": mark(first),
        "five_minutes": mark(five),
        "first_within": mark(
            min((p for p in usable if inside(p)), key=lambda p: p[1], default=None)
        ),
        "return_after_five": mark(min(returns, key=lambda p: p[1], default=None)),
        "samples": len(usable),
        "within_samples": sum(inside(p) for p in usable),
        "bracketed_seconds": int(intervals.total_seconds()),
    }


def _timing(path, candidate, quote, *, published, now):
    plan = candidate["account_review"]["plan"]
    reference = aware_datetime(plan.get("quote_timestamp"))
    end = cn_session_close(published)
    if (
        not path
        or not reference
        or not end
        or reference > published
        or not plan.get("quote_source")
    ):
        return {"status": "unavailable", "reason": "reference_unverified"}
    limit = Decimal(plan["limit_price"])
    run = plan.get("poll_run_id")
    scheduled = bool(run)
    if not scheduled:
        if (
            not quote
            or aware_datetime(quote.get("timestamp")) != reference
            or not quote.get("run_id")
            or Decimal(quote["price"]) != limit
        ):
            return {"status": "unavailable", "reason": "reference_unverified"}
        run = quote["run_id"]
    points = ticket_morning_polls(
        path,
        symbol=candidate["symbol"],
        run_id=run,
        source=plan["quote_source"],
        reference=reference,
        limit=limit,
        published=published,
        through=min(now, end),
        scheduled=scheduled,
    )
    if points is None:
        return {"status": "unavailable", "reason": "reference_unverified"}
    return {
        **morning_timing(
            points,
            published=published,
            now=now,
            side=candidate["direction"],
            limit=limit,
        ),
        "reference_kind": "scheduler_poll" if scheduled else "decision_freeze",
    }


def price_attribution(
    candidate: Mapping[str, Any], outcome: Mapping[str, Any]
) -> dict[str, Any]:
    """Positive means better than the reference, for either side. No inferred fills."""
    review = candidate["account_review"]
    plan, actual = review["plan"], review["actual"]
    sign = 1 if candidate["direction"] == "buy" else -1
    limit = Decimal(plan["limit_price"])
    result: dict[str, Any] = {}
    if actual["status"] == "fills_linked" and actual.get("gross_amount") is not None:
        shares = Decimal(actual["quantity"])
        improvement = sign * (limit * shares - Decimal(actual["gross_amount"]))
        result["fill_vs_limit"] = str(improvement)
        result["fill_improvement_bps"] = float(improvement * 10000 / (limit * shares))
    if outcome.get("limit_close_difference") is not None:
        net = Decimal(outcome["limit_close_difference"])
        fee = Decimal(plan["estimated_fee"])
        result["modeled_gross"] = str(net + fee)
        result["modeled_fee"] = str(fee)
        result["modeled_net"] = str(net)
        # Compare both decisions against unchanged holdings at the same close.
        # A commission alone is not a complete fee. Never impute a missing fee.
        feedback = review.get("feedback")
        close = (outcome.get("decision_quote") or {}).get("close")
        if close is not None and (
            feedback or (actual.get("same_session") and "fill_vs_limit" in result)
        ):
            if actual["status"] == "fills_linked":
                gross = sign * (
                    Decimal(close) * Decimal(actual["quantity"])
                    - Decimal(actual["gross_amount"])
                )
                cost = None
            elif feedback["status"] == "not_executed":
                gross = Decimal(0)
                cost = "0"
            else:
                gross = (
                    sign
                    * (Decimal(close) - Decimal(feedback["average_price"]))
                    * feedback["quantity"]
                )
                cost = feedback["total_fee"]
            result["execution_gross_vs_plan"] = str(gross - (net + fee))
            if cost is not None:
                result["execution_net_vs_plan"] = str(gross - Decimal(cost) - net)
    return result


def intraday_delivery(db, day: str) -> str:
    """Only report a persisted delivery attempt. Do not infer device receipt."""
    try:
        row = db.get_automation_run_sync(f"ticket_limit_notification:{day}")
        if not row:
            return "no_attempt"
        payload = json.loads(row["payload_json"])
        if (
            row["run_type"] != "ticket_limit_notification"
            or row["run_date"] != day
            or row["execution_mode"] != "read_only_review"
            or payload.get("authorizes_execution") is not False
        ):
            return "unverified"
        receipt = payload.get("notification") or {}
        status = receipt.get("status")
        if (
            row["status"] == "completed"
            and status == "provider_accepted"
            and receipt.get("sent") is True
        ):
            return status
        if (
            row["status"] == "not_sent"
            and receipt.get("sent") is False
            and status
            in ("expired", "failed", "notifier_unavailable", "not_configured")
        ):
            return status
    except (
        TypeError,
        ValueError,
        AttributeError,
        LookupError,
        OSError,
        DecisionReviewDatabaseError,
    ):
        pass
    return "unverified"


def add_ticket_analysis(db, report, outcomes, now: datetime) -> None:
    """Enrich detail reads only; no writes to published tickets or execution runs."""
    if (
        report.get("status") != "formal_candidate"
        or not report.get("attempts")
        or now.utcoffset() is None
    ):
        return
    published = ticket_publication(report)
    if not published or published > now:
        return
    report["intraday_delivery"] = intraday_delivery(db, report["report_date"])
    path = optional_database_path(db)
    results = {
        item["source_ref"]: item
        for item in outcomes["items"]
        if item.get("report_authoritative")
    }
    for row in report["candidates"]:
        if not row.get("report_authoritative") or not row.get("account_review"):
            continue
        outcome = results.get(row["source_ref"], {})
        row["timing"] = _timing(
            path, row, outcome.get("decision_quote"), published=published, now=now
        )
        row["attribution"] = price_attribution(row, outcome)
