"""Post-publication stock marks and immutable, diagnostic close observations."""

from __future__ import annotations

import json
import logging
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from account_truth.broker_evidence import (
    BrokerEvidenceReadRejected,
    BrokerEvidenceRepository,
)
from server.contracts.financial_values import decimal_from_mapping
from server.persistence.database_identity import optional_database_path
from server.persistence.decision_outcome_reviews import DecisionReviewDatabaseError
from server.projections.quote_status import (
    parse_quote_timestamp,
    quote_valuation_status,
)
from server.services.decision import daily_decision_report
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS,
    SHANGHAI_TZ,
)
from server.services.decision.daily_decision_evidence_identity import fingerprint_json
from server.services.decision.daily_decision_evidence_values import (
    aware_datetime,
    shanghai_date,
)
from server.services.market.calendar import POST_CLOSE_INGESTION_TIME
from server.services.market.hours import cn_session_close, is_cn_trading_session
from server.services.strategy_scan.outcomes import evaluate_daily_candidate_outcomes

logger = logging.getLogger(__name__)
_CLOSE_RUN = "daily_ticket_close_review"


def execution_state(candidate: dict[str, Any]) -> str:
    review = candidate.get("account_review")
    if not review:
        return "unavailable"
    actual = review["actual"]
    if actual["status"] != "fills_linked":
        reported = (review.get("feedback") or {}).get("status")
        if reported in {"filled", "partial"}:
            return "reported_" + reported
        return actual["status"]
    quantity = Decimal(actual["quantity"])
    planned = review["plan"]["quantity"]
    if quantity > planned:
        return "over_plan"
    return "filled" if quantity == planned else "partial"


def _last_mark(
    db: Any, candidate: dict[str, Any], published: datetime, now: datetime
) -> dict[str, Any] | None:
    row = db.get_latest_quote_sync(candidate["symbol"], "stock")
    if (
        not row
        or row.get("symbol") != candidate["symbol"]
        or row.get("asset_type") != "stock"
        or row.get("provider_status") not in {"live", "persisted_verified"}
        or row.get("quote_status") not in {"live", "confirmed"}
        or row.get("stale_reason")
        or quote_valuation_status(row) != "complete"
    ):
        return None
    at = parse_quote_timestamp(row.get("quote_timestamp"))
    if (
        not at
        or not published < at <= now
        or at.date() != now.date()
        or (session_end := cn_session_close(at)) is None
        or not row.get("provider_name")
    ):
        return None
    price = decimal_from_mapping(row, "price")
    if price <= 0:
        return None
    limit = Decimal(candidate["account_review"]["plan"]["limit_price"])
    side = candidate.get("direction")
    return ticket_mark(at, price, row["provider_name"], side, limit, session_end)


def ticket_mark(
    at: datetime,
    price: Decimal,
    provider: str,
    side: str | None,
    limit: Decimal,
    session_end: datetime,
) -> dict[str, Any]:
    """The display and a delayed alert must use the same price and expiry rules."""
    within_limit = (
        price <= limit if side == "buy" else price >= limit if side == "sell" else None
    )
    expires = at + timedelta(seconds=DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS)
    expires = min(expires, session_end)
    return {
        "timestamp": at.isoformat(),
        "price": str(price),
        "provider": provider,
        "change_from_limit_pct": float((price / limit - 1) * 100),
        "within_limit": within_limit,
        "valid_until": expires.isoformat(),
    }


def _suggest_broker_rows(
    db: Any, report: dict[str, Any], published: datetime, now: datetime
) -> None:
    """Offer staged rows as typing aids only. Even one match needs human review."""
    path = optional_database_path(db)
    targets = {
        (c["symbol"], "trade_" + c["direction"]): c["account_review"]
        for c in report["candidates"]
        if c.get("report_authoritative")
        and (c.get("account_review") or {}).get("feedback_target")
    }
    if not path or not targets:
        return
    repository = BrokerEvidenceRepository(path)
    matches: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    try:
        runs = [
            r.import_run_id
            for r in repository.list_import_runs(limit=20)
            if r.validation_status == "pass" and not r.duplicate_of_import_run_id
        ]
        for batch in repository.iter_events_by_import(runs):
            for event in batch:
                key = (event.symbol, event.event_type)
                review = targets.get(key)
                if (
                    not review
                    or event.asset_class != "stock"
                    or event.currency != "CNY"
                    or event.is_row_duplicate
                ):
                    continue
                at = aware_datetime(event.occurred_at)
                qty, price = Decimal(event.quantity), Decimal(event.price)
                if (
                    not at
                    or not published < at <= now
                    or not is_cn_trading_session(at)
                    or shanghai_date(at) != report["report_date"]
                    or not 0 < qty <= review["plan"]["quantity"]
                    or qty != int(qty)
                    or price <= 0
                    or qty * price != Decimal(event.gross_amount)
                ):
                    continue
                matches.setdefault(key, {})[event.row_fingerprint] = {
                    "occurred_at": at.astimezone(SHANGHAI_TZ).isoformat(),
                    "quantity": int(qty),
                    "price": str(price),
                    "row_fingerprint": event.row_fingerprint,
                }
    except (
        BrokerEvidenceReadRejected,
        DecisionReviewDatabaseError,
        OSError,
        ValueError,
    ):
        logger.warning("Broker suggestions unavailable")
        return
    for key, rows in matches.items():
        targets[key]["broker_suggestions"] = list(rows.values())


def add_ticket_observations(
    db: Any, report: dict[str, Any], now: datetime, *, include_suggestions: bool = False
) -> None:
    """Only show a same-day observation later than publication, never a new limit."""
    if report.get("status") != "formal_candidate" or now.utcoffset() is None:
        return
    now = now.astimezone(SHANGHAI_TZ)
    day = report["report_date"]
    published = daily_decision_report.ticket_publication(report)
    if include_suggestions and published and published <= now:
        _suggest_broker_rows(db, report, published, now)
    if published and day == now.date().isoformat():
        report["tracking_active"] = is_cn_trading_session(now)
        for candidate in report["candidates"]:
            if (
                not candidate.get("account_review")
                or not candidate["report_authoritative"]
            ):
                continue
            try:
                candidate["last_observation"] = _last_mark(
                    db, candidate, published, now
                )
            except Exception:
                logger.warning("Ticket quote unavailable", exc_info=True)

    # The snapshot describes what was known at the close. Current fill links
    # and revised bars are always evaluated separately in the daily detail.
    try:
        saved = db.get_automation_run_sync(f"{_CLOSE_RUN}:{day}")
        if not saved:
            return
        payload = json.loads(saved["payload_json"])
        digest = payload.pop("fingerprint")
        if (
            saved["run_type"] == _CLOSE_RUN
            and saved["status"] == "completed"
            and saved["execution_mode"] == "read_only_review"
            and saved["run_date"] == payload["report_date"] == day
            and payload["authorizes_execution"] is False
            and digest == fingerprint_json(payload)
            and payload["source_refs"]
            == [
                c["source_ref"]
                for c in report["candidates"]
                if c["report_authoritative"]
            ]
        ):
            report["close_review"] = payload
    except Exception:
        logger.warning("Ticket close snapshot unavailable", exc_info=True)


def published_ticket_summary(db: Any, now: datetime) -> dict[str, Any]:
    """Read the morning publication independently of current portfolio replay."""
    from server.projections.account_action_recommendation import (
        resolve_latest_verified_promoted_strategy_scan,
    )
    from server.services.decision.decision_projection import (
        daily_candidate_generation_status,
    )

    if now.utcoffset() is None:
        raise ValueError("ticket review requires an aware timestamp")
    day = now.astimezone(SHANGHAI_TZ).date().isoformat()
    generation = daily_candidate_generation_status(db, day, now=now)
    review = None
    if (
        generation["status"] == "completed_with_candidates"
        and generation["generation_verified"]
        and generation["scan_run_id"]
    ):
        scan = resolve_latest_verified_promoted_strategy_scan(
            db, decision_date=day, expected_run_id=generation["scan_run_id"]
        )
        if scan.get("run_id") == generation["scan_run_id"]:
            review = current_ticket_review(db, day, scan, now)
    return {
        "decision_date": day,
        "generation": {
            key: generation[key] for key in ("run_date", "status", "scan_run_id")
        },
        "ticket_review": review,
        "read_only": True,
        "authorizes_execution": False,
    }


def current_ticket_review(
    db: Any, day: str, scan: dict[str, Any], now: datetime
) -> dict[str, Any] | None:
    """Join a published ticket to today's verified scan, never by ticker alone."""
    if not (
        db
        and scan.get("verified") is True
        and scan.get("status") == "completed"
        and scan.get("run_id")
        and scan.get("output_fingerprint")
        and now.astimezone(SHANGHAI_TZ).date().isoformat() == day
    ):
        return None
    try:
        report = daily_decision_report.get_daily_decision_report(
            db, day, formal_only=True
        )
        published = daily_decision_report.ticket_publication(report)
        if (
            not published
            or published > now
            or not any(
                s["integrity_valid"]
                and s["run_id"] == scan["run_id"]
                and s["output_fingerprint"] == scan["output_fingerprint"]
                for s in report["scans"]
            )
        ):
            return None
        add_ticket_observations(db, report, now)
        entries = []
        for c in report["candidates"]:
            review = c.get("account_review")
            if not review or not c["strategy_id"] or c["scan_run_id"] != scan["run_id"]:
                continue
            entries.append(
                {
                    "symbol": c["symbol"],
                    "side": c["direction"],
                    "strategy_id": c["strategy_id"],
                    "action_id": c["action_id"],
                    "reference_date": c["frozen_market_date"],
                    "reference_close": c["frozen_price"],
                    "quantity": review["plan"]["quantity"],
                    "limit_price": review["plan"]["limit_price"],
                    "limit_quote_at": review["plan"].get("quote_timestamp"),
                    "last_observation": c.get("last_observation"),
                    "actual": review["actual"],
                    "reported_status": (review.get("feedback") or {}).get("status"),
                }
            )
        return {
            "day": day,
            "scan_run_id": scan["run_id"],
            "published_at": published.astimezone(SHANGHAI_TZ).isoformat(),
            "notification_status": report["attempts"][0]["notification_status"],
            "buy_screening": report.get("buy_screening"),
            "entries": entries,
            "read_only": True,
            "authorizes_execution": False,
        }
    except Exception:
        logger.warning("Ticket comparison unavailable", exc_info=True)
        return None


def capture_ticket_close(db: Any, now: datetime, clock: Callable[[], datetime]) -> None:
    """Retry missing daily receipts later. Never persist a partial total."""
    if now.utcoffset() is None:
        return
    now = now.astimezone(SHANGHAI_TZ)
    day = now.date()
    run_id = f"{_CLOSE_RUN}:{day}"
    if now.time() < POST_CLOSE_INGESTION_TIME or db.get_automation_run_sync(run_id):
        return
    report = daily_decision_report.get_daily_decision_report(
        db, day.isoformat(), formal_only=True
    )
    published = daily_decision_report.ticket_publication(report)
    if not published or published > now:
        return
    outcomes = evaluate_daily_candidate_outcomes(db, report, as_of=day)
    if outcomes["limit_close_difference"] is None:
        return
    finished = clock()
    if (
        finished.utcoffset() is None
        or finished < now
        or finished.astimezone(SHANGHAI_TZ).date() != day
    ):
        return
    payload = {
        "report_date": day.isoformat(),
        "as_of": finished.astimezone(SHANGHAI_TZ).isoformat(),
        "source_refs": [row["source_ref"] for row in outcomes["items"]],
        "close_receipts": sorted(
            {
                row["decision_quote"]["close_receipt_fingerprint"]
                for row in outcomes["items"]
            }
        ),
        "quote_runs": sorted(
            {row["decision_quote"]["run_id"] for row in outcomes["items"]}
            | {
                c["account_review"]["plan"]["poll_run_id"]
                for c in report["candidates"]
                if c["report_authoritative"]
                and c.get("account_review")
                and c["account_review"]["plan"].get("poll_run_id")
            }
        ),
        "execution_counts": dict(
            Counter(execution_state(c) for c in report["candidates"])
        ),
        "limit_close_difference": outcomes["limit_close_difference"],
        "authorizes_execution": False,
    }
    db.insert_automation_run_if_absent_sync(
        {
            "run_id": run_id,
            "run_type": _CLOSE_RUN,
            "run_date": day.isoformat(),
            "status": "completed",
            "execution_mode": "read_only_review",
            "started_at": now.isoformat(),
            "finished_at": finished.isoformat(),
            "payload": {**payload, "fingerprint": fingerprint_json(payload)},
        }
    )
