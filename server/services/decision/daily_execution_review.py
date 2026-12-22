"""Read-only comparison of a frozen daily ticket with signal-linked account facts."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from server.contracts.financial_values import decimal_from_mapping
from server.persistence.daily_candidate_outcome_store import verified_ticket_quote_run
from server.persistence.database_identity import optional_database_path
from server.persistence.decision_outcome_reviews import (
    DecisionOutcomeReviewStore,
    DecisionReviewDatabaseError,
)
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_MANUAL_TICKET_SCHEMA_VERSION,
    DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS,
)
from server.services.decision.daily_decision_evidence_identity import (
    manual_ticket_candidate_fingerprint,
)
from server.services.decision.daily_decision_evidence_values import (
    aware_datetime,
    shanghai_date,
)
from server.services.decision.daily_trading_plan_support import ticket_amounts
from server.services.decision.decision_review_target import (
    build_decision_outcome_review_target,
)
from server.services.market.hours import is_cn_trading_session


def _matches_legacy_arithmetic(ticket: dict[str, Any]) -> bool:
    """Reproduce the previous writer exactly, without rounding stored differences away."""
    fields = (
        "quantity",
        "limit_price",
        "estimated_total_fee",
        "estimated_gross_amount",
        "estimated_net_cash_impact",
    )
    if (
        ticket.get("schema_version") != DAILY_CANDIDATE_MANUAL_TICKET_SCHEMA_VERSION
        or ticket.get("asset_class") != "stock"
        or any(
            type(ticket.get(k)) is not float or f"{k}_decimal" in ticket for k in fields
        )
    ):
        return False
    gross = ticket["quantity"] * ticket["limit_price"]
    fee = ticket["estimated_total_fee"]
    net = gross - fee if ticket["side"] == "sell" else -(gross + fee)
    return (ticket["estimated_gross_amount"], ticket["estimated_net_cash_impact"]) == (
        gross,
        net,
    )


def verified_ticket_plan(
    candidate: dict[str, Any], ticket: dict[str, Any]
) -> dict[str, Any] | None:
    """Only project a uniquely bound manual ticket. Older tickets may lack terms."""
    if (
        ticket.get("plan_date") != candidate["decision_date"]
        or ticket.get("symbol") != candidate["symbol"]
        or ticket.get("side") != candidate["direction"]
        or ticket.get("side") not in ("buy", "sell")
        or ticket.get("action_id") != candidate["action_id"]
        or ticket.get("manual_confirmation_required") is not True
        or ticket.get("authorizes_execution") is not False
        or ticket.get("broker_submission_enabled") is not False
        or ticket.get("order_type") != "limit"
        or ticket.get("risk_gate_status") != "passed"
        or ticket.get("ticket_candidate_fingerprint")
        != manual_ticket_candidate_fingerprint(ticket)
    ):
        return None
    try:
        quantity = decimal_from_mapping(ticket, "quantity")
        price = decimal_from_mapping(ticket, "limit_price")
        fee = decimal_from_mapping(ticket, "estimated_total_fee")
        gross = decimal_from_mapping(ticket, "estimated_gross_amount")
        cash = decimal_from_mapping(ticket, "estimated_net_cash_impact")
        if (
            quantity <= 0
            or quantity != quantity.to_integral_value()
            or price <= 0
            or fee < 0
        ):
            return None
        expected = ticket_amounts(ticket["side"], quantity, price, fee)
        if (gross, cash) != expected:
            if not _matches_legacy_arithmetic(ticket):
                return None
            gross, cash = expected
    except (KeyError, ValueError, InvalidOperation):
        return None

    return {
        "quantity": int(quantity),
        "limit_price": str(price),
        "gross_amount": str(gross),
        "estimated_fee": str(fee),
        "net_cash_impact": str(cash),
    }


def account_execution_review(
    db: Any,
    candidate: dict[str, Any],
    ticket: dict[str, Any],
    *,
    published: datetime | None = None,
) -> dict[str, Any] | None:
    plan = verified_ticket_plan(candidate, ticket)
    if plan is None:
        return None
    quote = ticket.get("market_quote")
    if isinstance(quote, dict) and published:
        stamp = aware_datetime(quote.get("timestamp"))
        try:
            quoted_price = decimal_from_mapping(quote, "price")
        except (KeyError, ValueError, InvalidOperation):
            quoted_price = None
        if (
            stamp
            and quoted_price == Decimal(plan["limit_price"])
            and shanghai_date(stamp) == candidate["decision_date"]
            and stamp <= published
        ):
            plan["quote_timestamp"] = stamp.isoformat()
            source = quote.get("source")
            if (
                source
                and type(quote.get("age_seconds_at_decision")) is int
                and 0
                <= quote["age_seconds_at_decision"]
                <= DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS
                and (path := optional_database_path(db)) is not None
            ):
                plan["quote_source"] = source
                plan["poll_run_id"] = verified_ticket_quote_run(
                    path,
                    symbol=candidate["symbol"],
                    stamp=stamp,
                    source=source,
                    price=Decimal(plan["limit_price"]),
                    published=published,
                )
    try:
        return {
            "plan": plan,
            **_account_facts(
                db, candidate, ticket["ticket_candidate_fingerprint"], published
            ),
        }
    except (
        LookupError,
        ValueError,
        TypeError,
        InvalidOperation,
        DecisionReviewDatabaseError,
    ):
        # Missing or conflicting account records never imply a missed trade.
        return {"plan": plan, "actual": {"status": "unavailable"}}


def _account_facts(
    db: Any,
    candidate: dict[str, Any],
    ticket_fingerprint: str,
    published: datetime | None,
) -> dict[str, Any]:
    path = optional_database_path(db)
    if not path or not all(
        callable(getattr(db, name, None))
        for name in ("list_signal_journal_sync", "list_orders_sync", "list_fills_sync")
    ):
        return {"actual": {"status": "unavailable"}}
    signal_id = candidate["signal_id"]
    target = build_decision_outcome_review_target(db=db, signal_id=signal_id)
    action = target.action_task or {}
    if (
        action.get("id") != candidate["action_id"]
        or action.get("source_signal_id") != signal_id
        or any(
            row.get(key) != candidate[key]
            for row in (target.signal, action)
            for key in ("symbol", "direction", "strategy_id")
        )
    ):
        return {"actual": {"status": "unavailable"}}

    evidence = target.execution_evidence
    orders, fills = evidence["orders"], evidence["fills"]
    if any(
        row.get("symbol") != candidate["symbol"]
        or row.get("side") != candidate["direction"]
        for row in (*orders, *fills)
    ):
        return {"actual": {"status": "unavailable"}}
    if fills:
        actual = _linked_fills(fills)
        if actual["status"] == "fills_linked":
            actual["same_session"] = all(
                (stamp := aware_datetime(fill.get("timestamp"))) is not None
                and published is not None
                and published < stamp
                and shanghai_date(stamp) == candidate["decision_date"]
                and is_cn_trading_session(stamp)
                for fill in fills
            )
        return {"actual": actual}

    store = DecisionOutcomeReviewStore(path)
    latest = store.list_latest_by_signal(signal_id=signal_id, limit=1)
    result = {
        "actual": {
            "status": "order_recorded_no_fill" if orders else "no_linked_record"
        },
        "feedback_target": {
            "ticket_fingerprint": ticket_fingerprint,
            "target_fingerprint": target.fingerprint,
            "previous_review_id": latest[0].review_id if latest else None,
            "allow_skip": "not_executed" in target.allowed_outcomes,
        },
    }
    if not latest:
        return result
    review = latest[0]
    raw = review.request.get("ticket_feedback")
    skipped = review.request.get("outcome") == "not_executed"
    if (
        review.target_fingerprint != target.fingerprint
        or not store.verify_replay(review.review_id).valid
        or (
            raw is not None
            and (
                not isinstance(raw, dict)
                or raw.get("ticket_fingerprint") != ticket_fingerprint
                or raw.get("report_date") != candidate["decision_date"]
            )
        )
    ):
        if not orders:
            result["actual"] = {"status": "review_changed"}
        return result
    if not raw and not skipped:
        return result
    if skipped:
        result["actual"] = {"status": "confirmed_not_executed"}
    result["feedback"] = {
        **(raw or {"status": "not_executed"}),
        "note": review.request["note"],
        "reviewed_at": review.created_at,
        "review_id": review.review_id,
    }
    return result


def _linked_fills(fills: list[dict[str, Any]]) -> dict[str, Any]:
    ids = {f.get("fill_id") for f in fills}
    if len(ids) != len(fills) or not all(ids):
        return {"status": "unavailable"}
    shares = amount = Decimal(0)
    commission: Decimal | None = Decimal(0)
    for fill in fills:
        qty = decimal_from_mapping(fill, "quantity")
        px = decimal_from_mapping(fill, "price")
        if qty <= 0 or px <= 0:
            return {"status": "unavailable"}
        shares += qty
        amount += qty * px
        recorded = decimal_from_mapping(fill, "commission", allow_none=True)
        if recorded is None or recorded < 0:
            commission = None
        elif commission is not None:
            commission += recorded
    return {
        "status": "fills_linked",
        "quantity": str(shares),
        "average_price": str(amount / shares),
        "gross_amount": str(amount),
        "commission": str(commission) if commission is not None else None,
        "fill_count": len(fills),
    }
