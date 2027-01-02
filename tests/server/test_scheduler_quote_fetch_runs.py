from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from core.events import MarketEvent, OrderEvent, OrderIntentEvent, SignalEvent
from core.types import (
    AssetClass,
    BarFrequency,
    InstrumentType,
    OrderSide,
    OrderType,
    Symbol,
)
from data.store import DataStore
from domain.instrument import make_etf, make_open_end_fund
from server.db import AppDatabase
from server.services.account.valuation_snapshot import build_current_valuation_snapshot


@pytest.fixture(autouse=True)
def isolated_rotation_data(monkeypatch, tmp_path):
    # Stock quote publication also attempts the unrelated ETF refresh. Keep
    # that real side path in this test's directory, never the owner's store.
    from server.services.market.etf_rotation_automation import (
        EtfRotationAutomationService,
    )

    monkeypatch.setattr(
        EtfRotationAutomationService, "default_data_dir", tmp_path / "rotation-data"
    )


class FakeBridge:
    def __init__(self) -> None:
        self.bound_bus = None

    def rebind(self, event_bus) -> None:
        self.bound_bus = event_bus


class FakeStrategy:
    def __init__(self) -> None:
        self.initialized_symbols = []
        self.market_events = []

    def on_init(self, symbols) -> None:
        self.initialized_symbols = list(symbols)

    def on_data(self, event) -> None:
        self.market_events.append(event)


def _market_event(
    symbol: str,
    asset_class: AssetClass = AssetClass.STOCK,
    price: Decimal = Decimal("12.5"),
    instrument_type: InstrumentType | None = None,
) -> MarketEvent:
    return MarketEvent(
        timestamp=datetime(2026, 5, 23, 10, 0),
        symbol=Symbol(symbol),
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal("1000"),
        frequency=BarFrequency.DAILY,
        asset_class=asset_class,
        instrument_type=instrument_type,
    )


def _scheduler_config(**overrides):
    values = {
        "data_source": "akshare",
        "live_poll_interval": 0,
        "initial_cash": Decimal("100000"),
        "start_date": "2026-01-01",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _install_verified_calendar(
    db,
    *,
    year: int = 2026,
    closed_dates: set[str] | None = None,
) -> None:
    closed = closed_dates or set()
    current = date(year, 1, 1)
    end = date(year + 1, 1, 1)
    days = []
    while current < end:
        value = current.isoformat()
        is_trading_day = current.weekday() < 5 and value not in closed
        days.append({"date": value, "is_trading_day": is_trading_day})
        current += timedelta(days=1)
    source_fingerprint = "c" * 64
    trading_day_count = sum(1 for day in days if day["is_trading_day"])
    db.upsert_market_calendar_snapshot_sync(
        {
            "exchange": "SSE",
            "year": year,
            "provider": "unit_fixture",
            "status": "available",
            "trading_day_count": trading_day_count,
            "closed_day_count": len(days) - trading_day_count,
            "source_fingerprint": source_fingerprint,
            "days": days,
            "limitations": [],
        }
    )
    db.update_market_calendar_verification_sync(
        exchange="SSE",
        year=year,
        source_fingerprint=source_fingerprint,
        verification_status="verified",
        official_source_url="https://example.test/sse-calendar",
        official_source_fingerprint="d" * 64,
        verified_by="unit-test",
    )


def _ingest_daily_receipt(
    store: DataStore,
    *,
    trade_date: str,
    provider_name: str,
    closes: dict[str, float],
) -> dict[str, object]:
    return store.ingest_market_daily_batch(
        trade_date=trade_date,
        provider_name=provider_name,
        bars=pd.DataFrame(
            [
                {
                    "symbol": symbol,
                    "timestamp": f"{trade_date}T00:00:00",
                    "open": close,
                    "high": close,
                    "low": close,
                    "close": close,
                    "volume": 1000.0,
                    "amount": 10000.0,
                }
                for symbol, close in sorted(closes.items())
            ]
        ),
    )


def _scheduler_runtime(
    *,
    data_source: str = "akshare",
    watchlist: list[tuple[Symbol, AssetClass]] | None = None,
    instruments: dict | None = None,
    data_manager=None,
    sources: dict | None = None,
):
    return SimpleNamespace(
        sources=(
            sources
            if sources is not None
            else {
                data_source: object(),
                "akshare": object(),
            }
        ),
        watchlist=(
            [(Symbol("600519"), AssetClass.STOCK)] if watchlist is None else watchlist
        ),
        instruments={} if instruments is None else instruments,
        data_manager=data_manager if data_manager is not None else SimpleNamespace(),
    )


def _empty_fund_nav_sync(config, db, watchlist, latest_quotes):
    return SimpleNamespace(
        refreshed=[],
        skipped=[],
        failed={},
        quotes={},
    )


def _stub_scheduler_dependencies(
    monkeypatch,
    scheduler_module,
    *,
    runtime,
    strategy_factory=None,
    market_open: bool | None = True,
    rebuild_portfolio=None,
    fund_nav_sync=None,
    warmup_strategy=None,
    now: datetime | None = None,
):
    from server.scheduler import post_close as scheduler_post_close_module

    monkeypatch.setattr(
        scheduler_module,
        "create_runtime_context",
        lambda config: runtime,
    )
    monkeypatch.setattr(
        scheduler_module,
        "build_strategy",
        lambda config, bus: (
            strategy_factory(bus) if strategy_factory is not None else FakeStrategy()
        ),
    )
    monkeypatch.setattr(
        scheduler_module.TradingScheduler,
        "_warmup_strategy",
        warmup_strategy or (lambda self, data_manager, strategy: None),
    )
    if now is not None:
        monkeypatch.setattr(scheduler_module, "scheduler_now", lambda: now)
    if market_open is not None:
        monkeypatch.setattr(
            scheduler_module.TradingScheduler,
            "_is_market_open",
            staticmethod(lambda: market_open),
        )
    if rebuild_portfolio is not None:
        monkeypatch.setattr(
            scheduler_module,
            "rebuild_portfolio_from_ledger",
            rebuild_portfolio,
        )
    monkeypatch.setattr(
        scheduler_post_close_module,
        "refresh_fund_nav_quotes",
        fund_nav_sync or _empty_fund_nav_sync,
    )


def _run_scheduler_once(
    monkeypatch,
    tmp_path,
    *,
    data_source: str = "akshare",
    watchlist: list[tuple[Symbol, AssetClass]] | None = None,
    events: list[MarketEvent] | None = None,
    expected_ticket_batch: list[tuple[Symbol, AssetClass]] | None = None,
    snapshots: dict[tuple[str, AssetClass], dict] | None = None,
    poll_error: Exception | None = None,
    strategy_factory=None,
    fund_nav_sync=None,
    sources: dict | None = None,
    warmup_strategy=None,
    now: datetime | None = None,
    clock=None,
    configure_database=None,
    observe_scheduler=None,
    instruments: dict | None = None,
    market_open: bool | None = True,
) -> AppDatabase:
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    if configure_database is not None:
        configure_database(db)
    watchlist = watchlist or [(Symbol("600519"), AssetClass.STOCK)]
    events = events or []
    snapshots = snapshots or {}
    batch_now = (
        now
        if now is not None
        else (
            max(event.timestamp for event in events) + timedelta(seconds=1)
            if events
            else None
        )
    )

    config = _scheduler_config(data_source=data_source)
    runtime = _scheduler_runtime(
        data_source=data_source,
        watchlist=watchlist,
        instruments=instruments,
        sources=sources,
    )

    holder = {}

    class FakeLiveDataFeed:
        def __init__(
            self,
            source,
            event_bus,
            fallback_source=None,
            prefer_fallback_asset_classes=None,
            snapshot_is_current=None,
        ) -> None:
            self.source = source
            self.event_bus = event_bus
            self.fallback_source = fallback_source
            self.prefer_fallback_asset_classes = prefer_fallback_asset_classes

        def poll_all(self, current_watchlist):
            if current_watchlist != expected_ticket_batch:
                assert set(current_watchlist) <= set(watchlist)
            if poll_error is not None:
                raise poll_error
            return [
                event
                for event in events
                if (event.symbol, event.asset_class) in current_watchlist
            ]

        def get_last_snapshot(self, symbol, asset_class=AssetClass.STOCK):
            explicit = snapshots.get((str(symbol), asset_class))
            if explicit is not None:
                return explicit
            event = next(
                (
                    item
                    for item in events
                    if item.symbol == symbol and item.asset_class == asset_class
                ),
                None,
            )
            if event is None:
                return {}
            return {
                "timestamp": event.timestamp.isoformat(),
                "source": data_source,
                "provider_name": data_source,
                "previous_close": float(event.close) - 1,
                "previous_close_date": (
                    event.timestamp.date() - timedelta(days=1)
                ).isoformat(),
            }

        def close(self) -> None:
            pass

    monkeypatch.setattr(scheduler_module, "LiveDataFeed", FakeLiveDataFeed)
    _stub_scheduler_dependencies(
        monkeypatch,
        scheduler_module,
        runtime=runtime,
        strategy_factory=strategy_factory,
        fund_nav_sync=fund_nav_sync,
        warmup_strategy=warmup_strategy,
        now=batch_now,
        market_open=market_open,
    )

    scheduler = scheduler_module.TradingScheduler(config, FakeBridge(), db=db)
    if clock is not None:
        scheduler._scheduler_clock = clock
    holder["scheduler"] = scheduler
    scheduler.wait_for_scheduler_stop = lambda timeout: scheduler._running.clear()
    scheduler._running.set()
    scheduler._run_loop()
    if observe_scheduler is not None:
        observe_scheduler(scheduler)
    return db


def test_ticket_quotes_are_persisted_separately_from_watchlist_strategy(
    monkeypatch, tmp_path
):
    from server.scheduler import loop

    strategy = FakeStrategy()
    observed = {}
    watched = Symbol("600519")
    extra = Symbol("600869")
    monkeypatch.setattr(
        loop, "tracked_ticket_symbols", lambda db, now: {watched, extra}
    )
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[_market_event(watched), _market_event(extra)],
        strategy_factory=lambda _: strategy,
        expected_ticket_batch=[(extra, AssetClass.STOCK)],
        observe_scheduler=lambda scheduler: observed.update(scheduler.latest_quotes),
    )
    assert [event.symbol for event in strategy.market_events] == [watched]
    assert strategy.initialized_symbols == [watched]
    assert set(observed) == {watched}
    assert db.list_watchlist_assets_sync() == []
    quotes = db.get_latest_quotes_sync()
    assert {q["symbol"] for q in quotes} == {watched, extra}
    assert len({q["fetch_run_id"] for q in quotes}) == 2
    assert len(db.list_quote_fetch_runs()) == 2


def test_scheduler_poll_success_records_quote_fetch_run(monkeypatch, tmp_path):
    event = _market_event("600519")
    observed_runtime_quotes = {}
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[event],
        snapshots={
            ("600519", AssetClass.STOCK): {
                "timestamp": "2026-05-23T10:00:00",
                "source": "akshare",
                "display_name": "贵州茅台",
                "previous_close": 11.5,
                "previous_close_date": "2026-05-22",
            }
        },
        observe_scheduler=lambda scheduler: observed_runtime_quotes.update(
            scheduler.latest_quotes
        ),
    )

    runs = db.list_quote_fetch_runs()
    quotes = db.get_latest_quotes_sync()
    latest = db.get_latest_quote_sync("600519", asset_type="stock")
    instrument = db.get_instrument_metadata_sync("600519", "stock")

    assert len(runs) == 1
    assert runs[0]["trigger"] == "scheduler_poll"
    assert runs[0]["status"] == "success"
    assert runs[0]["finished_at"] is not None
    assert runs[0]["symbol_count"] == 1
    assert runs[0]["success_count"] == 1
    assert runs[0]["failure_count"] == 0
    assert runs[0]["cache_hit_count"] == 0
    metadata = json.loads(runs[0]["metadata_json"])
    assert metadata["provider"] == "akshare"
    assert metadata["provider_status"] == "live"
    assert quotes[0]["symbol"] == "600519"
    assert quotes[0]["captured_reason"] == "scheduler_poll"
    assert quotes[0]["fetch_run_id"] == runs[0]["run_id"]
    assert latest is not None
    assert latest["symbol"] == "600519"
    assert latest["asset_type"] == "stock"
    assert latest["price"] == 12.5
    assert latest["provider_name"] == "akshare"
    assert latest["provider_status"] == "live"
    assert latest["quote_status"] == "live"
    assert latest["captured_reason"] == "scheduler_poll"
    assert latest["fetch_run_id"] == runs[0]["run_id"]
    assert instrument is not None
    assert instrument["display_name"] == "贵州茅台"
    assert instrument["provider_name"] == "akshare"
    assert observed_runtime_quotes["600519"]["quote_status"] == "live"
    assert observed_runtime_quotes["600519"]["quote_source"] == "akshare"


@pytest.mark.parametrize(
    ("quote_timestamp", "reported_date", "expected_date", "expected_price"),
    [
        ("2026-10-12T10:00:00+08:00", "2026-10-12", None, None),
        ("2026-10-12T10:00:00+08:00", "2026-10-13", None, None),
        ("2026-10-12T10:00:00+08:00", "invalid", None, None),
        ("2026-10-12T10:00:00+08:00", None, None, None),
        ("2026-10-12T10:00:00+08:00", "2026-10-09", "2026-10-09", 100),
        (
            "2026-10-12T02:00:00+00:00",
            "2026-10-08T16:00:00Z",
            "2026-10-09",
            100,
        ),
        ("2026-10-12T15:00:00+08:00", "2026-10-12", "2026-10-12", 110),
        ("2026-10-12T07:00:00+00:00", None, "2026-10-12", 110),
    ],
)
def test_scheduler_only_materializes_previous_close_for_an_earlier_session(
    monkeypatch, tmp_path, quote_timestamp, reported_date, expected_date, expected_price
):
    timestamp = datetime.fromisoformat(quote_timestamp)
    event = replace(_market_event("600519", price=Decimal("110")), timestamp=timestamp)

    def configure_database(db):
        db.save_daily_close_snapshot_sync(
            symbol="600519",
            asset_class="stock",
            trade_date="2026-10-12",
            close_price=110,
            source=(
                "scheduler_close"
                if expected_date == "2026-10-12"
                else "verified_fixture"
            ),
        )

    observed_runtime_quotes = {}
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[event],
        snapshots={
            ("600519", AssetClass.STOCK): {
                "timestamp": quote_timestamp,
                "source": "akshare",
                "previous_close": 100,
                "previous_close_date": reported_date,
                "metadata": {"upstream_group": "fixture_group", "receipt": "fixture"},
            }
        },
        configure_database=configure_database,
        now=timestamp + timedelta(seconds=1),
        observe_scheduler=lambda scheduler: observed_runtime_quotes.update(
            scheduler.latest_quotes
        ),
    )

    run = db.list_quote_fetch_runs()[0]
    latest = db.get_latest_quote_sync("600519", asset_type="stock")
    assert run["status"] == "success"
    assert run["success_count"] == 1
    assert latest is not None
    assert latest["price"] == 110
    assert latest["previous_close"] == 100
    runtime_quote = observed_runtime_quotes["600519"]
    assert runtime_quote["previous_close_date"] == (
        "2026-10-09" if expected_date == "2026-10-09" else None
    )
    assert latest["fetch_run_id"] == run["run_id"]
    assert runtime_quote["price"] == 110
    assert runtime_quote["metadata"]["receipt"] == "fixture"
    with sqlite3.connect(db.path) as connection:
        payload = json.loads(
            connection.execute(
                "SELECT payload_json FROM quote_ingestion_items WHERE run_id = ?",
                (run["run_id"],),
            ).fetchone()[0]
        )
        closes = connection.execute(
            "SELECT trade_date, close_price, source FROM daily_close_snapshots_v2 "
            "WHERE symbol = '600519' AND instrument_type = 'stock' ORDER BY trade_date"
        ).fetchall()
    assert payload["daily_close_date"] == expected_date
    assert payload["daily_close_price"] == expected_price
    assert payload["daily_close_source"] == (
        "reported_previous_close"
        if expected_date == "2026-10-09"
        else "scheduler_close"
        if expected_date
        else None
    )
    if reported_date and expected_date != "2026-10-09":
        assert payload["metadata"]["discarded_previous_close_date"] == reported_date
        assert payload["metadata"]["discarded_previous_close_date_reason"] == (
            "not_strictly_before_quote_trade_date"
        )
    assert (
        "2026-10-12",
        110,
        "scheduler_close" if expected_date == "2026-10-12" else "verified_fixture",
    ) in closes
    if expected_date == "2026-10-09":
        assert (expected_date, expected_price, "reported_previous_close") in closes
        assert len(closes) == 2
    else:
        assert len(closes) == 1
    # The existing verified close remains authoritative, including post-close
    # fallback; intraday observations must not manufacture any other close.


def test_scheduler_captures_quote_batch_after_provider_poll(monkeypatch, tmp_path):
    iteration_started_at = datetime(2026, 5, 23, 10, 0, 0)
    event = replace(
        _market_event("600519"),
        timestamp=iteration_started_at + timedelta(seconds=10),
    )
    captured_at = iteration_started_at + timedelta(seconds=20)
    clock_values = iter(
        [iteration_started_at, iteration_started_at, captured_at, captured_at]
    )

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[event],
        clock=lambda: next(clock_values, captured_at),
    )

    run = db.list_quote_fetch_runs()[0]
    latest = db.get_latest_quote_sync("600519", asset_type="stock")
    assert run["status"] == "success"
    assert latest is not None
    assert latest["captured_at"] == captured_at.isoformat()


def test_scheduler_notification_leaves_signal_details_on_device():
    from types import SimpleNamespace

    from server.scheduler.signals import handle_scheduler_signal

    event = _market_event("600519")
    signal = SignalEvent(
        timestamp=event.timestamp,
        strategy_id="private_strategy",
        symbol=event.symbol,
        target_weight=Decimal("0.27"),
        price=Decimal("22.34"),
    )
    notices = []
    handle_scheduler_signal(
        signal,
        watchlist=[],
        database=None,
        notifier=SimpleNamespace(send=lambda **value: notices.append(value)),
    )
    assert len(notices) == 1 and "本机" in notices[0]["message"]
    assert all(
        value not in str(notices)
        for value in ("600519", "private_strategy", "27%", "22.34", "买入")
    )


def test_scheduler_signal_persists_action_task_without_notifier(
    monkeypatch,
    tmp_path,
):
    class SignalStrategy:
        def __init__(self, event_bus) -> None:
            self.event_bus = event_bus
            self.initialized_symbols = []

        def on_init(self, symbols) -> None:
            self.initialized_symbols = list(symbols)

        def on_data(self, event) -> None:
            self.event_bus.publish(
                SignalEvent(
                    timestamp=event.timestamp,
                    strategy_id="dual_ma",
                    symbol=event.symbol,
                    target_weight=Decimal("0.20"),
                    price=event.close,
                )
            )

    event = _market_event("600519")
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[event],
        strategy_factory=lambda bus: SignalStrategy(bus),
        snapshots={
            ("600519", AssetClass.STOCK): {
                "timestamp": "2026-05-23T10:00:00",
                "source": "akshare",
                "display_name": "贵州茅台",
                "previous_close": 11.5,
                "previous_close_date": "2026-05-22",
            }
        },
    )

    signals = asyncio.run(db.get_latest_signals(limit=5))
    actions = db.get_action_tasks_sync()

    assert signals[0]["strategy_id"] == "dual_ma"
    assert signals[0]["symbol"] == "600519"
    assert signals[0]["direction"] == "buy"
    assert actions[0]["source_signal_id"] == signals[0]["id"]
    assert actions[0]["direction"] == "buy"
    assert actions[0]["title"] == "建议增持 600519"
    assert actions[0]["manual_confirmation_status"] == "awaiting_risk_gate"
    assert db.get_risk_decisions_sync() == []
    assert db.list_manual_orders_sync() == []
    assert db.list_orders_sync() == []


def test_scheduler_action_persistence_failure_leaves_no_execution_side_effects(
    monkeypatch,
    tmp_path,
) -> None:
    failed_action_writes = []

    def configure_database(db: AppDatabase) -> None:
        db.insert_ledger_entry_sync(
            entry_type="cash_deposit",
            timestamp="2026-05-23T09:00:00+08:00",
            amount=100000.0,
            created_at="2026-05-23T09:00:01+08:00",
        )

    def fail_action_persistence(self, **kwargs) -> None:
        failed_action_writes.append(dict(kwargs))
        raise RuntimeError("injected action persistence failure")

    def publish_parallel_events(scheduler) -> None:
        event_bus = scheduler._event_bus
        assert event_bus is not None
        timestamp = datetime(2026, 5, 23, 10, 0)
        event_bus.publish(
            SignalEvent(
                timestamp=timestamp,
                strategy_id="action_write_failure",
                symbol=Symbol("600519"),
                target_weight=Decimal("0.20"),
                price=Decimal("12.5"),
            )
        )
        event_bus.publish(
            OrderIntentEvent(
                timestamp=timestamp,
                intent_id="INTENT-ACTION-WRITE-FAILURE",
                strategy_id="action_write_failure",
                symbol=Symbol("600519"),
                side=OrderSide.BUY,
                target_weight=Decimal("0.20"),
                quantity=Decimal("100"),
                reference_price=Decimal("12.5"),
                asset_class=AssetClass.STOCK,
            )
        )
        event_bus.drain()

    monkeypatch.setattr(
        AppDatabase,
        "upsert_action_task_sync",
        fail_action_persistence,
    )
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[],
        configure_database=configure_database,
        observe_scheduler=publish_parallel_events,
    )

    signals = asyncio.run(db.get_latest_signals(limit=5))
    assert len(failed_action_writes) == 1
    assert len(signals) == 1
    assert signals[0]["strategy_id"] == "action_write_failure"
    assert db.get_action_tasks_sync() == []
    assert db.get_risk_decisions_sync() == []
    assert db.list_manual_orders_sync() == []
    assert db.list_orders_sync() == []


def test_scheduler_discards_strategy_output_created_during_warmup(
    monkeypatch,
    tmp_path,
) -> None:
    class WarmupSignalStrategy:
        def __init__(self, event_bus) -> None:
            self.event_bus = event_bus

        def on_init(self, symbols) -> None:
            pass

        def on_data(self, event) -> None:
            self.event_bus.publish(
                SignalEvent(
                    timestamp=event.timestamp,
                    strategy_id="warmup_only",
                    symbol=event.symbol,
                    target_weight=Decimal("0.20"),
                    price=event.close,
                )
            )

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[],
        strategy_factory=WarmupSignalStrategy,
        warmup_strategy=lambda _self, _manager, strategy: strategy.on_data(
            _market_event("600519")
        ),
    )

    assert asyncio.run(db.get_latest_signals(limit=5)) == []
    assert db.get_action_tasks_sync() == []


def test_scheduler_syncs_default_market_indices_without_strategy_watchlist(
    monkeypatch,
    tmp_path,
):
    class IndexSource:
        def __init__(self) -> None:
            self.calls = []

        def fetch_latest(self, symbol, asset_class):
            self.calls.append((str(symbol), asset_class))
            if asset_class is not AssetClass.INDEX:
                return None
            return {
                "price": 3120.5,
                "volume": "12345",
                "timestamp": "2026-05-23T10:00:00",
                "quote_source": "akshare_index_spot",
                "provider_name": "akshare",
                "display_name": "上证指数",
                "daily_change": "10.5",
                "daily_change_pct": "0.34",
            }

    source = IndexSource()
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        watchlist=[(Symbol("600519"), AssetClass.STOCK)],
        events=[],
        sources={"akshare": source},
    )

    assert source.calls
    assert all(asset_class is AssetClass.INDEX for _, asset_class in source.calls)
    latest = db.get_latest_quote_sync("000001", asset_type="index")
    metadata = db.get_instrument_metadata_sync("000001", "index")
    run = db.list_quote_fetch_runs()[0]

    assert latest is not None
    assert latest["symbol"] == "000001"
    assert latest["asset_type"] == "index"
    assert latest["price"] == 3120.5
    assert latest["change"] == 10.5
    assert latest["change_percent"] == 0.34
    assert latest["captured_reason"] == "scheduler_market_index_sync"
    assert metadata is not None
    assert metadata["display_name"] == "上证指数"
    assert run["symbol_count"] == 1
    assert json.loads(run["metadata_json"])["symbols"] == ["600519"]


@pytest.mark.parametrize("future_quote", [False, True])
def test_index_capture_clock_follows_each_provider_response(
    monkeypatch, tmp_path, future_quote
):
    from server.scheduler import service as scheduler_service

    current = [datetime(2026, 5, 25, 9, 35)]
    received = {}

    class CaptureClock(datetime):
        @classmethod
        def now(cls):
            return current[0]

    class Source:
        def fetch_latest(self, symbol, asset_class):
            current[0] += timedelta(seconds=2)
            received[str(symbol)] = current[0].isoformat()
            return {
                "price": 3120.5,
                "timestamp": (
                    current[0] + timedelta(seconds=int(future_quote))
                ).isoformat(),
                "provider_name": "fixture",
            }

    monkeypatch.setattr(scheduler_service, "datetime", CaptureClock)
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    scheduler = scheduler_service.TradingScheduler(
        _scheduler_config(), FakeBridge(), db=db
    )
    if future_quote:
        with pytest.raises(ValueError, match="later than the authoritative capture"):
            scheduler._sync_default_market_index_quotes(Source())
        assert db.get_latest_quote_sync("000001", asset_type="index") is None
        return

    scheduler._sync_default_market_index_quotes(Source())
    assert len(received) > 1
    for symbol, capture_time in received.items():
        quote = db.get_latest_quote_sync(symbol, asset_type="index")
        assert quote["captured_at"] == capture_time
        assert quote["quote_timestamp"] == capture_time


def test_scheduler_rejects_strategy_order_that_bypasses_pre_trade_gate(
    monkeypatch,
    tmp_path,
):
    class PaperOrderStrategy:
        def __init__(self, event_bus) -> None:
            self.event_bus = event_bus
            self.initialized_symbols = []

        def on_init(self, symbols) -> None:
            self.initialized_symbols = list(symbols)

        def on_data(self, event) -> None:
            self.event_bus.publish(
                OrderEvent(
                    timestamp=event.timestamp,
                    order_id="ORD-SCHED-PAPER-1",
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    order_type=OrderType.MARKET,
                    quantity=Decimal("100"),
                    price=event.close,
                    intent_id="INTENT-SCHED-1",
                    risk_decision_id="RISK-SCHED-1",
                    execution_mode="paper",
                )
            )

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[_market_event("600519", price=Decimal("123.45"))],
        strategy_factory=PaperOrderStrategy,
    )

    assert db.get_order_sync("ORD-SCHED-PAPER-1") is None
    assert db.list_fills_sync(order_id="ORD-SCHED-PAPER-1") == []
    assert db.list_quote_fetch_runs()[0]["status"] == "success"


def test_scheduler_rejects_strategy_intent_outside_action_evidence_boundary(
    monkeypatch,
    tmp_path,
) -> None:
    class IntentStrategy:
        def __init__(self, event_bus) -> None:
            self.event_bus = event_bus

        def on_init(self, symbols) -> None:
            pass

        def on_data(self, event) -> None:
            self.event_bus.publish(
                OrderIntentEvent(
                    timestamp=event.timestamp,
                    intent_id="INTENT-SCHED-GATED-1",
                    strategy_id="gated_strategy",
                    symbol=event.symbol,
                    side=OrderSide.BUY,
                    target_weight=Decimal("0.10"),
                    quantity=Decimal("100"),
                    reference_price=event.close,
                    asset_class=event.asset_class,
                )
            )

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[_market_event("600519", price=Decimal("123.45"))],
        strategy_factory=IntentStrategy,
    )

    assert asyncio.run(db.get_latest_signals(limit=5)) == []
    assert db.get_action_tasks_sync() == []
    assert db.get_risk_decisions_sync() == []
    assert db.list_manual_orders_sync() == []
    assert db.list_orders_sync() == []
    assert db.list_quote_fetch_runs()[0]["status"] == "success"


def test_scheduler_poll_partial_success_records_quote_fetch_run(monkeypatch, tmp_path):
    watchlist = [
        (Symbol("600519"), AssetClass.STOCK),
        (Symbol("600001"), AssetClass.STOCK),
    ]
    strategy = FakeStrategy()
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        watchlist=watchlist,
        events=[_market_event("600519")],
        strategy_factory=lambda _bus: strategy,
    )

    run = db.list_quote_fetch_runs()[0]
    metadata = json.loads(run["metadata_json"])

    assert run["status"] == "partial_success"
    assert run["symbol_count"] == 2
    assert run["success_count"] == 1
    assert run["failure_count"] == 1
    assert metadata["provider_status"] == "partial"
    assert metadata["success_symbols"] == ["600519"]
    assert metadata["failed_symbols"] == ["600001"]
    assert strategy.market_events == []


def test_scheduler_syncs_fund_nav_quotes_before_live_poll(monkeypatch, tmp_path):
    from server import scheduler as scheduler_module

    calls = []

    def fake_refresh_fund_nav_quotes(config, db, watchlist, latest_quotes):
        calls.append(
            {
                "data_source": config.data_source,
                "watchlist": list(watchlist),
                "latest_quotes": dict(latest_quotes),
            }
        )
        return SimpleNamespace(
            refreshed=["019999"],
            skipped=[],
            failed={},
            quotes={
                "019999": {
                    "price": 2.2527,
                    "timestamp": "2026-06-12 15:00",
                    "asset_class": "fund",
                    "quote_source": "eastmoney_fund_estimate",
                    "provider_name": "akshare",
                    "quote_status": "live",
                    "provider_status": "live",
                    "captured_reason": "fund_nav_sync",
                    "nav_date": "2026-06-12",
                }
            },
        )

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        watchlist=[(Symbol("019999"), AssetClass.FUND)],
        events=[],
        fund_nav_sync=fake_refresh_fund_nav_quotes,
        instruments={Symbol("019999"): make_open_end_fund("019999", "示例成长混合C")},
    )

    assert calls == [
        {
            "data_source": "akshare",
            "watchlist": [(Symbol("019999"), InstrumentType.OPEN_END_FUND)],
            "latest_quotes": {},
        }
    ]
    assert db.list_quote_fetch_runs()[0]["status"] == "failed"


def test_scheduler_does_not_send_intraday_fund_estimates_to_strategy(
    monkeypatch, tmp_path
):
    strategy = FakeStrategy()
    observed_runtime_quotes = {}
    stock_event = _market_event("600519", AssetClass.STOCK)
    fund_event = _market_event(
        "019999",
        AssetClass.FUND,
        Decimal("2.2527"),
        InstrumentType.OPEN_END_FUND,
    )

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        watchlist=[
            (Symbol("600519"), AssetClass.STOCK),
            (Symbol("019999"), AssetClass.FUND),
        ],
        events=[stock_event, fund_event],
        instruments={Symbol("019999"): make_open_end_fund("019999", "示例成长混合C")},
        snapshots={
            ("600519", AssetClass.STOCK): {
                "timestamp": "2026-06-12T10:00:00+08:00",
                "quote_source": "fixture_stock",
            },
            ("019999", AssetClass.FUND): {
                "timestamp": "2026-06-12T10:00:00+08:00",
                "quote_source": "sina_fund_estimate",
                "provider_name": "sina",
                "nav_date": "2026-06-11",
            },
        },
        strategy_factory=lambda _bus: strategy,
        observe_scheduler=lambda scheduler: observed_runtime_quotes.update(
            scheduler.latest_quotes
        ),
    )

    assert strategy.market_events == []
    # The quote is still persisted for portfolio display even though strategy skips it.
    latest_fund = db.get_latest_quote_sync("019999", asset_type="fund")
    assert latest_fund is not None
    assert latest_fund["quote_source"] == "sina_fund_estimate"
    runs = db.list_quote_fetch_runs()
    assert len(runs) == 2
    assert all(run["status"] == "success" for run in runs)
    assert {
        run["asset_type"]: json.loads(run["metadata_json"])["quote_status_counts"]
        for run in runs
    } == {"stock": {"live": 1}, "fund": {"estimated": 1}}
    assert set(observed_runtime_quotes) == {"600519", "019999"}
    assert observed_runtime_quotes["600519"]["quote_status"] == "live"
    assert observed_runtime_quotes["019999"]["quote_status"] == "estimated"
    assert observed_runtime_quotes["019999"]["quote_source"] == ("sina_fund_estimate")
    valuation = build_current_valuation_snapshot(db, persist=False)
    assert valuation["quotes"] == []
    assert valuation["metadata"]["current_position_count"] == 0


def test_scheduler_persists_etf_and_numeric_open_end_fund_as_distinct_identities(
    monkeypatch,
    tmp_path,
) -> None:
    etf_event = _market_event("510300", AssetClass.FUND, Decimal("4.25"))
    fund_event = _market_event("019999", AssetClass.FUND, Decimal("1.05"))

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        watchlist=[
            (Symbol("510300"), AssetClass.FUND),
            (Symbol("019999"), AssetClass.FUND),
        ],
        events=[etf_event, fund_event],
        snapshots={
            ("510300", AssetClass.FUND): {
                "timestamp": etf_event.timestamp.isoformat(),
                "quote_source": "fixture_exchange_quote",
                "provider_name": "fixture",
                "previous_close": 4.2,
                "previous_close_date": "2026-05-22",
            },
            ("019999", AssetClass.FUND): {
                "timestamp": fund_event.timestamp.isoformat(),
                "quote_source": "tushare_fund_nav",
                "provider_name": "fixture",
                "nav_date": "2026-05-23",
                "previous_close": 1.04,
                "previous_close_date": "2026-05-22",
            },
        },
        instruments={
            Symbol("510300"): make_etf("510300", "沪深300ETF"),
            Symbol("019999"): make_open_end_fund("019999", "示例混合C"),
        },
    )

    etf_quote = db.get_latest_quote_sync("510300", asset_type="etf")
    fund_quote = db.get_latest_quote_sync(
        "019999",
        asset_type="open_end_fund",
    )
    assert etf_quote is not None
    assert etf_quote["asset_type"] == "etf"
    assert fund_quote is not None
    assert fund_quote["asset_type"] == "open_end_fund"


def test_scheduler_poll_exception_finishes_failed_quote_fetch_run(
    monkeypatch, tmp_path
):
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        poll_error=RuntimeError("provider exploded"),
    )

    run = db.list_quote_fetch_runs()[0]
    latest = db.list_latest_quotes_sync()
    metadata = json.loads(run["metadata_json"])

    assert run["status"] == "failed"
    assert run["finished_at"] is not None
    assert run["success_count"] == 0
    assert run["failure_count"] == 1
    assert run["error_message"] == "provider exploded"
    assert metadata["provider_status"] == "failed"
    assert latest == []


def test_scheduler_blocks_strategy_and_runtime_quote_on_ingestion_stage_failure(
    monkeypatch,
    tmp_path,
) -> None:
    from server import scheduler as scheduler_module

    event = _market_event("600519")
    strategy = FakeStrategy()
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    runtime = _scheduler_runtime()
    holder = {}

    class FakeLiveDataFeed:
        def __init__(
            self,
            source,
            event_bus,
            fallback_source=None,
            prefer_fallback_asset_classes=None,
            snapshot_is_current=None,
        ) -> None:
            pass

        def poll_all(self, current_watchlist):
            holder["scheduler"]._running.clear()
            return [event]

        def get_last_snapshot(self, symbol, asset_class=AssetClass.STOCK):
            return {
                "timestamp": "2026-05-23T10:00:00",
                "source": "akshare",
            }

        def close(self) -> None:
            pass

    def fail_quote_ingestion(_command):
        raise RuntimeError("quote ingestion staging unavailable")

    monkeypatch.setattr(scheduler_module, "LiveDataFeed", FakeLiveDataFeed)
    monkeypatch.setattr(db, "persist_quote_ingestion_sync", fail_quote_ingestion)
    _stub_scheduler_dependencies(
        monkeypatch,
        scheduler_module,
        runtime=runtime,
        strategy_factory=lambda _bus: strategy,
        now=event.timestamp + timedelta(seconds=1),
    )
    scheduler = scheduler_module.TradingScheduler(
        _scheduler_config(),
        FakeBridge(),
        db=db,
    )
    holder["scheduler"] = scheduler
    scheduler._running.set()

    scheduler._run_loop()

    run = db.list_quote_fetch_runs()[0]
    assert run["status"] == "failed"
    assert run["error_message"] == "quote ingestion staging unavailable"
    assert scheduler.latest_quotes == {}
    assert strategy.market_events == []


def test_scheduler_rejects_stale_provider_snapshot_before_publication(
    monkeypatch,
    tmp_path,
) -> None:
    event = _market_event("600519")
    strategy = FakeStrategy()

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[event],
        strategy_factory=lambda _bus: strategy,
        snapshots={
            ("600519", AssetClass.STOCK): {
                "timestamp": event.timestamp.isoformat(),
                "source": "akshare",
            }
        },
        now=event.timestamp + timedelta(hours=1),
    )

    run = db.list_quote_fetch_runs()[0]
    assert run["status"] == "failed"
    assert run["error_message"] == "scheduler quote is stale: 600519"
    assert db.list_quote_snapshots_sync() == []
    assert db.get_latest_quotes_sync() == []
    assert strategy.market_events == []


def test_scheduler_rejects_quote_without_provider_provenance(
    monkeypatch,
    tmp_path,
) -> None:
    event = _market_event("600519")

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[event],
        snapshots={
            ("600519", AssetClass.STOCK): {
                "timestamp": event.timestamp.isoformat(),
            }
        },
    )

    run = db.list_quote_fetch_runs()[0]
    assert run["status"] == "failed"
    assert run["error_message"] == "scheduler quote provenance missing: 600519"
    assert db.get_latest_quotes_sync() == []


def test_scheduler_rejects_unhealthy_provider_snapshot(
    monkeypatch,
    tmp_path,
) -> None:
    event = _market_event("600519")

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        events=[event],
        snapshots={
            ("600519", AssetClass.STOCK): {
                "timestamp": event.timestamp.isoformat(),
                "source": "akshare",
                "provider_status": "error",
            }
        },
    )

    run = db.list_quote_fetch_runs()[0]
    assert run["status"] == "failed"
    assert run["error_message"] == (
        "scheduler quote provider is not healthy: 600519 (error)"
    )
    assert db.get_latest_quotes_sync() == []


def test_scheduler_does_not_materialize_partially_staged_quote_batch(
    monkeypatch,
    tmp_path,
) -> None:
    call_count = 0

    def configure_database(db) -> None:
        original = db.persist_quote_ingestion_sync

        def fail_second_stage(command):
            nonlocal call_count
            call_count += 1
            if call_count == 2:
                raise RuntimeError("second quote staging failed")
            return original(command)

        monkeypatch.setattr(db, "persist_quote_ingestion_sync", fail_second_stage)

    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        watchlist=[
            (Symbol("600519"), AssetClass.STOCK),
            (Symbol("600001"), AssetClass.STOCK),
        ],
        events=[_market_event("600519"), _market_event("600001")],
        configure_database=configure_database,
    )

    run = db.list_quote_fetch_runs()[0]
    assert call_count == 2
    assert run["status"] == "failed"
    assert run["error_message"] == "second quote staging failed"
    assert db.list_quote_snapshots_sync() == []
    assert db.get_latest_quotes_sync() == []


def test_scheduler_backfills_historical_bars_once_per_effective_close_date():
    from server.scheduler import TradingScheduler

    config = _scheduler_config(live_poll_interval=120)
    scheduler = TradingScheduler(config, FakeBridge())
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]
    calls = []

    class FakeManager:
        def get_bars(self, *args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(total_bars=2)

    manager = FakeManager()

    scheduler._maybe_backfill_historical_bars(
        manager,
        now=datetime(2026, 5, 29, 16, 0),
    )
    scheduler._maybe_backfill_historical_bars(
        manager,
        now=datetime(2026, 5, 29, 16, 5),
    )
    scheduler._maybe_backfill_historical_bars(
        manager,
        now=datetime(2026, 5, 30, 10, 0),
    )
    scheduler._maybe_backfill_historical_bars(
        manager,
        now=datetime(2026, 5, 30, 16, 0),
    )

    assert len(calls) == 14
    first_args, first_kwargs = calls[0]
    assert first_args[0] == Symbol("600001")
    assert first_kwargs["frequency"] == BarFrequency.DAILY
    assert first_kwargs["asset_class"] == AssetClass.STOCK
    assert first_kwargs["allow_remote_refresh"] is True
    assert first_kwargs["refresh_ttl_seconds"] == 0
    assert first_kwargs["degrade_to_cache"] is True
    assert first_kwargs["end"].date().isoformat() == "2026-05-29"
    assert calls[7][1]["end"].date().isoformat() == "2026-05-30"


def test_scheduler_backfill_never_refreshes_a_frozen_daily_batch_remotely():
    from server.scheduler import TradingScheduler

    calls = []

    class FrozenStore:
        def get_market_daily_ingestion_receipt(self, **kwargs):
            assert kwargs == {
                "trade_date": "2026-05-29",
                "provider_name": "akshare",
                "verify": True,
            }
            return {"receipt_fingerprint": "sha256:fixture"}

    class FakeManager:
        store = FrozenStore()

        def get_bars(self, *args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(total_bars=1)

    scheduler = TradingScheduler(_scheduler_config(), FakeBridge())
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]
    scheduler._maybe_backfill_historical_bars(
        FakeManager(),
        now=datetime(2026, 5, 29, 16, 0),
    )

    assert len(calls) == 7
    assert calls[0][1]["allow_remote_refresh"] is False


@pytest.mark.parametrize("held", [False, True], ids=["unheld", "held"])
def test_scheduler_post_close_promotes_new_stock_bar_into_current_quote(
    tmp_path,
    held: bool,
    monkeypatch,
):
    from server.scheduler import TradingScheduler

    valuation_now = datetime(2026, 5, 29, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(
        "server.projections.valuation_snapshot.get_shanghai_now",
        lambda now=None: valuation_now,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    db.upsert_latest_quote_sync(
        symbol="600001",
        asset_type="stock",
        price=10.0,
        quote_timestamp="2026-05-28T15:00:00+08:00",
        quote_source="tushare_realtime_quote",
        provider_name="akshare",
        quote_status="confirmed",
    )
    if held:
        db.insert_ledger_entry_sync(
            entry_type="manual_adjustment",
            timestamp="2026-01-01T09:00:00+08:00",
            symbol="600001",
            quantity=100,
            price=10.0,
            asset_class="stock",
            source="internal_fixture",
            source_ref="opening-position-600001",
        )
    published_before = db.publish_current_valuation_snapshot_sync()
    store = DataStore(tmp_path)
    store.save_bars(
        Symbol("600001"),
        BarFrequency.DAILY,
        pd.DataFrame(
            [
                {
                    "timestamp": "2026-05-28T00:00:00",
                    "open": 10.0,
                    "high": 10.1,
                    "low": 9.9,
                    "close": 10.0,
                    "volume": 900,
                }
            ]
        ),
        provider_name="akshare",
        data_source="akshare",
        instrument_type=InstrumentType.STOCK,
    )
    receipt = _ingest_daily_receipt(
        store,
        trade_date="2026-05-29",
        provider_name="akshare",
        closes={"600001": 11.0},
    )

    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]

    assert scheduler._maybe_refresh_post_close_valuation_data(
        SimpleNamespace(store=store), now=datetime(2026, 5, 29, 16, 0)
    )

    publication = db.get_runtime_control_sync("valuation_snapshot_publication")
    current = build_current_valuation_snapshot(db, persist=False)
    latest = db.get_latest_quote_sync("600001", asset_type="stock")
    runs = db.list_quote_fetch_runs(trigger="post_close_market_bar")
    assert publication is not None
    assert publication["snapshot_id"] == current["snapshot_id"]
    if held:
        assert publication["snapshot_id"] != published_before["snapshot_id"]
        assert current["quotes"][0]["quote_source"] == "market_bar_close"
        assert current["quotes"][0]["valuation_price_date"] == "2026-05-29"
        assert current["metadata"]["current_position_count"] == 1
    else:
        assert publication["snapshot_id"] == published_before["snapshot_id"]
        assert current["quotes"] == []
        assert current["metadata"]["current_position_count"] == 0
    assert latest is not None
    assert latest["price"] == 11.0
    assert latest["quote_timestamp"] == "2026-05-29T15:00:00+08:00"
    assert latest["quote_source"] == "market_bar_close"
    assert latest["quote_status"] == "confirmed"
    assert latest["fetch_run_id"] == runs[0]["run_id"]
    assert scheduler.latest_quotes["600001"]["timestamp"] == (
        "2026-05-29T15:00:00+08:00"
    )
    assert len(runs) == 1
    assert runs[0]["status"] == "success"
    metadata = json.loads(runs[0]["metadata_json"])
    assert metadata["receipt_fingerprint"] == receipt["receipt_fingerprint"]
    assert metadata["market_dataset_fingerprint"] == receipt["dataset_fingerprint"]
    assert metadata["calendar_evidence_refs"]


def test_scheduler_post_close_recovers_missing_daily_receipt_from_batch_provider(
    tmp_path,
    monkeypatch,
):
    from server.scheduler import TradingScheduler

    valuation_now = datetime(2026, 5, 29, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    monkeypatch.setattr(
        "server.projections.valuation_snapshot.get_shanghai_now",
        lambda now=None: valuation_now,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    db.upsert_latest_quote_sync(
        symbol="600001",
        asset_type="stock",
        price=10.0,
        quote_timestamp="2026-05-28T15:00:00+08:00",
        quote_source="tushare_realtime_quote",
        provider_name="tushare",
        quote_status="confirmed",
    )
    db.insert_ledger_entry_sync(
        entry_type="manual_adjustment",
        timestamp="2026-01-01T09:00:00+08:00",
        symbol="600001",
        quantity=100,
        price=10.0,
        asset_class="stock",
        source="internal_fixture",
        source_ref="opening-position-600001",
    )

    store = DataStore(tmp_path)
    calls: list[str] = []

    class BatchSource:
        def fetch_market_daily_bars(self, trade_date: str):
            calls.append(trade_date)
            return pd.DataFrame(
                [
                    {
                        "symbol": "600001",
                        "timestamp": "2026-05-29T00:00:00",
                        "open": 10.2,
                        "high": 11.2,
                        "low": 10.1,
                        "close": 11.0,
                        "volume": 1000,
                        "amount": 11000,
                    }
                ]
            )

    manager = SimpleNamespace(
        store=store,
        sources={"tushare": BatchSource()},
    )
    scheduler = TradingScheduler(
        _scheduler_config(data_source="tushare", tushare_token="fixture"),
        FakeBridge(),
        db=db,
    )
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]

    assert (
        store.get_market_daily_ingestion_receipt(
            trade_date="2026-05-29",
            provider_name="tushare",
        )
        is None
    )
    assert scheduler._maybe_refresh_post_close_valuation_data(
        manager,
        now=datetime(2026, 5, 29, 16, 0),
    )

    receipt = store.get_market_daily_ingestion_receipt(
        trade_date="2026-05-29",
        provider_name="tushare",
        verify=True,
    )
    latest = db.get_latest_quote_sync("600001", asset_type="stock")
    assert receipt is not None
    assert receipt["symbols"] == ["600001"]
    assert calls == ["2026-05-29"]
    assert latest is not None
    assert latest["price"] == 11.0
    assert latest["quote_source"] == "market_bar_close"
    assert latest["quote_status"] == "confirmed"

    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            manager,
            now=datetime(2026, 5, 29, 16, 5),
        )
        is False
    )
    assert calls == ["2026-05-29"]


def test_scheduler_post_close_does_not_publish_partial_stock_bar_scope(tmp_path):
    from server.scheduler import TradingScheduler

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    for symbol, price in (("600001", 10.0), ("600002", 20.0)):
        db.upsert_latest_quote_sync(
            symbol=symbol,
            asset_type="stock",
            price=price,
            quote_timestamp="2026-05-28T15:00:00+08:00",
            quote_source="tushare_realtime_quote",
            provider_name="tushare",
            quote_status="confirmed",
        )
    published_before = db.publish_current_valuation_snapshot_sync()
    store = DataStore(tmp_path)

    scheduler = TradingScheduler(
        _scheduler_config(data_source="tushare", tushare_token="fixture"),
        FakeBridge(),
        db=db,
    )
    scheduler._watchlist = [
        (Symbol("600001"), AssetClass.STOCK),
        (Symbol("600002"), AssetClass.STOCK),
    ]

    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            SimpleNamespace(store=store), now=datetime(2026, 5, 29, 16, 0)
        )
        is False
    )
    assert db.get_latest_quote_sync("600001", "stock")["price"] == 10.0
    assert db.get_latest_quote_sync("600002", "stock")["price"] == 20.0
    assert db.list_quote_fetch_runs(trigger="post_close_market_bar") == []
    assert (
        db.get_runtime_control_sync("valuation_snapshot_publication")["snapshot_id"]
        == published_before["snapshot_id"]
    )

    _ingest_daily_receipt(
        store,
        trade_date="2026-05-29",
        provider_name="tushare",
        closes={"600001": 11.0, "600002": 21.0},
    )
    assert scheduler._maybe_refresh_post_close_valuation_data(
        SimpleNamespace(store=store), now=datetime(2026, 5, 29, 16, 5)
    )
    runs = db.list_quote_fetch_runs(trigger="post_close_market_bar")
    assert len(runs) == 1
    assert runs[0]["status"] == "success"
    assert db.get_latest_quote_sync("600001", "stock")["price"] == 11.0
    assert db.get_latest_quote_sync("600002", "stock")["price"] == 21.0

    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            SimpleNamespace(store=store), now=datetime(2026, 5, 29, 16, 10)
        )
        is False
    )
    assert len(db.list_quote_fetch_runs(trigger="post_close_market_bar")) == 1

    snapshots_before_restart = db.list_quote_snapshots_sync()
    restarted = TradingScheduler(
        _scheduler_config(data_source="tushare", tushare_token="fixture"),
        FakeBridge(),
        db=db,
    )
    restarted._watchlist = list(scheduler._watchlist)
    assert restarted._maybe_refresh_post_close_valuation_data(
        SimpleNamespace(store=store), now=datetime(2026, 5, 29, 16, 15)
    )
    assert len(db.list_quote_fetch_runs(trigger="post_close_market_bar")) == 1
    assert db.list_quote_snapshots_sync() == snapshots_before_restart


def test_scheduler_post_close_rejects_drifted_market_daily_receipt(tmp_path):
    from server.scheduler import TradingScheduler

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    db.upsert_latest_quote_sync(
        symbol="600001",
        asset_type="stock",
        price=10.0,
        quote_timestamp="2026-05-28T15:00:00+08:00",
        quote_source="tushare_realtime_quote",
        provider_name="akshare",
        quote_status="confirmed",
    )
    store = DataStore(tmp_path)
    _ingest_daily_receipt(
        store,
        trade_date="2026-05-29",
        provider_name="akshare",
        closes={"600001": 11.0},
    )
    with sqlite3.connect(store._meta_path) as conn:
        conn.execute("""
            UPDATE market_bars SET close = 99
            WHERE symbol = '600001' AND instrument_type = 'stock'
              AND frequency = '1d'
              AND substr(timestamp, 1, 10) = '2026-05-29'
            """)
        conn.commit()

    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]

    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            SimpleNamespace(store=store),
            now=datetime(2026, 5, 29, 16, 0),
        )
        is False
    )
    assert db.get_latest_quote_sync("600001", "stock")["price"] == 10.0
    assert db.list_quote_fetch_runs(trigger="post_close_market_bar") == []


def test_scheduler_post_close_reconciles_new_stock_scope_on_same_trade_date(
    tmp_path,
):
    from server.scheduler import TradingScheduler

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    store = DataStore(tmp_path)
    _ingest_daily_receipt(
        store,
        trade_date="2026-05-29",
        provider_name="akshare",
        closes={"600001": 11.0, "600002": 21.0},
    )
    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]

    assert scheduler._maybe_refresh_post_close_valuation_data(
        SimpleNamespace(store=store),
        now=datetime(2026, 5, 29, 16, 0),
    )
    first_key = scheduler._last_post_close_market_refresh_key
    assert db.get_latest_quote_sync("600001", "stock")["price"] == 11.0
    assert db.get_latest_quote_sync("600002", "stock") is None

    scheduler._watchlist.append((Symbol("600002"), AssetClass.STOCK))
    assert scheduler._maybe_refresh_post_close_valuation_data(
        SimpleNamespace(store=store),
        now=datetime(2026, 5, 29, 16, 5),
    )

    assert scheduler._last_post_close_market_refresh_key != first_key
    assert db.get_latest_quote_sync("600002", "stock")["price"] == 21.0
    runs = db.list_quote_fetch_runs(trigger="post_close_market_bar")
    assert len(runs) == 2
    assert all(run["status"] == "success" for run in runs)


def test_scheduler_post_close_catches_up_latest_verified_close_on_weekend(tmp_path):
    from server.scheduler import TradingScheduler

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    db.upsert_latest_quote_sync(
        symbol="600001",
        asset_type="stock",
        price=10.0,
        quote_timestamp="2026-05-28T15:00:00+08:00",
        quote_source="tushare_realtime_quote",
        provider_name="akshare",
        quote_status="confirmed",
    )
    store = DataStore(tmp_path)
    _ingest_daily_receipt(
        store,
        trade_date="2026-05-29",
        provider_name="akshare",
        closes={"600001": 11.0},
    )
    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]

    assert scheduler._maybe_refresh_post_close_valuation_data(
        SimpleNamespace(store=store),
        now=datetime(2026, 5, 30, 10, 0),
    )
    latest = db.get_latest_quote_sync("600001", "stock")
    assert latest["price"] == 11.0
    assert latest["quote_timestamp"] == "2026-05-29T15:00:00+08:00"


def test_scheduler_post_close_blocks_same_timestamp_authority_conflict(tmp_path):
    from server.scheduler import TradingScheduler

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    db.upsert_latest_quote_sync(
        symbol="600001",
        asset_type="stock",
        price=11.0,
        quote_timestamp="2026-05-29T15:00:00+08:00",
        quote_source="manual_cache",
        provider_name="manual",
        quote_status="confirmed",
    )
    store = DataStore(tmp_path)
    _ingest_daily_receipt(
        store,
        trade_date="2026-05-29",
        provider_name="akshare",
        closes={"600001": 11.0},
    )
    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]

    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            SimpleNamespace(store=store),
            now=datetime(2026, 5, 29, 16, 0),
        )
        is False
    )
    assert db.list_quote_fetch_runs(trigger="post_close_market_bar") == []


@pytest.mark.parametrize("provider", ["tushare", "tencent"])
def test_scheduler_post_close_never_regresses_a_newer_trusted_quote(tmp_path, provider):
    from server.scheduler import TradingScheduler

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    db.upsert_latest_quote_sync(
        symbol="600001",
        asset_type="stock",
        price=12.0,
        quote_timestamp="2026-06-01T10:00:00+08:00",
        quote_source=f"{provider}_realtime_quote",
        provider_name=provider,
        provider_status="live",
        quote_status="live",
    )
    store = DataStore(tmp_path)
    _ingest_daily_receipt(
        store,
        trade_date="2026-05-29",
        provider_name="tushare",
        closes={"600001": 11.0},
    )
    scheduler = TradingScheduler(
        _scheduler_config(data_source="tushare", tushare_token="fixture"),
        FakeBridge(),
        db=db,
    )
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]

    assert scheduler._maybe_refresh_post_close_valuation_data(
        SimpleNamespace(store=store),
        now=datetime(2026, 6, 1, 15, 30),
    )
    latest = db.get_latest_quote_sync("600001", "stock")
    assert latest["price"] == 12.0
    assert latest["quote_timestamp"] == "2026-06-01T10:00:00+08:00"
    assert db.list_quote_fetch_runs(trigger="post_close_market_bar") == []


def test_scheduler_retries_snapshot_publication_without_refetching_bars():
    from server.scheduler import TradingScheduler

    class FlakyPublicationDb:
        def __init__(self) -> None:
            self.calls = 0

        def publish_current_valuation_snapshot_sync(self):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("database temporarily busy")
            return {"snapshot_id": "valuation-recovered"}

    class CountingManager:
        def __init__(self) -> None:
            self.calls = 0

        def get_bars(self, *args, **kwargs):
            self.calls += 1
            return SimpleNamespace(total_bars=1)

    db = FlakyPublicationDb()
    manager = CountingManager()
    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]

    scheduler._maybe_backfill_historical_bars(
        manager,
        now=datetime(2026, 5, 29, 16, 0),
    )
    assert scheduler._pending_valuation_publication_reason is not None

    scheduler._maybe_backfill_historical_bars(
        manager,
        now=datetime(2026, 5, 29, 16, 5),
    )

    assert manager.calls == 7
    assert db.calls == 2
    assert scheduler._pending_valuation_publication_reason is None


def test_scheduler_post_close_valuation_refresh_runs_once_per_trade_date(
    monkeypatch, tmp_path
):
    from server import scheduler as scheduler_module

    config = _scheduler_config(live_poll_interval=120)
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    scheduler = scheduler_module.TradingScheduler(config, FakeBridge(), db=db)
    scheduler._watchlist = [
        (Symbol("600001"), AssetClass.STOCK),
        (Symbol("019999"), AssetClass.FUND),
    ]
    fund_sync_calls = []
    market_sync_calls = []

    def fake_publish(
        self,
        *,
        data_store,
        trade_date,
        calendar_evidence_refs,
        captured_at,
    ):
        market_sync_calls.append((trade_date.isoformat(), captured_at))
        return "fixture-receipt"

    def fake_fund_sync(
        self,
        *,
        confirmation_only=False,
        captured_at=None,
        target_date=None,
    ):
        fund_sync_calls.append((confirmation_only, captured_at, target_date))
        return True

    monkeypatch.setattr(
        scheduler_module.TradingScheduler,
        "_ensure_post_close_market_daily_receipt",
        lambda self, data_manager, **kwargs: True,
    )
    monkeypatch.setattr(
        scheduler_module.TradingScheduler,
        "_publish_post_close_stock_quotes",
        fake_publish,
    )
    monkeypatch.setattr(
        scheduler_module.TradingScheduler,
        "_sync_fund_nav_quotes",
        fake_fund_sync,
    )

    manager = SimpleNamespace(store=object())
    before_cutoff = datetime(2026, 6, 17, 15, 30)
    stock_cutoff = datetime(2026, 6, 17, 16, 0)
    fund_cutoff = datetime(2026, 6, 17, 21, 30)

    assert scheduler._maybe_refresh_post_close_valuation_data(
        manager,
        now=before_cutoff,
    )
    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            manager,
            now=datetime(2026, 6, 17, 15, 35),
        )
        is False
    )
    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            manager,
            now=stock_cutoff,
        )
        is True
    )
    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            manager,
            now=datetime(2026, 6, 17, 16, 30),
        )
        is False
    )
    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            manager,
            now=fund_cutoff,
        )
        is True
    )

    assert fund_sync_calls == [
        (
            True,
            before_cutoff.replace(tzinfo=ZoneInfo("Asia/Shanghai")),
            "2026-06-16",
        ),
        (
            True,
            fund_cutoff.replace(tzinfo=ZoneInfo("Asia/Shanghai")),
            "2026-06-17",
        ),
    ]
    assert [call[0] for call in market_sync_calls] == [
        "2026-06-16",
        "2026-06-17",
    ]


def test_scheduler_retries_fund_confirmation_until_all_targets_persisted(
    monkeypatch,
    tmp_path,
):
    from server import scheduler as scheduler_module
    from server.scheduler import post_close as scheduler_post_close_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    scheduler = scheduler_module.TradingScheduler(
        _scheduler_config(), FakeBridge(), db=db
    )
    scheduler._watchlist = [
        (Symbol("019998"), AssetClass.FUND),
        (Symbol("019999"), AssetClass.FUND),
    ]
    scheduler._instruments = {
        Symbol("019998"): make_open_end_fund("019998", "示例基金 A"),
        Symbol("019999"): make_open_end_fund("019999", "示例基金 B"),
    }
    from server.services.market.calendar import (
        resolve_latest_verified_closed_trading_date,
    )

    resolved = resolve_latest_verified_closed_trading_date(
        db,
        datetime(2026, 6, 17, 21, 30),
    )
    assert resolved is not None
    refresh_identity = scheduler._post_close_market_refresh_identity(
        calendar_evidence_refs=resolved.calendar_evidence_refs,
    )
    scheduler._last_post_close_market_refresh_key = (
        f"akshare:2026-06-17:{refresh_identity}:no_stock_scope"
    )
    calls = []

    def persist_confirmed(symbol: str) -> None:
        db.upsert_latest_quote_sync(
            symbol=symbol,
            asset_type="fund",
            price=2.5,
            quote_timestamp="2026-06-17T20:00:00+08:00",
            quote_source="eastmoney_fund_page",
            provider_name="akshare",
            provider_status="live",
            quote_status="confirmed",
            nav_date="2026-06-17",
        )

    def fake_refresh(
        config,
        database,
        watchlist,
        latest_quotes,
        *,
        confirmation_only=False,
        now=None,
        target_date=None,
    ):
        calls.append((now, target_date))
        persist_confirmed("019998" if len(calls) == 1 else "019999")
        return SimpleNamespace(refreshed=[], skipped=[], failed={}, quotes={})

    monkeypatch.setattr(
        scheduler_post_close_module,
        "refresh_fund_nav_quotes",
        fake_refresh,
    )
    manager = SimpleNamespace(store=DataStore(tmp_path))

    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            manager,
            now=datetime(2026, 6, 17, 21, 30),
        )
        is False
    )
    assert scheduler._last_post_close_fund_nav_refresh_date is None
    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            manager,
            now=datetime(2026, 6, 17, 21, 35),
        )
        is False
    )
    assert scheduler._maybe_refresh_post_close_valuation_data(
        manager,
        now=datetime(2026, 6, 17, 21, 45),
    )
    assert scheduler._last_post_close_fund_nav_refresh_date == "2026-06-17"
    assert (
        scheduler._maybe_refresh_post_close_valuation_data(
            manager,
            now=datetime(2026, 6, 17, 22, 0),
        )
        is False
    )
    assert calls == [
        (
            datetime(2026, 6, 17, 21, 30, tzinfo=ZoneInfo("Asia/Shanghai")),
            "2026-06-17",
        ),
        (
            datetime(2026, 6, 17, 21, 45, tzinfo=ZoneInfo("Asia/Shanghai")),
            "2026-06-17",
        ),
    ]


def test_previous_nav_confirmation_keeps_newer_estimate_without_refetch(
    tmp_path, monkeypatch
):
    from server.scheduler import TradingScheduler
    from server.services.market import fund_nav

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    symbol = Symbol("019998")
    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    scheduler._watchlist = [(symbol, AssetClass.FUND)]
    scheduler._instruments = {symbol: make_open_end_fund(symbol, "示例基金")}
    for day, source, status, price in (
        ("2026-06-17", "eastmoney_fund_page", "confirmed", 2.5),
        ("2026-06-18", "sina_fund_estimate", "estimated", 2.6),
    ):
        db.save_quote_snapshot_sync(
            symbol=symbol,
            asset_class="open_end_fund",
            price=price,
            volume=None,
            timestamp=f"{day}T15:00:00+08:00",
            quote_source=source,
            provider_status="live",
            quote_status=status,
            nav_date="2026-06-17",
        )
    monkeypatch.setattr(
        fund_nav, "_fund_nav_sources", lambda *_: pytest.fail("unnecessary fetch")
    )
    assert scheduler._sync_fund_nav_quotes(
        confirmation_only=True,
        captured_at=datetime(2026, 6, 18, 15, 15),
        target_date="2026-06-17",
    )
    assert db.get_latest_quote_sync(symbol)["quote_status"] == "estimated"
    assert scheduler._latest_quotes[symbol]["price"] == 2.6
    assert not fund_nav.has_confirmed_fund_nav(db, symbol, target_date="2026-06-18")


def test_scheduler_catches_up_previous_trade_date_fund_nav_after_midnight(
    monkeypatch,
    tmp_path,
):
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    scheduler = scheduler_module.TradingScheduler(
        _scheduler_config(), FakeBridge(), db=db
    )
    scheduler._watchlist = [(Symbol("019999"), AssetClass.FUND)]
    calls = []

    def fake_fund_sync(
        self,
        *,
        confirmation_only=False,
        captured_at=None,
        target_date=None,
    ):
        calls.append((confirmation_only, captured_at, target_date))
        return True

    monkeypatch.setattr(
        scheduler_module.TradingScheduler,
        "_sync_fund_nav_quotes",
        fake_fund_sync,
    )

    assert scheduler._maybe_refresh_post_close_valuation_data(
        SimpleNamespace(store=object()),
        now=datetime(2026, 6, 18, 0, 5, tzinfo=ZoneInfo("Asia/Shanghai")),
    )
    assert calls == [
        (
            True,
            datetime(2026, 6, 18, 0, 5, tzinfo=ZoneInfo("Asia/Shanghai")),
            "2026-06-17",
        )
    ]
    assert scheduler._last_post_close_fund_nav_refresh_date == "2026-06-17"


def test_scheduler_reconciles_persisted_close_during_closed_window(
    monkeypatch, tmp_path
):
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    config = _scheduler_config(live_poll_interval=120)
    runtime = _scheduler_runtime(
        watchlist=[(Symbol("600001"), AssetClass.STOCK)],
    )
    market_refresh_calls = []
    stop_waits = []
    now_values = iter(
        [
            datetime(2026, 6, 17, 15, 30),
            datetime(2026, 6, 17, 16, 0),
        ]
    )

    class FakeLiveDataFeed:
        def __init__(
            self,
            source,
            event_bus,
            fallback_source=None,
            prefer_fallback_asset_classes=None,
            snapshot_is_current=None,
        ) -> None:
            pass

        def close(self) -> None:
            pass

    class FakeStopEvent:
        def set(self):
            pass

        def wait(self, timeout=None):
            stop_waits.append(timeout)
            if len(stop_waits) >= 2:
                holder["scheduler"]._running.clear()
            return False

    monkeypatch.setattr(scheduler_module, "LiveDataFeed", FakeLiveDataFeed)
    _stub_scheduler_dependencies(
        monkeypatch,
        scheduler_module,
        runtime=runtime,
        market_open=False,
    )
    monkeypatch.setattr(
        scheduler_module.TradingScheduler,
        "_maybe_refresh_post_close_valuation_data",
        lambda self, data_manager, now=None: market_refresh_calls.append(now),
    )
    monkeypatch.setattr(
        scheduler_module.TradingScheduler,
        "_sync_fund_nav_quotes",
        lambda self: None,
    )

    class FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            current = next(now_values)
            if tz is not None:
                return current.replace(tzinfo=tz)
            return current

    monkeypatch.setattr(scheduler_module, "datetime", FakeDateTime)

    holder = {}
    scheduler = scheduler_module.TradingScheduler(config, FakeBridge(), db=db)
    holder["scheduler"] = scheduler
    scheduler._stop_requested = FakeStopEvent()
    scheduler._running.set()
    scheduler._run_loop()

    assert stop_waits == [30, 30]
    assert market_refresh_calls == [
        datetime(2026, 6, 17, 15, 30),
        datetime(2026, 6, 17, 16, 0),
    ]


def test_scheduler_strategy_warmup_does_not_fetch_remote_bars(monkeypatch):
    from server import scheduler as scheduler_module

    config = _scheduler_config(live_poll_interval=120)
    scheduler = scheduler_module.TradingScheduler(config, FakeBridge())
    scheduler._watchlist = [(Symbol("019999"), AssetClass.FUND)]
    calls = []

    class FakeManager:
        def get_bars(self, *args, **kwargs):
            calls.append((args, kwargs))
            assert kwargs["allow_remote_refresh"] is False
            assert kwargs["degrade_to_cache"] is True
            return []

    monkeypatch.setattr(
        scheduler_module.TradingScheduler,
        "_is_market_open",
        staticmethod(lambda: True),
    )

    scheduler._warmup_strategy(FakeManager(), FakeStrategy())

    assert calls
    assert calls[0][0][0] == Symbol("019999")
    assert calls[0][1]["asset_class"] == AssetClass.FUND


def test_scheduler_runs_controlled_session_pause_callback_fail_closed() -> None:
    from server.scheduler import TradingScheduler

    calls: list[str] = []
    scheduler = TradingScheduler(
        _scheduler_config(),
        FakeBridge(),
        controlled_session_pause_runner=lambda: (
            calls.append("evaluated")
            or {
                "evaluated_count": 1,
                "paused_count": 1,
                "failure_count": 0,
                "broker_submission_enabled": False,
            }
        ),
    )

    result = scheduler._evaluate_controlled_session_pauses()

    assert calls == ["evaluated"]
    assert result is not None and result["paused_count"] == 1
    assert result["broker_submission_enabled"] is False

    scheduler._controlled_session_pause_runner = lambda: (_ for _ in ()).throw(
        RuntimeError("provider unavailable")
    )
    failed = scheduler._evaluate_controlled_session_pauses()
    assert failed == {
        "status": "failed",
        "failure_count": 1,
        "broker_submission_enabled": False,
    }


def test_scheduler_waits_between_poll_iterations(monkeypatch, tmp_path):
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    config = _scheduler_config(live_poll_interval=0.2)
    runtime = _scheduler_runtime(
        watchlist=[(Symbol("600001"), AssetClass.STOCK)],
    )
    calls = []
    feed_closed = threading.Event()

    class FakeLiveDataFeed:
        def __init__(
            self,
            source,
            event_bus,
            fallback_source=None,
            prefer_fallback_asset_classes=None,
            snapshot_is_current=None,
        ) -> None:
            pass

        def poll_all(self, current_watchlist):
            calls.append(tuple(current_watchlist))
            return []

        def close(self) -> None:
            feed_closed.set()

    monkeypatch.setattr(scheduler_module, "LiveDataFeed", FakeLiveDataFeed)
    _stub_scheduler_dependencies(
        monkeypatch,
        scheduler_module,
        runtime=runtime,
    )

    scheduler = scheduler_module.TradingScheduler(config, FakeBridge(), db=db)
    scheduler.start()
    try:
        deadline = time.monotonic() + 1
        while not calls and time.monotonic() < deadline:
            time.sleep(0.01)
        time.sleep(0.05)
    finally:
        scheduler.stop()

    assert calls == [((Symbol("600001"), AssetClass.STOCK),)]
    assert feed_closed.is_set()


def test_scheduler_stop_timeout_blocks_overlapping_worker_generation(
    monkeypatch,
) -> None:
    from server import scheduler as scheduler_module

    entered = threading.Event()
    release = threading.Event()
    scheduler = scheduler_module.TradingScheduler(
        _scheduler_config(),
        FakeBridge(),
    )

    def blocking_loop() -> None:
        entered.set()
        release.wait(timeout=1)

    monkeypatch.setattr(scheduler, "_run_loop", blocking_loop)
    monkeypatch.setattr(
        scheduler_module,
        "_SCHEDULER_STOP_TIMEOUT_SECONDS",
        0.01,
    )

    scheduler.start()
    assert entered.wait(timeout=1)
    worker = scheduler._thread
    assert worker is not None

    scheduler.stop()

    assert scheduler.is_running is True
    assert scheduler._thread is worker
    scheduler.start()
    assert scheduler._thread is worker

    release.set()
    worker.join(timeout=1)
    assert scheduler.is_running is False
    assert scheduler._thread is None


def test_scheduler_worker_failure_clears_reported_liveness(monkeypatch) -> None:
    from server import scheduler as scheduler_module

    finished = threading.Event()
    scheduler = scheduler_module.TradingScheduler(
        _scheduler_config(),
        FakeBridge(),
    )

    def failing_loop() -> None:
        try:
            raise RuntimeError("runtime initialization failed")
        finally:
            finished.set()

    monkeypatch.setattr(scheduler, "_run_loop", failing_loop)

    scheduler.start()
    assert finished.wait(timeout=1)
    deadline = time.monotonic() + 1
    while scheduler.is_running and time.monotonic() < deadline:
        time.sleep(0.01)

    assert scheduler.is_running is False
    assert scheduler._thread is None


def test_scheduler_fails_closed_when_persisted_watchlist_cannot_be_read(
    monkeypatch,
    tmp_path,
    caplog,
) -> None:
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    runtime = _scheduler_runtime(
        watchlist=[(Symbol("600519"), AssetClass.STOCK)],
    )

    def fail_watchlist_read():
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(db, "list_watchlist_assets_sync", fail_watchlist_read)
    _stub_scheduler_dependencies(
        monkeypatch,
        scheduler_module,
        runtime=runtime,
    )
    scheduler = scheduler_module.TradingScheduler(
        _scheduler_config(),
        FakeBridge(),
        db=db,
    )
    scheduler._running.set()
    scheduler.wait_for_scheduler_stop = lambda timeout: scheduler._running.clear()

    scheduler._run_loop()

    assert scheduler.watchlist == []
    assert "Trading scheduler initialization failed; retrying" in caplog.text
    assert "persisted scheduler watchlist could not be restored" in caplog.text


def test_scheduler_fails_closed_on_unknown_persisted_asset_class(
    monkeypatch,
    tmp_path,
    caplog,
) -> None:
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    runtime = _scheduler_runtime(
        watchlist=[(Symbol("600519"), AssetClass.STOCK)],
        data_manager=SimpleNamespace(
            get_instrument=lambda symbol, asset_class: SimpleNamespace(symbol=symbol)
        ),
    )
    monkeypatch.setattr(
        db,
        "list_watchlist_assets_sync",
        lambda: [{"symbol": "BTCUSD", "asset_class": "crypto"}],
    )
    _stub_scheduler_dependencies(
        monkeypatch,
        scheduler_module,
        runtime=runtime,
    )
    scheduler = scheduler_module.TradingScheduler(
        _scheduler_config(),
        FakeBridge(),
        db=db,
    )
    scheduler._running.set()
    scheduler.wait_for_scheduler_stop = lambda timeout: scheduler._running.clear()

    scheduler._run_loop()

    assert scheduler.watchlist == []
    assert "Trading scheduler initialization failed; retrying" in caplog.text
    assert (
        "persisted scheduler watchlist contains unsupported asset class" in caplog.text
    )


def test_scheduler_prefers_persistent_watchlist_over_config_assets(
    monkeypatch, tmp_path
):
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.upsert_watchlist_asset_sync(
        symbol="510300",
        asset_class="etf",
        display_name="沪深300ETF",
    )
    config = _scheduler_config(
        assets=[{"symbol": "600519", "asset_class": "stock"}],
    )
    runtime = _scheduler_runtime(
        watchlist=[(Symbol("600519"), AssetClass.STOCK)],
        instruments={Symbol("600519"): object()},
        data_manager=SimpleNamespace(
            get_instrument_by_type=lambda symbol, instrument_type, **kwargs: make_etf(
                str(symbol), kwargs.get("name") or str(symbol)
            )
        ),
    )
    holder = {}

    class FakeLiveDataFeed:
        def __init__(
            self,
            source,
            event_bus,
            fallback_source=None,
            prefer_fallback_asset_classes=None,
            snapshot_is_current=None,
        ) -> None:
            pass

        def poll_all(self, current_watchlist):
            holder["scheduler"]._running.clear()
            assert current_watchlist == [(Symbol("510300"), AssetClass.FUND)]
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(scheduler_module, "LiveDataFeed", FakeLiveDataFeed)
    _stub_scheduler_dependencies(
        monkeypatch,
        scheduler_module,
        runtime=runtime,
        rebuild_portfolio=lambda config, db, latest_quotes: None,
    )

    scheduler = scheduler_module.TradingScheduler(config, FakeBridge(), db=db)
    holder["scheduler"] = scheduler
    scheduler._running.set()
    scheduler._run_loop()

    assert scheduler.watchlist == [(Symbol("510300"), AssetClass.FUND)]
    assert scheduler.instruments[Symbol("510300")].instrument_type is InstrumentType.ETF


def test_scheduler_adds_ledger_holdings_to_watchlist(monkeypatch, tmp_path):
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.insert_ledger_entry_sync(
        entry_type="trade_buy",
        timestamp="2026-05-29T06:16:00+00:00",
        amount=1980.0,
        symbol="600002",
        direction="buy",
        quantity=100.0,
        price=19.80,
        commission=5.03,
        asset_class="stock",
        note="示例材料买入 1 手",
        source_ref="manual-stock-b-20260110-141600",
    )
    config = _scheduler_config()
    runtime = _scheduler_runtime(
        watchlist=[],
    )
    holder = {}

    class FakeLiveDataFeed:
        def __init__(
            self,
            source,
            event_bus,
            fallback_source=None,
            prefer_fallback_asset_classes=None,
            snapshot_is_current=None,
        ) -> None:
            pass

        def poll_all(self, current_watchlist):
            holder["scheduler"]._running.clear()
            assert current_watchlist == [(Symbol("600002"), AssetClass.STOCK)]
            return []

        def close(self) -> None:
            pass

    monkeypatch.setattr(scheduler_module, "LiveDataFeed", FakeLiveDataFeed)
    _stub_scheduler_dependencies(
        monkeypatch,
        scheduler_module,
        runtime=runtime,
    )

    scheduler = scheduler_module.TradingScheduler(config, FakeBridge(), db=db)
    holder["scheduler"] = scheduler
    scheduler._running.set()
    scheduler._run_loop()

    assert scheduler.watchlist == [(Symbol("600002"), AssetClass.STOCK)]


def test_scheduler_post_close_receipt_candidate_failover(tmp_path):
    from domain.instrument import make_stock
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    store = DataStore(tmp_path)
    config = _scheduler_config()
    scheduler = scheduler_module.TradingScheduler(config, FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]
    scheduler._instruments = {Symbol("600001"): make_stock("600001", "示例股票")}

    class FakeTencentSource:
        pass

    class FakeTushareSource:
        def fetch_market_daily_bars(self, trade_date: str):
            return pd.DataFrame(
                [
                    {
                        "symbol": "600001",
                        "timestamp": f"{trade_date} 15:00:00",
                        "open": 10.0,
                        "high": 10.5,
                        "low": 9.8,
                        "close": 10.2,
                        "volume": 100000.0,
                        "amount": 1020000.0,
                    }
                ]
            )

    data_manager = SimpleNamespace(
        store=store,
        sources={
            "akshare_tencent": FakeTencentSource(),
            "tushare": FakeTushareSource(),
        },
    )

    scheduler._candidate_daily_providers = lambda preferred_provider=None: (
        "akshare_tencent",
        "tushare",
    )

    now = datetime(2026, 6, 17, 16, 5)
    assert (
        scheduler._maybe_refresh_post_close_valuation_data(data_manager, now=now)
        is True
    )

    receipt = store.get_market_daily_ingestion_receipt(
        trade_date="2026-06-17",
        provider_name="tushare",
        verify=True,
    )
    assert receipt is not None
    assert "600001" in receipt["symbols"]

    quotes = db.get_latest_quotes_sync()
    stock_quote = next(q for q in quotes if q["symbol"] == "600001")
    assert stock_quote["price"] == 10.2
    assert stock_quote["quote_status"] == "confirmed"


def test_scheduler_post_close_receipt_scoped_fallback(tmp_path):
    from domain.instrument import make_stock
    from server import scheduler as scheduler_module

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    store = DataStore(tmp_path)
    config = _scheduler_config()
    scheduler = scheduler_module.TradingScheduler(config, FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600001"), AssetClass.STOCK)]
    scheduler._instruments = {Symbol("600001"): make_stock("600001", "示例股票")}

    class FakeTencentSource:
        def fetch_bars(
            self,
            symbol,
            start,
            end,
            frequency=BarFrequency.DAILY,
            asset_class=AssetClass.STOCK,
        ):
            trade_date_str = start.date().isoformat()
            return pd.DataFrame(
                [
                    {
                        "symbol": str(symbol),
                        "timestamp": f"{trade_date_str} 15:00:00",
                        "open": 20.0,
                        "high": 21.0,
                        "low": 19.5,
                        "close": 20.5,
                        "volume": 50000.0,
                        "amount": 1025000.0,
                    }
                ]
            )

    data_manager = SimpleNamespace(
        store=store,
        sources={
            "akshare_tencent": FakeTencentSource(),
        },
    )

    scheduler._candidate_daily_providers = lambda preferred_provider=None: (
        "akshare_tencent",
    )

    now = datetime(2026, 6, 17, 16, 5)
    assert (
        scheduler._maybe_refresh_post_close_valuation_data(data_manager, now=now)
        is True
    )

    receipt = store.get_market_daily_ingestion_receipt(
        trade_date="2026-06-17",
        provider_name="akshare_tencent",
        symbols=["600001"],
        verify=True,
    )
    assert receipt is not None
    assert "600001" in receipt["symbols"]

    quotes = db.get_latest_quotes_sync()
    stock_quote = next(q for q in quotes if q["symbol"] == "600001")
    assert stock_quote["price"] == 20.5
    assert stock_quote["quote_status"] == "confirmed"


def test_stale_open_end_fund_does_not_discard_stock_or_etf_quotes(
    monkeypatch, tmp_path
):
    from dataclasses import replace

    stock = _market_event("600519")
    etf = _market_event("510300", AssetClass.FUND, instrument_type=InstrumentType.ETF)
    fund = replace(
        _market_event(
            "019999", AssetClass.FUND, instrument_type=InstrumentType.OPEN_END_FUND
        ),
        timestamp=stock.timestamp - timedelta(days=1),
    )
    strategy = FakeStrategy()
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        watchlist=[(event.symbol, event.asset_class) for event in (fund, stock, etf)],
        instruments={
            fund.symbol: make_open_end_fund("019999", "样本基金"),
            etf.symbol: make_etf("510300", "样本ETF"),
        },
        snapshots={
            ("019999", AssetClass.FUND): {
                "timestamp": fund.timestamp.isoformat(),
                "quote_source": "sina_fund_estimate",
            }
        },
        events=[fund, stock, etf],
        strategy_factory=lambda _: strategy,
    )
    assert db.get_latest_quote_sync("019999", "open_end_fund") is None
    assert db.get_latest_quote_sync("600519", "stock")["price"] == float(stock.close)
    assert db.get_latest_quote_sync("510300", "etf")["price"] == float(etf.close)
    runs = db.list_quote_fetch_runs()
    assert {
        json.loads(r["metadata_json"])["requested_symbols"][0]: r["status"]
        for r in runs
    } == {
        "019999": "failed",
        "600519": "success",
        "510300": "success",
    }
    assert not strategy.market_events


def test_historical_backfill_uses_verified_close_and_retries_only_incomplete_indices(
    tmp_path,
):
    from server.scheduler import TradingScheduler

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _install_verified_calendar(db)
    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    scheduler._watchlist = [(Symbol("600519"), AssetClass.STOCK)]
    friday = datetime(2026, 5, 29)
    monday = datetime(2026, 6, 1, 12)
    calls = []

    class Manager:
        store = SimpleNamespace(
            get_market_daily_ingestion_receipt=lambda **kwargs: {
                "trade_date": kwargs["trade_date"]
            }
        )

        def get_bars(self, symbol, **kwargs):
            calls.append((str(symbol), kwargs["end"], kwargs["allow_remote_refresh"]))
            old = str(symbol) == "000001" and len(calls) <= 7
            return SimpleNamespace(
                total_bars=10,
                latest_timestamp=friday - timedelta(days=1) if old else friday,
            )

    for minutes in (0, 1, 15, 35):
        scheduler._maybe_backfill_historical_bars(
            Manager(), now=monday + timedelta(minutes=minutes)
        )
    assert calls[0] == ("600519", friday, False)
    assert len(calls) == 8
    assert calls[-1] == ("000001", friday, True)
    assert all(end == friday and remote for _, end, remote in calls[1:])


def test_live_scheduler_requires_a_verified_session_and_observes_revisions(
    tmp_path, monkeypatch
):
    from server.scheduler import TradingScheduler
    from server.services.market import hours

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    scheduler = TradingScheduler(_scheduler_config(), FakeBridge(), db=db)
    here = ZoneInfo("Asia/Shanghai")
    now = datetime(2027, 1, 1, 10, 0, tzinfo=here)
    scheduler._scheduler_clock = lambda: now
    localize = hours.get_shanghai_now
    monkeypatch.setattr(
        hours, "get_shanghai_now", lambda value=None: localize(value or now)
    )
    assert not scheduler.is_market_open
    _install_verified_calendar(db, year=2026)
    _install_verified_calendar(db, year=2027, closed_dates={"2027-01-01"})
    assert not scheduler.is_market_open
    now = datetime(2027, 1, 1, 13, 30, tzinfo=here)
    assert not scheduler.is_market_open
    now = datetime(2027, 1, 4, 1, 30, tzinfo=ZoneInfo("UTC"))
    assert scheduler.is_market_open
    now = datetime(2027, 1, 4, 11, 30, tzinfo=here)
    assert not scheduler.is_market_open
    now = datetime(2027, 1, 4, 13, 0, tzinfo=here)
    assert scheduler.is_market_open
    now = datetime(2027, 1, 4, 15, 0, tzinfo=here)
    assert not scheduler.is_market_open


@pytest.mark.parametrize("day,expected", [(1, False), (4, True)])
def test_verified_calendar_controls_live_polling_without_suppressing_maintenance(
    tmp_path, monkeypatch, day, expected
):
    from server.scheduler import TradingScheduler

    stamp = datetime(2027, 1, day, 13, 20)
    calls = []
    for name in [
        "_sync_fund_nav_quotes",
        "_sync_default_market_index_quotes",
        "_maybe_backfill_historical_bars",
    ]:
        monkeypatch.setattr(
            TradingScheduler,
            name,
            lambda *args, key=name, **kwargs: calls.append(key),
        )

    observed = []
    db = _run_scheduler_once(
        monkeypatch,
        tmp_path,
        now=stamp,
        market_open=None,
        configure_database=lambda db: _install_verified_calendar(
            db, year=2027, closed_dates={"2027-01-01"}
        ),
        events=[replace(_market_event("600519"), timestamp=stamp)],
        observe_scheduler=lambda scheduler: observed.append(
            scheduler.completed_iterations
        ),
    )
    assert observed == [1]
    assert calls == (
        ["_sync_fund_nav_quotes", "_sync_default_market_index_quotes"]
        if expected
        else ["_maybe_backfill_historical_bars"]
    )
    assert [run["trigger"] for run in db.list_quote_fetch_runs()] == (
        ["scheduler_poll"] if expected else []
    )
