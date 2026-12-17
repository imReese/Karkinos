"""Local limit-return observations. Never create tickets or infer a fill."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from typing import Any

from server.contracts.financial_values import decimal_from_mapping
from server.persistence.daily_candidate_outcome_store import verified_ticket_quote_run
from server.persistence.database_identity import optional_database_path
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS,
    DAILY_CANDIDATE_NOTIFICATION_TIMEOUT_SECONDS,
)
from server.services.decision.daily_decision_evidence_cycle import (
    send_daily_notification,
)
from server.services.decision.daily_decision_evidence_values import aware_datetime
from server.services.decision.daily_ticket_review import published_ticket_summary
from server.services.market.hours import cn_session_close, get_shanghai_now


def _return_to_limit(
    db: Any, row: dict[str, Any], published: datetime, now: datetime
) -> bool:
    mark = row.get("last_observation") or {}
    if (
        row["actual"]["status"] != "no_linked_record"
        or mark.get("within_limit") is not True
    ):
        return False
    expires = aware_datetime(mark.get("valid_until"))
    at = aware_datetime(mark.get("timestamp"))
    path = optional_database_path(db)
    if not (path and at and expires and published < at <= now < expires):
        return False
    quotes = db.get_recent_quote_snapshots_sync(
        row["symbol"], 2, instrument_type="stock"
    )
    if len(quotes) != 2:
        return False
    current, prior = quotes
    before = aware_datetime(prior.get("timestamp"))
    if not (
        before
        and published < before < at
        and (at - before).total_seconds() <= DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS
        and cn_session_close(before) == cn_session_close(at) == cn_session_close(now)
        and cn_session_close(now) is not None
        and aware_datetime(current.get("timestamp")) == at
        and current.get("quote_source")
        and current.get("quote_source") == prior.get("quote_source")
        and decimal_from_mapping(current, "price") == Decimal(mark["price"])
    ):
        return False
    previous_price = decimal_from_mapping(prior, "price")
    limit = Decimal(row["limit_price"])
    outside = previous_price > limit if row["side"] == "buy" else previous_price < limit
    if not outside:
        return False
    for quote, stamp in ((prior, before), (current, at)):
        if not (
            quote.get("provider_name") == mark["provider"]
            and quote.get("fetch_run_id")
            and quote["fetch_run_id"]
            == verified_ticket_quote_run(
                path,
                symbol=row["symbol"],
                stamp=stamp,
                source=quote["quote_source"],
                price=decimal_from_mapping(quote, "price"),
                published=now,
            )
        ):
            return False
    return True


def _record_returns(
    db: Any, now: datetime, clock: Callable[[], datetime]
) -> list[dict[str, Any]]:
    ticket = published_ticket_summary(db, now)["ticket_review"]
    if not ticket:
        return []
    published = datetime.fromisoformat(ticket["published_at"])
    day = ticket["day"]
    events = []
    for row in ticket["entries"]:
        if not _return_to_limit(db, row, published, now):
            continue
        mark = row["last_observation"]
        checked = clock()
        if not now <= checked < datetime.fromisoformat(mark["valid_until"]):
            continue
        identity = f"ticket_limit_return:{day}:{row['action_id']}"
        payload = {
            "action_id": row["action_id"],
            "symbol": row["symbol"],
            "side": row["side"],
            "limit_price": row["limit_price"],
            "observation": mark,
            "authorizes_execution": False,
        }
        _, inserted = db.insert_automation_run_if_absent_sync(
            {
                "run_id": identity,
                "run_type": "ticket_limit_return",
                "run_date": day,
                "execution_mode": "read_only_review",
                "status": "completed",
                "started_at": now.isoformat(),
                "finished_at": checked.isoformat(),
                "source_ref": ticket["scan_run_id"],
                "payload": payload,
            }
        )
        if not inserted:
            continue
        db.upsert_automation_alert_sync(
            alert_key=identity,
            severity="info",
            category="ticket_limit_return",
            title=f"{row['symbol']} 的观察价回到早盘限价内",
            detail=f"{day} {mark['timestamp'][11:19]} · 仅记录报价变化。成交和当前账户条件需另行核验。",
            source="daily_ticket_review",
            source_ref=identity,
            payload=payload,
        )
        events.append(payload)
    return events


async def check_ticket_alerts(
    state: Any, now: datetime, clock: Callable[[], datetime]
) -> None:
    """At most one external reminder per session day, including after restarts."""
    if now.utcoffset() is None or cn_session_close(now) is None:
        return
    db = state.db
    events = await asyncio.to_thread(_record_returns, db, now, clock)
    channel = getattr(getattr(state, "config", None), "notification", None) or {}
    if (
        not events
        or channel.get("intraday_ticket_alerts") is not True
        or channel.get("type") not in {"telegram", "wechat"}
    ):
        return
    day = get_shanghai_now(now).date().isoformat()
    identity = f"ticket_limit_notification:{day}"
    claim = await asyncio.to_thread(
        db.claim_automation_run_once_sync,
        run_id=identity,
        run_type="ticket_limit_notification",
        run_date=day,
        claimed_at=now.isoformat(),
        execution_mode="read_only_review",
        payload={"authorizes_execution": False},
    )
    if not claim["claimed"]:
        return
    checked = clock()
    if not any(
        now <= checked < datetime.fromisoformat(e["observation"]["valid_until"])
        for e in events
    ):
        receipt = {"status": "expired", "sent": False}
    elif not callable(getattr(getattr(state, "notifier", None), "send", None)):
        receipt = {"status": "notifier_unavailable", "sent": False}
    else:
        receipt = await send_daily_notification(
            state.notifier.send,
            title="Karkinos · 盘中观察更新",
            message="早盘记录有新的价格变化，请打开本机总览复核。未确认成交，未提交订单。",
            timeout_seconds=DAILY_CANDIDATE_NOTIFICATION_TIMEOUT_SECONDS,
        )
    await asyncio.to_thread(
        db.upsert_automation_run_sync,
        {
            "run_id": identity,
            "run_type": "ticket_limit_notification",
            "run_date": day,
            "execution_mode": "read_only_review",
            "status": "completed" if receipt["sent"] else "not_sent",
            "started_at": now.isoformat(),
            "finished_at": clock().isoformat(),
            "payload": {"notification": receipt, "authorizes_execution": False},
        },
    )
