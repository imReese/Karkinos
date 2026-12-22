"""Local limit-return observations. Never create tickets or infer a fill."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from server.contracts.financial_values import decimal_from_mapping
from server.persistence.daily_candidate_outcome_store import recent_ticket_polls
from server.persistence.database_identity import optional_database_path
from server.services.decision.daily_decision_evidence_contracts import (
    DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS,
    DAILY_CANDIDATE_NOTIFICATION_TIMEOUT_SECONDS,
)
from server.services.decision.daily_decision_evidence_cycle import (
    send_daily_notification,
)
from server.services.decision.daily_decision_evidence_values import aware_datetime
from server.services.decision.daily_ticket_review import (
    published_ticket_summary,
    ticket_mark,
)
from server.services.market.hours import cn_session_close, get_shanghai_now


def _return_to_limit(
    db: Any, row: dict[str, Any], published: datetime, now: datetime
) -> dict[str, Any] | None:
    """Find the start of the current uninterrupted, still-fresh in-limit run."""
    mark = row.get("last_observation") or {}
    if (
        row["actual"]["status"] != "no_linked_record"
        or row.get("reported_status")
        or mark.get("within_limit") is not True
    ):
        return None
    expires = aware_datetime(mark.get("valid_until"))
    at = aware_datetime(mark.get("timestamp"))
    path = optional_database_path(db)
    session_end = cn_session_close(now)
    if not (
        path and at and expires and session_end and published < at <= now < expires
    ):
        return None
    limit = Decimal(row["limit_price"])
    age = timedelta(seconds=DAILY_CANDIDATE_MAX_QUOTE_AGE_SECONDS)
    # The crossing must still be fresh and the preceding observation can
    # be at most one additional freshness interval older.
    quotes = recent_ticket_polls(
        path, symbol=row["symbol"], after=max(published, now - 2 * age), as_of=now
    )
    # Newest first. Never bridge a stale, mixed-source or ambiguous observation.
    # Replay the validity window after a delay/restart. The ticket's persistent
    # once-only claim is the deduplication boundary.
    inside = None
    source = None
    for quote in quotes:
        stamp = aware_datetime(quote.get("timestamp"))
        if not stamp or stamp <= published or cn_session_close(stamp) != session_end:
            return None
        price = decimal_from_mapping(quote, "price")
        if inside is None:
            if stamp != at or price != Decimal(mark["price"]):
                return None
            source = quote.get("quote_source")
        elif not stamp < inside[0] <= stamp + age:
            return None
        if not (
            source
            and quote.get("quote_source") == source
            and quote.get("provider_name") == mark["provider"]
        ):
            return None
        observed = ticket_mark(
            get_shanghai_now(stamp),
            price,
            mark["provider"],
            row["side"],
            limit,
            session_end,
        )
        if observed["within_limit"] is False:
            return inside[1] if inside is not None else None
        if observed["within_limit"] is not True or stamp + age <= now:
            return None
        inside = (stamp, observed)
    return None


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
        identity = f"ticket_limit_return:{day}:{row['action_id']}"
        if db.get_automation_run_sync(identity) is not None:
            continue
        mark = _return_to_limit(db, row, published, now)
        if mark is None:
            continue
        checked = clock()
        if not now <= checked < datetime.fromisoformat(mark["valid_until"]):
            continue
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
