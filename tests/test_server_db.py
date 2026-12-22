from __future__ import annotations

import asyncio
import json
import sqlite3
from datetime import datetime
from decimal import Decimal

import pytest

from core.events import OrderIntentEvent, RiskDecisionEvent
from core.types import OrderSide, Symbol
from server.contracts.order_state import (
    ManualOrderStateCommand,
    ManualOrderTicketCommand,
)
from server.db import AppDatabase
from server.persistence.financial_fact_event_payloads import quote_instant_storage_key
from server.persistence.schema_v1 import initialize_v1_baseline_schema


def test_app_database_initializes_quote_fetch_runs_table(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    with sqlite3.connect(tmp_path / "app.db") as conn:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'quote_fetch_runs'
            """).fetchone()
        indexes = {
            row[0]
            for row in conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'index' AND tbl_name = 'quote_fetch_runs'
                """).fetchall()
        }

    assert table is not None
    assert "idx_quote_fetch_runs_started_at" in indexes
    assert "idx_quote_fetch_runs_status" in indexes
    assert "idx_quote_fetch_runs_provider" in indexes


def test_app_database_initializes_valuation_snapshots_table(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    with sqlite3.connect(tmp_path / "app.db") as conn:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'valuation_snapshots'
            """).fetchone()
        indexes = {
            row[0]
            for row in conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'index' AND tbl_name = 'valuation_snapshots'
                """).fetchall()
        }

    assert table is not None
    assert "idx_valuation_snapshots_as_of" in indexes
    assert "idx_valuation_snapshots_trade_date" in indexes
    assert "idx_valuation_snapshots_status" in indexes


def test_app_database_initializes_event_log_table(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    with sqlite3.connect(tmp_path / "app.db") as conn:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'event_log'
            """).fetchone()
        indexes = {
            row[0]
            for row in conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'index' AND tbl_name = 'event_log'
                """).fetchall()
        }

    assert table is not None
    assert "idx_event_log_type_ts" in indexes
    assert "idx_event_log_entity" in indexes
    assert "idx_event_log_source" in indexes


def test_app_database_initializes_orders_table(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    with sqlite3.connect(tmp_path / "app.db") as conn:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'orders'
            """).fetchone()
        indexes = {
            row[0]
            for row in conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'index' AND tbl_name = 'orders'
                """).fetchall()
        }

    assert table is not None
    assert "idx_orders_status_ts" in indexes
    assert "idx_orders_symbol_ts" in indexes
    assert "idx_orders_source" in indexes


def test_app_database_initializes_fills_table(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    with sqlite3.connect(tmp_path / "app.db") as conn:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'fills'
            """).fetchone()
        indexes = {
            row[0]
            for row in conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'index' AND tbl_name = 'fills'
                """).fetchall()
        }

    assert table is not None
    assert "idx_fills_order_ts" in indexes
    assert "idx_fills_symbol_ts" in indexes
    assert "idx_fills_source" in indexes


def test_app_database_initializes_latest_quotes_table(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    with sqlite3.connect(tmp_path / "app.db") as conn:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'latest_quotes'
            """).fetchone()
        indexes = {
            row[0]
            for row in conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'index' AND tbl_name = 'latest_quotes'
                """).fetchall()
        }

    assert table is not None
    assert "idx_latest_quotes_symbol_asset_type" in indexes
    assert "idx_latest_quotes_quote_timestamp" in indexes
    assert "idx_latest_quotes_provider_status" in indexes
    assert "idx_latest_quotes_quote_status" in indexes


def test_app_database_reads_market_bar_close_from_meta_store(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    with sqlite3.connect(tmp_path / "meta.db") as conn:
        conn.execute("""
            CREATE TABLE market_bars (
                symbol TEXT NOT NULL,
                instrument_type TEXT NOT NULL,
                frequency TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                open REAL,
                high REAL,
                low REAL,
                close REAL NOT NULL,
                volume REAL,
                amount REAL,
                identity_provenance TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (symbol, instrument_type, frequency, timestamp)
            )
        """)
        conn.execute(
            """
            INSERT INTO market_bars (
                symbol, instrument_type, frequency, timestamp,
                open, high, low, close, volume, amount,
                identity_provenance, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "600001",
                "stock",
                "1d",
                "2026-06-12T00:00:00",
                9.1,
                9.26,
                9.05,
                9.24,
                1890788.75,
                1737699.868,
                "explicit_canonical",
                "2026-06-14T22:00:00",
                "2026-06-14T22:00:00",
            ),
        )
        conn.commit()

    bar = db.get_latest_market_bar_before_date_sync(
        "600001", "2026-06-13", instrument_type="stock"
    )

    assert bar is not None
    assert bar["trade_date"] == "2026-06-12"
    assert bar["open"] == 9.1
    assert bar["close"] == 9.24
    assert bar["price"] == 9.24

    same_day_bar = db.get_market_bar_on_date_sync(
        "600001", "2026-06-12", instrument_type="stock"
    )

    assert same_day_bar is not None
    assert same_day_bar["trade_date"] == "2026-06-12"
    assert same_day_bar["close"] == 9.24
    assert same_day_bar["price"] == 9.24
    assert (
        db.get_market_bar_on_date_sync("600001", "2026-06-13", instrument_type="stock")
        is None
    )


def test_app_database_initializes_instrument_metadata_table(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    with sqlite3.connect(tmp_path / "app.db") as conn:
        table = conn.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table' AND name = 'instrument_metadata'
            """).fetchone()
        indexes = {
            row[0]
            for row in conn.execute("""
                SELECT name
                FROM sqlite_master
                WHERE type = 'index' AND tbl_name = 'instrument_metadata'
                """).fetchall()
        }

    assert table is not None
    assert "idx_instrument_metadata_symbol_asset_type" in indexes
    assert "idx_instrument_metadata_display_name" in indexes
    assert "idx_instrument_metadata_provider" in indexes


def test_app_database_persists_watchlist_assets(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    created = db.upsert_watchlist_asset_sync(
        symbol="510300",
        asset_class="etf",
        display_name="沪深300ETF",
    )
    updated = db.upsert_watchlist_asset_sync(
        symbol="510300",
        asset_class="etf",
        display_name="沪深300 ETF",
        source="manual",
    )
    seeded = db.seed_watchlist_assets_from_config_sync(
        [{"symbol": "019999", "asset_class": "fund", "display_name": "示例基金"}]
    )
    rows = db.list_watchlist_assets_sync()
    deleted = db.delete_watchlist_asset_sync("510300")

    assert created is not None
    assert updated is not None
    assert updated["id"] == created["id"]
    assert updated["display_name"] == "沪深300 ETF"
    assert seeded == 1
    assert [row["symbol"] for row in rows] == ["510300", "019999"]
    assert rows[0]["instrument_type"] == "etf"
    assert rows[1]["instrument_type"] == "open_end_fund"
    assert rows[1]["identity_provenance"] == "legacy_fund_compatibility"
    assert deleted is True
    assert [row["symbol"] for row in db.list_watchlist_assets_sync()] == ["019999"]


def test_app_database_upserts_and_reads_instrument_metadata(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    created = db.upsert_instrument_metadata_sync(
        symbol="600001",
        asset_type="stock",
        display_name="示例能源",
        provider_symbol="600001",
        exchange="SH",
        market="cn",
        provider_name="akshare",
        source="quote",
        fetched_at="2026-05-29T09:30:00+08:00",
        metadata={"provider_status": "live"},
    )
    updated = db.upsert_instrument_metadata_sync(
        symbol="600001",
        asset_type="stock",
        display_name="示例能源",
        provider_symbol="600001",
        exchange="SH",
        market="cn",
        provider_name="akshare",
        source="quote",
        fetched_at="2026-05-29T09:31:00+08:00",
        metadata={"provider_status": "live", "sequence": 2},
    )
    row = db.get_instrument_metadata_sync("600001", "stock")
    rows = db.list_instrument_metadata_sync()

    with sqlite3.connect(tmp_path / "app.db") as conn:
        count = conn.execute(
            """
            SELECT COUNT(*)
            FROM instrument_metadata
            WHERE symbol = ? AND asset_type = ?
            """,
            ("600001", "stock"),
        ).fetchone()[0]

    assert created is not None
    assert updated is not None
    assert row is not None
    assert count == 1
    assert updated["id"] == created["id"]
    assert updated["created_at"] == created["created_at"]
    assert updated["updated_at"] != created["updated_at"]
    assert row["display_name"] == "示例能源"
    assert row["metadata_json"] == '{"provider_status":"live","sequence":2}'
    assert [item["symbol"] for item in rows] == ["600001"]


def test_app_database_appends_and_lists_domain_events(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    event_id = db.append_event_sync(
        event_type="market.quote.refreshed",
        timestamp="2026-05-23T09:30:00Z",
        entity_type="instrument",
        entity_id="600519",
        source="test",
        source_ref="quote-1",
        payload={"price": Decimal("123.45"), "status": "live"},
    )
    db.append_event_sync(
        event_type="portfolio.snapshot.created",
        timestamp="2026-05-23T09:31:00+08:00",
        entity_type="portfolio",
        entity_id="default",
        source="test",
        source_ref="snapshot-1",
        payload={"cash": 1000},
    )

    all_events = db.list_events_sync()
    quote_events = db.list_events_sync(event_type="market.quote.refreshed")
    instrument_events = db.list_events_sync(
        entity_type="instrument",
        entity_id="600519",
    )

    assert event_id == 1
    assert [event["event_type"] for event in all_events] == [
        "portfolio.snapshot.created",
        "market.quote.refreshed",
    ]
    assert quote_events[0]["source_ref"] == "quote-1"
    assert json.loads(quote_events[0]["payload_json"]) == {
        "price": "123.45",
        "status": "live",
    }
    assert instrument_events == quote_events


def test_app_database_upserts_and_reads_latest_quote(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    db.upsert_latest_quote_sync(
        symbol="600519",
        asset_type="stock",
        price=123.45,
        volume=1000.0,
        quote_timestamp="2026-05-23T09:30:00+08:00",
        quote_source="akshare",
        provider_name="akshare",
        provider_status="live",
        quote_status="live",
        captured_at="2026-05-23T09:30:01+08:00",
        captured_reason="manual_or_route_refresh",
        metadata={"provider_status": "live"},
    )
    first = db.get_latest_quote_sync("600519", asset_type="stock")

    db.upsert_latest_quote_sync(
        symbol="600519",
        asset_type="stock",
        price=124.0,
        previous_close=122.5,
        change=1.5,
        change_percent=0.012245,
        volume=1200.0,
        turnover=500000.0,
        quote_timestamp="2026-05-23T09:31:00+08:00",
        quote_source="akshare",
        provider_name="akshare",
        provider_status="live",
        quote_status="live",
        captured_at="2026-05-23T09:31:01+08:00",
        captured_reason="scheduler_poll",
        nav_date="2026-05-23",
        metadata={"provider_status": "live", "sequence": 2},
    )
    updated = db.get_latest_quote_sync("600519", asset_type="stock")
    events = db.list_events_sync(
        event_type="market.quote.refreshed",
        entity_type="instrument",
        entity_id="600519",
    )

    with sqlite3.connect(tmp_path / "app.db") as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM latest_quotes WHERE symbol = ? AND asset_type = ?",
            ("600519", "stock"),
        ).fetchone()[0]

    assert first is not None
    assert updated is not None
    assert count == 1
    assert updated["id"] == first["id"]
    assert updated["created_at"] == first["created_at"]
    assert updated["updated_at"] != first["updated_at"]
    assert updated["price"] == 124.0
    assert updated["previous_close"] == 122.5
    assert updated["captured_reason"] == "scheduler_poll"
    assert updated["metadata_json"] == '{"provider_status":"live","sequence":2}'
    assert [event["source"] for event in events] == ["latest_quotes", "latest_quotes"]
    assert events[0]["source_ref"] == str(updated["id"])
    assert json.loads(events[0]["payload_json"]) == {
        "asset_type": "stock",
        "captured_at": "2026-05-23T09:31:01+08:00",
        "captured_reason": "scheduler_poll",
        "change": 1.5,
        "change_percent": 0.012245,
        "metadata": {"provider_status": "live", "sequence": 2},
        "nav_date": "2026-05-23",
        "fetch_run_id": None,
        "previous_close": 122.5,
        "price": 124.0,
        "provider_name": "akshare",
        "provider_status": "live",
        "quote_id": updated["id"],
        "quote_source": "akshare",
        "quote_status": "live",
        "quote_timestamp": "2026-05-23T09:31:00+08:00",
        "stale_reason": None,
        "symbol": "600519",
        "turnover": 500000.0,
        "volume": 1200.0,
    }


def test_app_database_latest_quote_default_read_fails_closed_on_ambiguous_identity(
    tmp_path,
):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    db.upsert_latest_quote_sync(
        symbol="510300",
        asset_type="stock",
        price=3.9,
        quote_timestamp="2026-05-23T09:30:00+08:00",
        captured_at="2026-05-23T09:30:01+08:00",
    )
    db.upsert_latest_quote_sync(
        symbol="510300",
        asset_type="fund",
        price=4.0,
        quote_timestamp="2026-05-23T09:31:00+08:00",
        captured_at="2026-05-23T09:31:01+08:00",
    )

    quote = db.get_latest_quote_sync("510300")

    assert quote is None
    assert db.get_latest_quote_sync("510300", "stock")["price"] == 3.9
    assert db.get_latest_quote_sync("510300", "open_end_fund")["price"] == 4.0


def test_app_database_lists_latest_quotes_by_quote_timestamp(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    db.upsert_latest_quote_sync(
        symbol="600519",
        asset_type="stock",
        price=123.45,
        quote_timestamp="2026-05-23T09:30:00+08:00",
        captured_at="2026-05-23T09:30:01+08:00",
    )
    db.upsert_latest_quote_sync(
        symbol="510300",
        asset_type="fund",
        price=4.0,
        quote_timestamp="2026-05-23T09:31:00+08:00",
        captured_at="2026-05-23T09:31:01+08:00",
    )

    rows = db.list_latest_quotes_sync()

    assert [row["symbol"] for row in rows] == ["510300", "600519"]


def test_app_database_records_quote_fetch_run_lifecycle(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    row_id = db.create_quote_fetch_run(
        run_id="quote-run-1",
        started_at="2026-05-23T09:30:00+08:00",
        trigger="manual_refresh",
        provider="akshare",
        asset_type="stock",
        symbol_count=3,
        status="running",
        metadata={"symbols": ["600519", "510300"]},
    )

    created = db.get_quote_fetch_run("quote-run-1")
    assert row_id > 0
    assert created is not None
    assert created["run_id"] == "quote-run-1"
    assert created["finished_at"] is None
    assert created["status"] == "running"
    assert created["provider"] == "akshare"
    assert json.loads(created["metadata_json"]) == {
        "symbols": ["600519", "510300"],
        "quote_ingestion_contract": "staged_until_atomic_quote_publication.v1",
    }

    db.finish_quote_fetch_run(
        run_id="quote-run-1",
        finished_at="2026-05-23T09:30:03+08:00",
        status="completed",
        success_count=2,
        failure_count=1,
        cache_hit_count=1,
        error_message="1 symbol timed out",
        metadata={"elapsed_ms": 3000},
    )

    finished = db.get_quote_fetch_run("quote-run-1")
    assert finished is not None
    assert finished["finished_at"] == "2026-05-23T09:30:03+08:00"
    assert finished["success_count"] == 2
    assert finished["failure_count"] == 1
    assert finished["cache_hit_count"] == 1
    assert finished["status"] == "completed"
    assert finished["error_message"] == "1 symbol timed out"
    finished_metadata = json.loads(finished["metadata_json"])
    assert finished_metadata["elapsed_ms"] == 3000
    assert finished_metadata["symbols"] == ["600519", "510300"]
    assert (
        finished_metadata["quote_ingestion_contract"]
        == "staged_until_atomic_quote_publication.v1"
    )
    assert "quote_publication_completion_fingerprint" in finished_metadata

    events = db.list_events_sync(entity_type="task_run", entity_id="quote-run-1")

    assert [event["event_type"] for event in events] == [
        "task_run.completed",
        "task_run.started",
    ]
    assert events[0]["source"] == "quote_fetch_runs"
    assert events[0]["source_ref"] == "quote-run-1"
    assert json.loads(events[0]["payload_json"]) == {
        "asset_type": "stock",
        "cache_hit_count": 1,
        "error_message": "1 symbol timed out",
        "failure_count": 1,
        "finished_at": "2026-05-23T09:30:03+08:00",
        "metadata": finished_metadata,
        "provider": "akshare",
        "run_id": "quote-run-1",
        "started_at": "2026-05-23T09:30:00+08:00",
        "status": "completed",
        "success_count": 2,
        "symbol_count": 3,
        "trigger": "manual_refresh",
    }


def test_app_database_lists_recent_quote_fetch_runs(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    db.create_quote_fetch_run(
        run_id="quote-run-older",
        started_at="2026-05-23T09:30:00+08:00",
        trigger="scheduler",
        status="completed",
    )
    db.create_quote_fetch_run(
        run_id="quote-run-newer",
        started_at="2026-05-23T09:31:00+08:00",
        trigger="manual_refresh",
        status="running",
    )

    db.create_quote_fetch_run(
        run_id="quote-run-same-start",
        started_at="2026-05-23T09:31:00+08:00",
        trigger="scheduler",
        status="running",
    )

    rows = db.list_quote_fetch_runs()
    assert [row["run_id"] for row in rows] == [
        "quote-run-same-start",
        "quote-run-newer",
        "quote-run-older",
    ]
    assert db.list_quote_fetch_runs(limit=1) == rows[:1]
    assert db.list_quote_fetch_runs(limit=1, trigger="manual_refresh") == rows[1:2]
    assert db.list_quote_fetch_runs(limit=0) == []


def test_app_database_filters_quote_fetch_runs(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    db.create_quote_fetch_run(
        run_id="manual-akshare-success",
        started_at="2026-05-23T09:32:00+08:00",
        trigger="manual_refresh",
        provider="akshare",
        status="success",
    )
    db.create_quote_fetch_run(
        run_id="scheduler-akshare-failed",
        started_at="2026-05-23T09:31:00+08:00",
        trigger="scheduler_poll",
        provider="akshare",
        status="failed",
    )
    db.create_quote_fetch_run(
        run_id="manual-tushare-success",
        started_at="2026-05-23T09:30:00+08:00",
        trigger="manual_refresh",
        provider="tushare",
        status="success",
    )

    assert [
        row["run_id"] for row in db.list_quote_fetch_runs(trigger="manual_refresh")
    ] == ["manual-akshare-success", "manual-tushare-success"]
    assert [row["run_id"] for row in db.list_quote_fetch_runs(status="failed")] == [
        "scheduler-akshare-failed"
    ]
    assert [row["run_id"] for row in db.list_quote_fetch_runs(provider="tushare")] == [
        "manual-tushare-success"
    ]
    assert [
        row["run_id"]
        for row in db.list_quote_fetch_runs(
            trigger="manual_refresh",
            status="success",
            provider="akshare",
        )
    ] == ["manual-akshare-success"]


def test_app_database_rejects_duplicate_quote_fetch_run_id(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    db.create_quote_fetch_run(
        run_id="quote-run-1",
        started_at="2026-05-23T09:30:00+08:00",
        trigger="manual_refresh",
        status="running",
    )

    try:
        db.create_quote_fetch_run(
            run_id="quote-run-1",
            started_at="2026-05-23T09:31:00+08:00",
            trigger="manual_refresh",
            status="running",
        )
    except sqlite3.IntegrityError:
        pass
    else:
        raise AssertionError("duplicate quote fetch run_id should be rejected")


def test_app_database_persists_latest_quote_snapshot(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.save_quote_snapshot_sync(
        symbol="600519",
        asset_class="stock",
        price=123.45,
        volume=6789.0,
        timestamp="2026-04-18T09:35:00",
        quote_source="akshare",
        provider_name="akshare",
        quote_status="live",
        provider_status="live",
        captured_reason="test_refresh",
        nav_date="2026-04-18",
    )
    quote = db.get_latest_quotes_sync()[0]
    events = db.list_events_sync(
        event_type="market.quote.snapshot.recorded",
        entity_type="instrument",
        entity_id="600519",
    )

    assert quote is not None
    assert quote["symbol"] == "600519"
    assert quote["price"] == 123.45
    assert quote["asset_class"] == "stock"
    assert quote["quote_source"] == "akshare"
    assert quote["provider_name"] == "akshare"
    assert quote["quote_status"] == "live"
    assert quote["captured_reason"] == "test_refresh"
    assert quote["nav_date"] == "2026-04-18"
    assert len(events) == 1
    assert events[0]["source"] == "quote_snapshots"
    assert events[0]["source_ref"] == "1"
    assert json.loads(events[0]["payload_json"]) == {
        "asset_class": "stock",
        "captured_reason": "test_refresh",
        "fetch_run_id": None,
        "identity_provenance": "explicit_canonical",
        "instrument_type": "stock",
        "nav_date": "2026-04-18",
        "price": 123.45,
        "provider_name": "akshare",
        "provider_status": "live",
        "quote_source": "akshare",
        "quote_status": "live",
        "snapshot_id": 1,
        "stale_reason": None,
        "symbol": "600519",
        "timestamp": "2026-04-18T09:35:00",
        "volume": 6789.0,
    }


def test_app_database_selects_latest_quote_by_normalized_instant(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    observations = [
        (100.0, "2026-04-18T01:38:00Z"),
        (101.0, "2026-04-18T09:39:00+08:00"),
        (102.0, "2026-04-18T09:40:00+08:00"),
        (103.0, "not-a-timestamp"),
    ]
    for price, timestamp in observations:
        db.save_quote_snapshot_sync(
            symbol="600519",
            asset_class="stock",
            price=price,
            volume=None,
            timestamp=timestamp,
        )
    db.save_quote_snapshot_sync(
        symbol="000001",
        asset_class="index",
        price=3500.0,
        volume=None,
        timestamp="2026-04-18T09:41:00+08:00",
    )

    latest = db.get_latest_quotes_sync()

    assert [row["symbol"] for row in latest] == ["000001", "600519"]
    assert latest[1]["price"] == 102.0
    assert "quote_rank" not in latest[1]


def test_app_database_rejects_latest_quote_conflict_at_write_boundary(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.save_quote_snapshot_sync(
        symbol="600519",
        asset_class="stock",
        price=102.0,
        volume=1000.0,
        timestamp="2026-04-18T09:40:00+08:00",
    )

    with pytest.raises(ValueError, match="conflict at the same timestamp"):
        db.save_quote_snapshot_sync(
            symbol="600519",
            asset_class="stock",
            price=103.0,
            volume=1000.0,
            timestamp="2026-04-18T01:40:00Z",
        )

    recent = db.get_recent_quote_snapshots_sync("600519", limit=10)
    latest = db.get_latest_quote_sync("600519", asset_type="stock")
    assert len(recent) == 1
    assert latest is not None and latest["price"] == 102.0


def test_app_database_quote_snapshots_remain_append_only_with_latest_quote(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    for minute, price in (("30", 123.45), ("31", 124.0)):
        db.save_quote_snapshot_sync(
            symbol="600519",
            asset_class="stock",
            price=price,
            volume=1000.0,
            timestamp=f"2026-05-23T09:{minute}:00+08:00",
            quote_source="akshare",
            provider_name="akshare",
            quote_status="live",
            provider_status="live",
            captured_reason="test_refresh",
        )

    recent = db.get_recent_quote_snapshots_sync("600519", limit=10)
    latest = db.list_latest_quotes_sync()

    assert len(recent) == 2
    assert len(latest) == 1
    assert latest[0]["price"] == 124.0


def test_current_quote_readers_ignore_large_superseded_history(
    monkeypatch,
    tmp_path,
):
    from server.persistence import financial_facts_quotes as quote_facts

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.upsert_latest_quote_sync(
        symbol="600519",
        asset_type="stock",
        price=99.0,
        quote_timestamp="2026-08-28T15:00:00+08:00",
        captured_at="2026-08-28T15:00:01+08:00",
        quote_source="materialized_test",
    )
    old_timestamp = "2026-06-16T15:00:00+08:00"
    with sqlite3.connect(db.path) as conn:
        conn.executemany(
            """
            INSERT INTO quote_snapshots (
                symbol, asset_class, price, volume, timestamp, created_at,
                quote_instant_utc
            ) VALUES ('600519', 'stock', ?, NULL, ?, ?, ?)
            """,
            (
                (
                    10.0 + observation_id / 1000,
                    old_timestamp,
                    old_timestamp,
                    quote_instant_storage_key(old_timestamp),
                )
                for observation_id in range(2_000)
            ),
        )
        conn.commit()
    db.init_sync()

    statements: list[str] = []
    connect = sqlite3.connect

    def traced_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(quote_facts.sqlite3, "connect", traced_connect)

    current = db.get_latest_quote_sync("600519", asset_type="stock")
    current_rows = db.list_latest_quotes_sync()
    startup_rows = db.get_latest_quotes_sync()
    async_current = asyncio.run(db.get_latest_quote("600519", instrument_type="stock"))

    assert current is not None and current["price"] == 99.0
    assert [row["price"] for row in current_rows] == [99.0]
    assert [row["price"] for row in startup_rows] == [99.0]
    assert async_current is not None
    assert async_current["price"] == 99.0
    assert async_current["asset_class"] == "stock"
    assert async_current["timestamp"] == "2026-08-28T15:00:00+08:00"
    history_selects = [
        " ".join(statement.lower().split())
        for statement in statements
        if "from quote_snapshots" in statement.lower()
    ]
    assert history_selects
    assert set(history_selects) == {"select coalesce(max(id), 0) from quote_snapshots"}


def test_recent_quote_history_is_limited_in_canonical_sql_order(
    monkeypatch,
    tmp_path,
):
    from server.persistence import financial_facts_quotes as quote_facts

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    rows = (
        (10.0, "2026-08-28T07:00:00Z"),
        (9.0, "2026-08-28T14:59:00+08:00"),
        (10.0, "2026-08-28T15:00:00+08:00"),
        (8.0, "2026-06-16T15:00:00+08:00"),
    )
    with sqlite3.connect(db.path) as conn:
        conn.executemany(
            """
            INSERT INTO quote_snapshots (
                symbol, asset_class, price, volume, timestamp, created_at,
                quote_instant_utc
            ) VALUES ('600519', 'stock', ?, NULL, ?, ?, ?)
            """,
            (
                (
                    price,
                    timestamp,
                    timestamp,
                    quote_instant_storage_key(timestamp),
                )
                for price, timestamp in rows
            ),
        )
        conn.commit()

    statements: list[str] = []
    connect = sqlite3.connect

    def traced_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(statements.append)
        return connection

    monkeypatch.setattr(quote_facts.sqlite3, "connect", traced_connect)

    recent = db.get_recent_quote_snapshots_sync("600519", limit=2)

    assert [row["id"] for row in recent] == [3, 1]
    assert [row["timestamp"] for row in recent] == [
        "2026-08-28T15:00:00+08:00",
        "2026-08-28T07:00:00Z",
    ]
    history_selects = [
        " ".join(statement.lower().split())
        for statement in statements
        if "from quote_snapshots" in statement.lower()
    ]
    assert len(history_selects) == 1
    assert "order by quote_instant_utc desc, id desc" in history_selects[0]
    assert "limit 2" in history_selects[0]


def test_startup_quote_reconciliation_rejects_latest_instant_conflict(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    with sqlite3.connect(db.path) as conn:
        conn.executemany(
            """
            INSERT INTO quote_snapshots (
                symbol, asset_class, price, volume, timestamp, created_at,
                quote_instant_utc
            ) VALUES ('600519', 'stock', ?, NULL, ?, ?, ?)
            """,
            (
                (
                    10.0,
                    "2026-08-28T15:00:00+08:00",
                    "2026-08-28T15:00:01+08:00",
                    quote_instant_storage_key("2026-08-28T15:00:00+08:00"),
                ),
                (
                    10.1,
                    "2026-08-28T07:00:00Z",
                    "2026-08-28T15:00:02+08:00",
                    quote_instant_storage_key("2026-08-28T07:00:00Z"),
                ),
            ),
        )
        conn.commit()

    with pytest.raises(ValueError, match="conflict at the newest timestamp"):
        db.init_sync()
    with pytest.raises(RuntimeError, match="checkpoint does not cover audit history"):
        db.get_latest_quote_sync("600519", asset_type="stock")
    with sqlite3.connect(db.path) as conn:
        assert conn.execute("SELECT COUNT(*) FROM latest_quotes").fetchone()[0] == 0


def test_startup_quote_reconciliation_ignores_superseded_conflict(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    with sqlite3.connect(db.path) as conn:
        rows = (
            (10.0, "2026-06-16T15:00:00+08:00"),
            (10.1, "2026-06-16T07:00:00Z"),
            (11.0, "2026-08-28T15:00:00+08:00"),
        )
        conn.executemany(
            """
            INSERT INTO quote_snapshots (
                symbol, asset_class, price, volume, timestamp, created_at,
                quote_instant_utc
            ) VALUES ('600519', 'stock', ?, NULL, ?, ?, ?)
            """,
            (
                (
                    price,
                    timestamp,
                    timestamp,
                    quote_instant_storage_key(timestamp),
                )
                for price, timestamp in rows
            ),
        )
        conn.commit()

    db.init_sync()
    restored = db.get_latest_quotes_sync()
    materialized = db.get_latest_quote_sync("600519", asset_type="stock")

    assert [row["price"] for row in restored] == [11.0]
    assert materialized is not None and materialized["price"] == 11.0


def test_app_database_portfolio_snapshots_append_portfolio_events(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    positions_json = '[{"symbol":"600519","quantity":10,"market_value":1234.5}]'
    allocation_json = '{"stock":0.8,"cash":0.2}'
    db.save_portfolio_snapshot_sync(
        cash=5000.0,
        total_equity=6234.5,
        positions_json=positions_json,
        allocation_json=allocation_json,
    )
    events = db.list_events_sync(
        event_type="portfolio.snapshot.created",
        entity_type="portfolio",
        entity_id="default",
    )

    with sqlite3.connect(tmp_path / "app.db") as conn:
        conn.row_factory = sqlite3.Row
        snapshot = conn.execute("SELECT * FROM portfolio_snapshots").fetchone()

    assert snapshot is not None
    assert snapshot["cash"] == 5000.0
    assert snapshot["total_equity"] == 6234.5
    assert snapshot["positions_json"] == positions_json
    assert snapshot["allocation_json"] == allocation_json
    assert len(events) == 1
    assert events[0]["source"] == "portfolio_snapshots"
    assert events[0]["source_ref"] == str(snapshot["id"])
    assert json.loads(events[0]["payload_json"]) == {
        "allocation": {"cash": 0.2, "stock": 0.8},
        "cash": 5000.0,
        "portfolio_id": "default",
        "positions": [
            {
                "market_value": 1234.5,
                "quantity": 10,
                "symbol": "600519",
            }
        ],
        "snapshot_id": snapshot["id"],
        "timestamp": snapshot["timestamp"],
        "total_equity": 6234.5,
    }


def test_app_database_persists_action_tasks_and_status_updates(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    db.upsert_action_task_sync(
        source_signal_id=11,
        symbol="600519",
        title="建议增持 600519",
        detail="dual_ma 触发，目标仓位 20%",
        direction="buy",
        urgency="high",
        target_weight=0.2,
        price=123.45,
        strategy_id="dual_ma",
        timestamp="2026-04-18T09:35:00",
        asset_class="stock",
    )

    pending = asyncio.run(db.get_action_tasks(statuses=["pending"]))
    assert len(pending) == 1
    assert pending[0]["status"] == "pending"
    assert pending[0]["symbol"] == "600519"

    updated = asyncio.run(db.update_action_task_status(pending[0]["id"], "deferred"))
    assert updated is not None
    assert updated["status"] == "deferred"

    deferred = asyncio.run(db.get_action_tasks(statuses=["deferred"]))
    assert len(deferred) == 1
    assert deferred[0]["source_signal_id"] == 11

    events = db.list_events_sync(
        entity_type="action_task", entity_id=str(pending[0]["id"])
    )
    assert [event["event_type"] for event in events] == [
        "task.action.status_changed",
        "task.action.created",
    ]
    assert events[0]["source"] == "action_tasks"
    assert events[0]["source_ref"] == str(pending[0]["id"])
    assert json.loads(events[0]["payload_json"]) == {
        "asset_class": "stock",
        "detail": "dual_ma 触发，目标仓位 20%",
        "direction": "buy",
        "price": 123.45,
        "source_signal_id": 11,
        "status": "deferred",
        "strategy_id": "dual_ma",
        "symbol": "600519",
        "target_weight": 0.2,
        "task_id": pending[0]["id"],
        "timestamp": "2026-04-18T09:35:00",
        "title": "建议增持 600519",
        "urgency": "high",
    }
    assert json.loads(events[1]["payload_json"]) == {
        "asset_class": "stock",
        "detail": "dual_ma 触发，目标仓位 20%",
        "direction": "buy",
        "price": 123.45,
        "source_signal_id": 11,
        "status": "pending",
        "strategy_id": "dual_ma",
        "symbol": "600519",
        "target_weight": 0.2,
        "task_id": pending[0]["id"],
        "timestamp": "2026-04-18T09:35:00",
        "title": "建议增持 600519",
        "urgency": "high",
    }


def test_app_database_research_notes_append_research_events(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    note_id = asyncio.run(
        db.add_research_note(
            symbol="600519",
            asset_class="stock",
            entry_kind="note",
            title="Earnings read-through",
            content="Margin trend improving.",
            priority="high",
            event_date="2026-05-23",
        )
    )

    events = db.list_events_sync(
        event_type="research.note.created",
        entity_type="instrument",
        entity_id="600519",
    )

    assert note_id == 1
    assert len(events) == 1
    assert events[0]["source"] == "market_research_notes"
    assert events[0]["source_ref"] == "1"
    assert json.loads(events[0]["payload_json"]) == {
        "asset_class": "stock",
        "content": "Margin trend improving.",
        "entry_kind": "note",
        "event_date": "2026-05-23",
        "note_id": 1,
        "priority": "high",
        "symbol": "600519",
        "title": "Earnings read-through",
    }


def test_app_database_persists_risk_decision_audit(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    intent = OrderIntentEvent(
        timestamp=datetime(2026, 4, 18, 14, 50),
        intent_id="INTENT-1",
        strategy_id="dual_ma",
        symbol=Symbol("600519"),
        side=OrderSide.BUY,
        target_weight=Decimal("0.20"),
        quantity=Decimal("100"),
        reference_price=Decimal("123.45"),
        reason="unit test",
    )
    decision = RiskDecisionEvent(
        timestamp=intent.timestamp,
        decision_id="RISK-1",
        intent_id=intent.intent_id,
        passed=False,
        symbol=intent.symbol,
        side=intent.side,
        reasons=["single-symbol weight exceeded"],
        severity="warning",
    )

    db.save_risk_decision_sync(intent=intent, decision=decision)
    rows = db.get_risk_decisions_sync()
    events = db.list_events_sync(
        event_type="risk.signal.recorded",
        entity_type="risk_signal",
        entity_id="RISK-1",
    )

    assert len(rows) == 1
    assert rows[0]["decision_id"] == "RISK-1"
    assert rows[0]["intent_id"] == "INTENT-1"
    assert rows[0]["passed"] == 0
    assert rows[0]["symbol"] == "600519"
    assert len(events) == 1
    assert events[0]["source"] == "risk_decisions"
    assert events[0]["source_ref"] == "RISK-1"
    assert json.loads(events[0]["payload_json"]) == {
        "decision": {
            "decision_id": "RISK-1",
            "intent_id": "INTENT-1",
            "passed": False,
            "reasons": ["single-symbol weight exceeded"],
            "severity": "warning",
            "side": "buy",
            "symbol": "600519",
            "timestamp": "2026-04-18T14:50:00",
        },
        "intent": {
            "intent_id": "INTENT-1",
            "quantity": "100",
            "reason": "unit test",
            "reference_price": "123.45",
            "side": "buy",
            "strategy_id": "dual_ma",
            "symbol": "600519",
            "target_weight": "0.20",
            "timestamp": "2026-04-18T14:50:00",
        },
        "risk_decision_id": rows[0]["id"],
    }


def test_app_database_lists_signal_journal_entries(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.save_signal_sync(
        timestamp="2026-04-18T09:30:00",
        strategy_id="dual_ma",
        symbol="600519",
        direction="buy",
        target_weight=0.2,
        price=123.45,
        asset_class="stock",
    )
    db.upsert_action_task_sync(
        source_signal_id=1,
        symbol="600519",
        title="建议增持 600519",
        detail="dual_ma 触发，目标仓位 20%",
        direction="buy",
        urgency="high",
        target_weight=0.2,
        price=123.45,
        strategy_id="dual_ma",
        timestamp="2026-04-18T09:30:00",
        asset_class="stock",
    )
    intent = OrderIntentEvent(
        timestamp=datetime(2026, 4, 18, 14, 50),
        intent_id="INTENT-1",
        strategy_id="dual_ma",
        symbol=Symbol("600519"),
        side=OrderSide.BUY,
        target_weight=Decimal("0.20"),
        quantity=Decimal("100"),
        reference_price=Decimal("123.45"),
        source_signal_id="1",
        reason="journal test",
    )
    decision = RiskDecisionEvent(
        timestamp=intent.timestamp,
        decision_id="RISK-1",
        intent_id=intent.intent_id,
        passed=False,
        symbol=intent.symbol,
        side=intent.side,
        reasons=["max position weight exceeded"],
        severity="warning",
    )
    db.save_risk_decision_sync(intent=intent, decision=decision)

    journal = db.list_signal_journal_sync()

    assert len(journal) == 1
    entry = journal[0]
    assert entry["signal"]["id"] == 1
    assert entry["signal"]["symbol"] == "600519"
    assert entry["action_task"]["status"] == "pending"
    assert entry["risk_decision"]["decision_id"] == "RISK-1"
    assert entry["risk_decision"]["passed"] is False
    assert entry["latest_event"]["event_type"] == "risk.signal.recorded"


def test_app_database_enriches_action_tasks_with_latest_risk_decision(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.save_signal_sync(
        timestamp="2026-04-18T09:30:00",
        strategy_id="dual_ma",
        symbol="600519",
        direction="buy",
        target_weight=0.2,
        price=123.45,
        asset_class="stock",
    )
    db.upsert_action_task_sync(
        source_signal_id=1,
        symbol="600519",
        title="建议增持 600519",
        detail="dual_ma 触发，目标仓位 20%",
        direction="buy",
        urgency="high",
        target_weight=0.2,
        price=123.45,
        strategy_id="dual_ma",
        timestamp="2026-04-18T09:30:00",
        asset_class="stock",
    )
    intent = OrderIntentEvent(
        timestamp=datetime(2026, 4, 18, 14, 50),
        intent_id="INTENT-1",
        strategy_id="dual_ma",
        symbol=Symbol("600519"),
        side=OrderSide.BUY,
        target_weight=Decimal("0.20"),
        quantity=Decimal("100"),
        reference_price=Decimal("123.45"),
        source_signal_id="1",
        reason="action queue test",
    )
    db.save_risk_decision_sync(
        intent=intent,
        decision=RiskDecisionEvent(
            timestamp=intent.timestamp,
            decision_id="RISK-BLOCKED",
            intent_id=intent.intent_id,
            passed=False,
            symbol=intent.symbol,
            side=intent.side,
            reasons=["max position weight exceeded"],
            severity="warning",
        ),
    )

    tasks = db.get_action_tasks_sync()

    assert len(tasks) == 1
    assert tasks[0]["risk_decision_id"] == "RISK-BLOCKED"
    assert tasks[0]["risk_gate_passed"] is False
    assert tasks[0]["risk_gate_severity"] == "warning"
    assert tasks[0]["risk_gate_reasons"] == ["max position weight exceeded"]
    assert tasks[0]["risk_gate_status"] == "blocked"
    assert tasks[0]["manual_confirmation_required"] is True
    assert tasks[0]["manual_confirmation_status"] == "blocked_by_risk_gate"
    assert "Risk gate blocked" in tasks[0]["manual_confirmation_reason"]


def test_app_database_marks_passed_action_task_ready_for_manual_confirmation(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.save_signal_sync(
        timestamp="2026-04-18T09:30:00",
        strategy_id="dual_ma",
        symbol="510300",
        direction="buy",
        target_weight=0.2,
        price=4.56,
        asset_class="fund",
    )
    db.upsert_action_task_sync(
        source_signal_id=1,
        symbol="510300",
        title="建议增持 510300",
        detail="dual_ma 触发，目标仓位 20%",
        direction="buy",
        urgency="high",
        target_weight=0.2,
        price=4.56,
        strategy_id="dual_ma",
        timestamp="2026-04-18T09:30:00",
        asset_class="fund",
    )
    intent = OrderIntentEvent(
        timestamp=datetime(2026, 4, 18, 14, 50),
        intent_id="INTENT-PASSED",
        strategy_id="dual_ma",
        symbol=Symbol("510300"),
        side=OrderSide.BUY,
        target_weight=Decimal("0.20"),
        quantity=Decimal("1000"),
        reference_price=Decimal("4.56"),
        source_signal_id="1",
        reason="manual confirmation readiness test",
    )
    db.save_risk_decision_sync(
        intent=intent,
        decision=RiskDecisionEvent(
            timestamp=intent.timestamp,
            decision_id="RISK-PASSED",
            intent_id=intent.intent_id,
            passed=True,
            symbol=intent.symbol,
            side=intent.side,
            reasons=[],
            severity="info",
        ),
    )

    tasks = db.get_action_tasks_sync()

    assert len(tasks) == 1
    assert tasks[0]["risk_gate_status"] == "passed"
    assert tasks[0]["manual_confirmation_required"] is True
    assert tasks[0]["manual_confirmation_status"] == "ready_for_manual_confirmation"
    assert "manual confirmation is required" in tasks[0]["manual_confirmation_reason"]


def test_app_database_marks_action_task_without_risk_decision_not_checked(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.save_signal_sync(
        timestamp="2026-04-18T09:30:00",
        strategy_id="dual_ma",
        symbol="510300",
        direction="buy",
        target_weight=0.2,
        price=4.56,
        asset_class="fund",
    )
    db.upsert_action_task_sync(
        source_signal_id=1,
        symbol="510300",
        title="建议增持 510300",
        detail="dual_ma 触发，目标仓位 20%",
        direction="buy",
        urgency="high",
        target_weight=0.2,
        price=4.56,
        strategy_id="dual_ma",
        timestamp="2026-04-18T09:30:00",
        asset_class="fund",
    )

    tasks = db.get_action_tasks_sync()

    assert len(tasks) == 1
    assert tasks[0]["risk_decision_id"] is None
    assert tasks[0]["risk_gate_passed"] is None
    assert tasks[0]["risk_gate_status"] == "not_checked"
    assert tasks[0]["manual_confirmation_required"] is True
    assert tasks[0]["manual_confirmation_status"] == "awaiting_risk_gate"
    assert "Risk gate has not produced" in tasks[0]["manual_confirmation_reason"]


def test_app_database_ledger_entries_append_portfolio_events(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    entry_id = db.insert_ledger_entry_sync(
        entry_type="trade_buy",
        timestamp="2026-04-18T09:35:00+08:00",
        symbol="600519",
        direction="buy",
        quantity=10.0,
        price=123.45,
        commission=1.23,
        asset_class="stock",
        source="manual",
        source_ref="trade-1",
        note="unit test trade",
    )
    events = db.list_events_sync(
        event_type="portfolio.ledger_entry.recorded",
        entity_type="portfolio",
        entity_id="default",
    )

    assert len(events) == 1
    assert events[0]["source"] == "ledger_entries"
    assert events[0]["source_ref"] == str(entry_id)
    assert json.loads(events[0]["payload_json"]) == {
        "amount": 1234.5,
        "asset_class": "stock",
        "commission": 1.23,
        "direction": "buy",
        "entry_id": entry_id,
        "entry_type": "trade_buy",
        "gross_amount": 1234.5,
        "net_cash_impact": -1235.73,
        "note": "unit test trade",
        "price": 123.45,
        "quantity": 10.0,
        "source": "manual",
        "source_ref": "trade-1",
        "symbol": "600519",
        "timestamp": "2026-04-18T01:35:00+00:00",
    }


def test_app_database_manual_orders_append_order_events(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    db.save_signal_sync(
        timestamp="2026-04-18T14:49:00",
        strategy_id="fixture",
        symbol="600519",
        direction="buy",
        target_weight=0.1,
        price=123.45,
        asset_class="stock",
    )
    db.upsert_action_task_sync(
        source_signal_id=1,
        symbol="600519",
        title="fixture action",
        detail="manual order event fixture",
        direction="buy",
        urgency="normal",
        target_weight=0.1,
        price=123.45,
        strategy_id="fixture",
        timestamp="2026-04-18T14:49:00",
        asset_class="stock",
    )
    action_id = int(db.get_action_tasks_sync(limit=1)[0]["id"])
    created = db.create_manual_order_ticket_sync(
        ManualOrderTicketCommand(
            idempotency_key="manual-ticket:action:1",
            action_id=action_id,
            expected_action_status="pending",
            order_id="ORD-1",
            timestamp="2026-04-18T14:50:00",
            symbol="600519",
            side="buy",
            order_type="market",
            quantity=100.0,
            price=123.45,
            asset_class="stock",
            intent_id="INTENT-1",
            risk_decision_id="RISK-1",
            source_ref=str(action_id),
            payload={"reason": "unit test", "action_id": action_id},
        )
    )
    db.transition_manual_order_sync(
        ManualOrderStateCommand(
            idempotency_key="manual-order:ORD-1:confirm",
            order_id="ORD-1",
            expected_from="pending_confirm",
            to_status="confirmed",
            note="operator approved",
            action_id=action_id,
            expected_action_status="pending_manual_confirmation",
            action_to_status="acted",
        )
    )
    events = db.list_events_sync(entity_type="order", entity_id="ORD-1")

    assert created["id"] > 0
    assert [(event["event_type"], event["source"]) for event in events] == [
        ("order.status_changed", "orders"),
        ("order.status_changed", "manual_orders"),
        ("order.recorded", "orders"),
        ("order.submitted", "manual_orders"),
    ]
    manual_status_payload = json.loads(events[1]["payload_json"])
    assert manual_status_payload["note"] == "operator approved"
    assert manual_status_payload["status"] == "confirmed"
    assert manual_status_payload["payload"]["reason"] == "unit test"
    assert manual_status_payload["command_identity"]["command_type"] == (
        "manual_order_ticket.transition"
    )
    assert db.get_order_sync("ORD-1")["status"] == "confirmed"
    assert db.get_action_task_sync(action_id)["status"] == "acted"


def test_app_database_exactly_replays_order_and_rejects_fact_drift(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    row_id = db.record_order_sync(
        order_id="ORD-1",
        timestamp="2026-04-18T14:50:00",
        symbol="600519",
        side="buy",
        order_type="market",
        quantity=100.0,
        price=123.45,
        asset_class="stock",
        intent_id="INTENT-1",
        risk_decision_id="RISK-1",
        execution_mode="manual",
        status="pending_confirm",
        source="manual_orders",
        source_ref="ORD-1",
        payload={"reason": "unit test"},
    )
    updated_id = db.record_order_sync(
        order_id="ORD-1",
        timestamp="2026-04-18T14:50:00",
        symbol="600519",
        side="buy",
        order_type="market",
        quantity=100.0,
        price=123.45,
        asset_class="stock",
        intent_id="INTENT-1",
        risk_decision_id="RISK-1",
        execution_mode="manual",
        status="pending_confirm",
        source="manual_orders",
        source_ref="ORD-1",
        payload={"reason": "unit test"},
    )
    with pytest.raises(ValueError, match="fact payload changed"):
        db.record_order_sync(
            order_id="ORD-1",
            timestamp="2026-04-18T14:50:01",
            symbol="600519",
            side="buy",
            order_type="market",
            quantity=100.0,
            price=123.46,
            asset_class="stock",
            intent_id="INTENT-1",
            risk_decision_id="RISK-1",
            execution_mode="manual",
            status="submitted",
            source="manual_orders",
            source_ref="ORD-1",
            payload={"reason": "resubmitted"},
        )

    order = db.get_order_sync("ORD-1")
    orders = db.list_orders_sync(status="pending_confirm")
    events = db.list_events_sync(entity_type="order", entity_id="ORD-1")

    assert updated_id == row_id
    assert len(orders) == 1
    assert order == orders[0]
    assert order["order_id"] == "ORD-1"
    assert order["status"] == "pending_confirm"
    assert order["price"] == 123.45
    assert order["source"] == "manual_orders"
    assert order["source_ref"] == "ORD-1"
    assert json.loads(order["payload_json"]) == {"reason": "unit test"}
    assert [event["event_type"] for event in events] == ["order.recorded"]
    assert json.loads(events[0]["payload_json"]) == {
        "asset_class": "stock",
        "execution_mode": "manual",
        "intent_id": "INTENT-1",
        "order_id": "ORD-1",
        "order_row_id": row_id,
        "order_type": "market",
        "payload": {"reason": "unit test"},
        "price": 123.45,
        "quantity": 100.0,
        "risk_decision_id": "RISK-1",
        "side": "buy",
        "source": "manual_orders",
        "source_ref": "ORD-1",
        "status": "pending_confirm",
        "symbol": "600519",
        "timestamp": "2026-04-18T14:50:00",
    }


def test_app_database_updates_order_status_and_appends_status_event(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    row_id = db.record_order_sync(
        order_id="ORD-1",
        timestamp="2026-04-18T14:50:00",
        symbol="600519",
        side="buy",
        order_type="market",
        quantity=100.0,
        price=123.45,
        asset_class="stock",
        intent_id="INTENT-1",
        risk_decision_id="RISK-1",
        execution_mode="manual",
        status="pending_confirm",
        source="manual_orders",
        source_ref="ORD-1",
        payload={"reason": "unit test"},
    )

    updated = db.update_order_status_sync(
        order_id="ORD-1",
        status="confirmed",
        note="operator approved",
    )
    missing = db.update_order_status_sync(
        order_id="MISSING",
        status="confirmed",
        note="ignored",
    )
    events = db.list_events_sync(entity_type="order", entity_id="ORD-1")

    assert missing is None
    assert updated is not None
    assert updated["status"] == "confirmed"
    assert [event["event_type"] for event in events] == [
        "order.status_changed",
        "order.recorded",
    ]
    assert json.loads(events[0]["payload_json"]) == {
        "asset_class": "stock",
        "execution_mode": "manual",
        "intent_id": "INTENT-1",
        "note": "operator approved",
        "order_id": "ORD-1",
        "order_row_id": row_id,
        "order_type": "market",
        "payload": {"reason": "unit test"},
        "price": 123.45,
        "quantity": 100.0,
        "risk_decision_id": "RISK-1",
        "side": "buy",
        "source": "manual_orders",
        "source_ref": "ORD-1",
        "status": "confirmed",
        "symbol": "600519",
        "timestamp": "2026-04-18T14:50:00",
    }


def test_app_database_exactly_replays_fill_and_rejects_fact_drift(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    row_id = db.record_fill_sync(
        fill_id="FILL-1",
        order_id="ORD-1",
        timestamp="2026-04-18T14:50:03",
        symbol="600519",
        side="buy",
        fill_price=123.46,
        fill_quantity=100.0,
        commission=5.0,
        slippage=1.0,
        asset_class="stock",
        execution_mode="paper",
        provider_name="simulated",
        broker_order_id="SIM-ORD-1",
        source="simulated_execution",
        source_ref="SIM-FILL-1",
        metadata={"latency_ms": 12},
    )
    updated_id = db.record_fill_sync(
        fill_id="FILL-1",
        order_id="ORD-1",
        timestamp="2026-04-18T14:50:03",
        symbol="600519",
        side="buy",
        fill_price=123.46,
        fill_quantity=100.0,
        commission=5.0,
        slippage=1.0,
        asset_class="stock",
        execution_mode="paper",
        provider_name="simulated",
        broker_order_id="SIM-ORD-1",
        source="simulated_execution",
        source_ref="SIM-FILL-1",
        metadata={"latency_ms": 12},
    )
    with pytest.raises(ValueError, match="numeric fact changed"):
        db.record_fill_sync(
            fill_id="FILL-1",
            order_id="ORD-1",
            timestamp="2026-04-18T14:50:03",
            symbol="600519",
            side="buy",
            fill_price=123.47,
            fill_quantity=100.0,
            commission=5.0,
            slippage=1.0,
            asset_class="stock",
            execution_mode="paper",
            provider_name="simulated",
            broker_order_id="SIM-ORD-1",
            source="simulated_execution",
            source_ref="SIM-FILL-1",
            metadata={"latency_ms": 12},
        )

    fill = db.get_fill_sync("FILL-1")
    fills = db.list_fills_sync(order_id="ORD-1")
    events = db.list_events_sync(entity_type="fill", entity_id="FILL-1")

    assert updated_id == row_id
    assert len(fills) == 1
    assert fill == fills[0]
    assert fill["fill_id"] == "FILL-1"
    assert fill["order_id"] == "ORD-1"
    assert fill["fill_price"] == 123.46
    assert fill["source"] == "simulated_execution"
    assert fill["source_ref"] == "SIM-FILL-1"
    assert json.loads(fill["metadata_json"]) == {"latency_ms": 12}
    assert [event["event_type"] for event in events] == ["order.fill.recorded"]
    assert json.loads(events[0]["payload_json"]) == {
        "asset_class": "stock",
        "broker_order_id": "SIM-ORD-1",
        "commission": 5.0,
        "execution_mode": "paper",
        "fill_id": "FILL-1",
        "fill_price": 123.46,
        "fill_quantity": 100.0,
        "fill_row_id": row_id,
        "metadata": {"latency_ms": 12},
        "order_id": "ORD-1",
        "provider_name": "simulated",
        "side": "buy",
        "slippage": 1.0,
        "source": "simulated_execution",
        "source_ref": "SIM-FILL-1",
        "symbol": "600519",
        "timestamp": "2026-04-18T14:50:03",
    }


def test_app_database_persists_backtest_metrics_and_cost_summary_json(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    result_id = asyncio.run(
        db.save_backtest_result(
            config_json="{}",
            initial_cash=100000.0,
            final_equity=110000.0,
            total_return=0.1,
            sharpe=1.2,
            max_dd=0.08,
            equity_curve_json="[]",
            annual_return=0.12,
            sortino=1.8,
            win_rate=0.55,
            duration_days=252,
            metrics_json='{"calmar": 1.5}',
            cost_summary_json='{"total_commission": 12.3}',
        )
    )

    row = asyncio.run(db.get_backtest_result(result_id))

    assert row is not None
    assert row["metrics_json"] == '{"calmar": 1.5}'
    assert row["cost_summary_json"] == '{"total_commission": 12.3}'


def test_app_database_migrates_full_fill_clearance_to_terminal_outcome_schema(
    tmp_path,
) -> None:
    db_path = tmp_path / "legacy-clearance.db"
    with sqlite3.connect(db_path) as conn:
        # Start from the frozen v1 baseline so the legacy clearance references
        # real parent facts. The migration under test changes only clearance shape.
        initialize_v1_baseline_schema(conn)
        conn.execute("DROP TABLE controlled_submission_reconciliation_clearances")
        conn.execute("""
            CREATE TABLE controlled_submission_reconciliation_clearances (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                clearance_id TEXT NOT NULL UNIQUE,
                clearance_fingerprint TEXT NOT NULL UNIQUE,
                submit_intent_id TEXT NOT NULL UNIQUE,
                submit_fingerprint TEXT NOT NULL,
                order_id TEXT NOT NULL UNIQUE,
                broker_order_id TEXT NOT NULL,
                review_reconciliation_run_id TEXT NOT NULL,
                review_reconciliation_item_id INTEGER NOT NULL,
                broker_evidence_fingerprint TEXT NOT NULL,
                account_truth_import_run_id TEXT NOT NULL,
                account_truth_file_fingerprint TEXT NOT NULL,
                account_truth_source_fingerprint TEXT NOT NULL,
                clearance_reconciliation_run_id TEXT NOT NULL UNIQUE,
                operator_id TEXT NOT NULL,
                operator_approval_id TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status = 'cleared'),
                fill_count INTEGER NOT NULL CHECK(fill_count > 0),
                fill_quantity TEXT NOT NULL,
                cleared_at_epoch_ms INTEGER NOT NULL,
                cleared_at TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """)
        conn.execute(
            """
            INSERT INTO oms_orders (
                order_id, intent_key, symbol, side, asset_class, quantity,
                order_type, limit_price, status, broker_submission_enabled,
                source, source_ref, payload_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "OMS-legacy-clearance",
                "legacy-clearance-intent",
                "510300",
                "buy",
                "fund",
                100,
                "market",
                None,
                "submitted",
                0,
                "legacy-fixture",
                "legacy-clearance-1",
                "{}",
                "2026-07-13T00:00:00+00:00",
                "2026-07-13T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO controlled_broker_submit_intents (
                submit_intent_id, submit_fingerprint, order_id, order_fingerprint,
                confirmation_id, dossier_fingerprint, gateway_id,
                gateway_verification_fingerprint, release_evidence_id,
                release_evidence_fingerprint, client_order_id, operator_id,
                operator_approval_id, status, broker_order_id, broker_status,
                prepared_at_epoch_ms, prepared_at, payload_json, result_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "b" * 64,
                "c" * 64,
                "OMS-legacy-clearance",
                "2" * 64,
                "legacy-confirmation",
                "3" * 64,
                "legacy-gateway",
                "4" * 64,
                "legacy-release",
                "5" * 64,
                "legacy-client-order",
                "legacy-operator",
                "1" * 64,
                "submitted",
                "BROKER-legacy-clearance",
                "submitted",
                1,
                "2026-07-13T00:00:00+00:00",
                "{}",
                "{}",
                "2026-07-13T00:00:00+00:00",
                "2026-07-13T00:00:00+00:00",
            ),
        )
        conn.execute(
            """
            INSERT INTO controlled_submission_reconciliation_clearances (
                clearance_id, clearance_fingerprint, submit_intent_id,
                submit_fingerprint, order_id, broker_order_id,
                review_reconciliation_run_id, review_reconciliation_item_id,
                broker_evidence_fingerprint, account_truth_import_run_id,
                account_truth_file_fingerprint,
                account_truth_source_fingerprint,
                clearance_reconciliation_run_id, operator_id,
                operator_approval_id, status, fill_count, fill_quantity,
                cleared_at_epoch_ms, cleared_at, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-clearance-1",
                "a" * 64,
                "b" * 64,
                "c" * 64,
                "OMS-legacy-clearance",
                "BROKER-legacy-clearance",
                "legacy-review-run",
                1,
                "d" * 64,
                "legacy-import-run",
                "e" * 64,
                "f" * 64,
                "legacy-clearance-run",
                "legacy-operator",
                "1" * 64,
                "cleared",
                1,
                "100",
                1,
                "2026-07-13T00:00:00+00:00",
                "{}",
                "2026-07-13T00:00:00+00:00",
            ),
        )
        conn.commit()

    AppDatabase(db_path).init_sync()

    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        migrated = conn.execute(
            "SELECT * FROM controlled_submission_reconciliation_clearances"
        ).fetchone()
        schema_sql = conn.execute("""
            SELECT sql FROM sqlite_master
            WHERE type = 'table'
              AND name = 'controlled_submission_reconciliation_clearances'
            """).fetchone()[0]

    assert migrated is not None
    assert migrated["clearance_id"] == "legacy-clearance-1"
    assert migrated["terminal_status"] == "filled"
    assert migrated["cancelled_quantity"] == "0"
    assert migrated["lifecycle_observation_id"] == ""
    assert "CHECK(fill_count >= 0)" in schema_sql
