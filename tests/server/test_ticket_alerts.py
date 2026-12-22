"""Only fresh, verified returns across the original price can trigger reminders."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from server.config_loading import _validate_notification_config
from server.contracts.quote_ingestion import QuoteIngestionCommand
from server.db import AppDatabase
from server.services.decision import ticket_alerts
from server.services.decision.daily_ticket_review import _last_mark

NOW = datetime.fromisoformat("2026-09-24T10:02:04+08:00")
PUBLISHED = NOW.replace(hour=9, minute=37)


def _publish(db, at, price, source="fixture_live", *, visible_at=None):
    run_id = f"poll:{at.isoformat()}"
    db.create_quote_fetch_run(
        run_id=run_id,
        started_at=at.isoformat(),
        trigger="scheduler_poll",
        status="running",
        provider="fixture",
        asset_type="stock",
        symbol_count=1,
        metadata={"requested_symbols": ["600869"], "instrument_types": ["stock"]},
    )
    db.persist_quote_ingestion_sync(
        QuoteIngestionCommand(
            symbol="600869",
            asset_type="stock",
            price=price,
            volume=10,
            quote_timestamp=at.isoformat(),
            captured_at=(at + timedelta(seconds=1)).isoformat(),
            quote_source=source,
            provider_name="fixture",
            quote_status="live",
            provider_status="live",
            captured_reason="scheduler_poll",
            fetch_run_id=run_id,
        )
    )
    # Match the database materialization clock to the simulated fetch.
    # A late write must not appear in an earlier alert check.
    visible = visible_at or at + timedelta(seconds=2)
    with patch.object(db._financial_facts, "_now", lambda tz: visible.astimezone(tz)):
        db.finish_quote_fetch_run(
            run_id=run_id,
            finished_at=(at + timedelta(seconds=2)).isoformat(),
            status="success",
            success_count=1,
            metadata={
                "trigger": "scheduler_poll",
                "success_symbols": ["600869"],
                "asset_types": ["stock"],
                "symbols": ["600869"],
            },
        )


def _ticket(db, side, now=NOW):
    candidate = {
        "symbol": "600869",
        "direction": side,
        "account_review": {"plan": {"limit_price": "22.00"}},
    }
    return {
        "day": now.date().isoformat(),
        "scan_run_id": "scan:one",
        "published_at": PUBLISHED.isoformat(),
        "entries": [
            {
                "symbol": "600869",
                "action_id": 8,
                "side": side,
                "limit_price": "22.00",
                "last_observation": _last_mark(db, candidate, PUBLISHED, now),
                "actual": {"status": "no_linked_record"},
            }
        ],
    }


@pytest.mark.parametrize("side,previous", [("buy", 22.1), ("sell", 21.9)])
@pytest.mark.parametrize("enabled", [False, True])
def test_return_to_limit_emits_one_local_alert_and_requires_explicit_opt_in(
    tmp_path, monkeypatch, side, previous, enabled
):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _publish(db, NOW - timedelta(seconds=64), previous)
    _publish(db, NOW - timedelta(seconds=4), 22)
    ticket = _ticket(db, side)
    deliveries = []

    def send(**message):
        deliveries.append(message)
        return "provider_accepted"

    state = SimpleNamespace(
        db=db,
        notifier=SimpleNamespace(send=send),
        config=SimpleNamespace(
            notification={"type": "telegram", "intraday_ticket_alerts": enabled}
        ),
    )
    monkeypatch.setattr(
        ticket_alerts, "published_ticket_summary", lambda *_: {"ticket_review": ticket}
    )
    row = ticket["entries"][0]
    assert row["last_observation"]["within_limit"] is True
    for status in (
        "order_recorded_no_fill",
        "fills_linked",
        "unavailable",
        "confirmed_not_executed",
    ):
        row["actual"]["status"] = status
        asyncio.run(ticket_alerts.check_ticket_alerts(state, NOW, lambda: NOW))
    row["actual"]["status"] = "no_linked_record"
    row["reported_status"] = "partial"
    asyncio.run(ticket_alerts.check_ticket_alerts(state, NOW, lambda: NOW))
    del row["reported_status"]
    stale = NOW + timedelta(minutes=5)
    asyncio.run(ticket_alerts.check_ticket_alerts(state, stale, lambda: stale))
    assert not db.list_automation_alerts_sync() and not deliveries
    for _ in range(2):
        asyncio.run(ticket_alerts.check_ticket_alerts(state, NOW, lambda: NOW))
        state.db = AppDatabase(db.path)
    alerts = db.list_automation_alerts_sync()
    assert len(alerts) == 1 and alerts[0]["category"] == "ticket_limit_return"
    row["action_id"] = 9
    asyncio.run(ticket_alerts.check_ticket_alerts(state, NOW, lambda: NOW))
    assert len(db.list_automation_alerts_sync()) == 2
    assert len(deliveries) == int(enabled)
    if enabled:
        assert all(
            s not in str(deliveries)
            for s in ("600869", "22.00", "买入", "卖出", "scan:one")
        )
    assert not db.list_orders_sync() and not db.list_fills_sync()


def test_failed_delivery_is_recorded_without_retries_or_secrets(tmp_path, monkeypatch):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _publish(db, NOW - timedelta(seconds=64), 23)
    _publish(db, NOW - timedelta(seconds=4), 22)
    ticket = _ticket(db, "buy")
    monkeypatch.setattr(
        ticket_alerts, "published_ticket_summary", lambda *_: {"ticket_review": ticket}
    )
    attempts = []

    def send(**kwargs):
        attempts.append(kwargs)
        raise TimeoutError("secret-token")

    state = SimpleNamespace(
        db=db,
        notifier=SimpleNamespace(send=send),
        config=SimpleNamespace(
            notification={"type": "wechat", "intraday_ticket_alerts": True}
        ),
    )
    for _ in range(2):
        asyncio.run(ticket_alerts.check_ticket_alerts(state, NOW, lambda: NOW))
    run = db.get_automation_run_sync("ticket_limit_notification:2026-09-24")
    assert run["status"] == "not_sent" and len(attempts) == 1
    assert "secret-token" not in run["payload_json"]


@pytest.mark.parametrize(
    "before,after,source,side",
    [
        (21, 22, "fixture_live", "buy"),
        (23, 22, "other", "buy"),
        (23, 22.1, "fixture_live", "buy"),
        (21, 21.9, "fixture_live", "sell"),
    ],
)
def test_no_alert_without_comparable_outside_and_inside_quotes(
    tmp_path, before, after, source, side
):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _publish(db, NOW - timedelta(seconds=64), before, source)
    _publish(db, NOW - timedelta(seconds=4), after)
    row = _ticket(db, side)["entries"][0]
    assert not ticket_alerts._return_to_limit(db, row, PUBLISHED, NOW)


def test_no_validity_across_lunch_or_untyped_opt_in(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    at = NOW.replace(hour=11, minute=29)
    _publish(db, at, 22.5)
    mark = _ticket(db, "sell", at + timedelta(seconds=3))["entries"][0][
        "last_observation"
    ]
    assert mark["within_limit"] is True
    assert mark["valid_until"] == "2026-09-24T11:30:00+08:00"
    _validate_notification_config({"type": "wechat", "intraday_ticket_alerts": True})
    with pytest.raises(ValueError, match="boolean"):
        _validate_notification_config(
            {"type": "wechat", "intraday_ticket_alerts": "false"}
        )


@pytest.mark.parametrize(
    "side,prices", [("buy", [22.1, 22.0, 21.99]), ("sell", [21.9, 22.0, 22.01])]
)
def test_delayed_check_catches_a_still_valid_crossing_once(
    tmp_path, monkeypatch, side, prices
):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    for seconds, price in zip((125, 65, 5), prices, strict=True):
        _publish(db, NOW - timedelta(seconds=seconds), price)
    monkeypatch.setattr(
        ticket_alerts,
        "published_ticket_summary",
        lambda *_: {"ticket_review": _ticket(db, side)},
    )
    events = ticket_alerts._record_returns(db, NOW, lambda: NOW)
    assert len(events) == 1
    assert (
        events[0]["observation"]["timestamp"]
        == (NOW - timedelta(seconds=65)).isoformat()
    )
    assert not ticket_alerts._record_returns(db, NOW, lambda: NOW)


@pytest.mark.parametrize("middle,source", [(310, "fixture_live"), (65, "other")])
def test_delayed_alert_never_bridges_stale_or_mixed_quotes(tmp_path, middle, source):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _publish(db, NOW - timedelta(seconds=middle + 15), 22.1, source)
    _publish(db, NOW - timedelta(seconds=middle), 22, source)
    _publish(db, NOW - timedelta(seconds=5), 21.99)
    assert not ticket_alerts._return_to_limit(
        db, _ticket(db, "buy")["entries"][0], PUBLISHED, NOW
    )


def test_alert_does_not_use_a_quote_written_after_the_check(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _publish(db, NOW - timedelta(seconds=70), 22.1)
    _publish(db, NOW - timedelta(seconds=10), 22, visible_at=NOW + timedelta(seconds=1))
    assert not ticket_alerts._return_to_limit(
        db, _ticket(db, "buy")["entries"][0], PUBLISHED, NOW
    )


def test_late_outside_tick_cannot_erase_a_previously_visible_crossing(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _publish(db, NOW - timedelta(seconds=125), 22.1)
    _publish(db, NOW - timedelta(seconds=65), 22)
    row = _ticket(db, "buy")["entries"][0]
    _publish(
        db, NOW - timedelta(seconds=3), 22.1, visible_at=NOW + timedelta(seconds=2)
    )
    assert (
        ticket_alerts._return_to_limit(db, row, PUBLISHED, NOW)
        == row["last_observation"]
    )
    assert (
        ticket_alerts._return_to_limit(db, row, PUBLISHED, NOW + timedelta(seconds=3))
        is None
    )
