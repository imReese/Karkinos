from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from core.types import BarFrequency, InstrumentType
from data.store import DataStore
from server.db import AppDatabase
from server.services.market.market_universe_automation import (
    MARKET_UNIVERSE_AUTOMATION_SCHEMA_VERSION,
    MarketUniverseAutomationService,
    validate_market_universe_automation_payload,
    verified_trading_dates,
)
from server.services.market.market_universe_coverage import StockSessionStatus
from server.services.market.market_universe_truth import (
    normalize_a_share_members,
)


class _Source:
    def __init__(self) -> None:
        self.calls = 0
        self.daily_calls: list[str] = []
        self.partial_day: str | None = None

    def list_symbols(self):
        self.calls += 1
        return [f"{600000 + index:06d}" for index in range(1_000)]

    def list_symbol_metadata(self):
        self.calls += 1
        return [
            {
                "symbol": symbol,
                "display_name": f"示例股票{symbol}",
                "provider_symbol": f"{symbol}.SH",
                "provider_name": "unit_fixture",
                "source": "stock_master",
            }
            for symbol in [f"{600000 + index:06d}" for index in range(1_000)]
        ]

    def fetch_market_daily_bars(self, trade_date: str) -> pd.DataFrame:
        self.daily_calls.append(trade_date)
        symbols = self.list_symbols()
        if trade_date == self.partial_day:
            symbols = symbols[:-1]
        self.calls -= 1
        return pd.DataFrame(
            {
                "symbol": symbols,
                "timestamp": [pd.Timestamp(trade_date)] * len(symbols),
                "open": [10.0] * len(symbols),
                "high": [10.1] * len(symbols),
                "low": [9.9] * len(symbols),
                "close": [10.0] * len(symbols),
                "volume": [1_000_000] * len(symbols),
                "amount": [10_000_000] * len(symbols),
            }
        )


def _verified_calendar(db: AppDatabase) -> None:
    trading_dates = pd.bdate_range(end="2026-08-21", periods=80)
    trading_date_values = {
        market_date.date().isoformat() for market_date in trading_dates
    }
    current = date(2026, 1, 1)
    calendar_days = []
    while current.year == 2026:
        market_date = current.isoformat()
        is_trading_day = market_date in trading_date_values
        calendar_days.append(
            {
                "date": market_date,
                "is_trading_day": is_trading_day,
                "day_type": "trading" if is_trading_day else "closed",
                "reason_code": (
                    "scheduled_trading_day" if is_trading_day else "scheduled_closed"
                ),
            }
        )
        current += timedelta(days=1)
    source_fingerprint = "c" * 64
    db.upsert_market_calendar_snapshot_sync(
        {
            "exchange": "SSE",
            "year": 2026,
            "provider": "unit_fixture",
            "status": "available",
            "trading_day_count": len(trading_date_values),
            "closed_day_count": len(calendar_days) - len(trading_date_values),
            "source_fingerprint": source_fingerprint,
            "days": calendar_days,
            "limitations": [],
        }
    )
    db.update_market_calendar_verification_sync(
        exchange="SSE",
        year=2026,
        source_fingerprint=source_fingerprint,
        verification_status="verified",
        official_source_url="https://example.test/calendar",
        official_source_fingerprint="d" * 64,
        verified_by="unit-test",
    )


def test_market_universe_automation_ingests_once_and_never_changes_authority(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    sleeps = []
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="tushare",
            tushare_token="",
            start_date="2026-04-01",
            initial_cash=100_000,
        ),
        data_store=store,
        source=source,
        sleep_fn=sleeps.append,
    )
    now = datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))

    first = service.run_due(now=now)
    second = service.run_due(now=now)

    assert first["status"] == "completed"
    assert second["run_id"] == first["run_id"]
    assert source.calls == 1
    assert len(source.daily_calls) == 80
    assert sleeps == [2.0] * 80
    payload = json.loads(first["payload_json"])
    assert payload["trade_date"] == "2026-08-21"
    assert payload["market_universe_member_count"] == 1_000
    assert payload["persisted_bar_ready_count"] == 1_000
    assert payload["full_market_daily_receipt_count"] == 80
    assert payload["full_market_history_frozen"] is True
    assert payload["remote_bar_refresh_attempt_count"] == 80
    assert payload["provider_request_interval_seconds"] == 2.0
    assert payload["stock_master_metadata_fetched"] is True
    assert payload["stock_master_useful_name_count"] == 1_000
    assert payload["instrument_metadata_persisted_count"] == 1_000
    assert payload["changes_account_truth"] is False
    assert payload["changes_strategy_promotion"] is False
    assert payload["creates_order"] is False
    assert payload["changes_execution_authority"] is False
    assert payload["changes_capital_authority"] is False
    metadata = db.get_instrument_metadata_batch_sync(["600000", "600001"])
    assert [row["display_name"] for row in metadata] == [
        "示例股票600000",
        "示例股票600001",
    ]
    assert all(row["source"] == "market_universe_stock_master" for row in metadata)


def test_market_universe_automation_blocks_without_verified_calendar(tmp_path) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    source = _Source()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(data_source="unit_fixture", tushare_token=""),
        data_store=DataStore(tmp_path / "market"),
        source=source,
    )

    result = service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )

    assert result["status"] == "blocked"
    assert source.calls == 0
    payload = json.loads(result["payload_json"])
    assert payload["blockers"] == ["verified_closed_trading_date_unavailable"]


def test_failed_run_records_source_bound_master_and_does_not_bypass_backoff(
    tmp_path, monkeypatch
):
    from server.services.market.market_universe_truth import MarketUniversePolicy
    from tests.data.providers.test_official_stock_master import _bound
    from tests.server.test_verified_interval_dataset import DAYS, NOW

    _, _, master = _bound(tmp_path)
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    market = DataStore(tmp_path)
    monkeypatch.setattr(
        "server.services.market.market_universe_automation.latest_verified_closed_trading_date",
        lambda *_a, **_kw: DAYS[-1].isoformat(),
    )
    monkeypatch.setattr(
        "server.services.market.market_universe_automation.verified_trading_dates",
        lambda *_a, **_kw: [day.isoformat() for day in DAYS],
    )
    attempts = []

    def rejected(**kwargs):
        attempts.append(kwargs)
        raise ValueError("stock_master_fixture_invalid")

    monkeypatch.setattr(market, "get_market_daily_ingestion_receipt", rejected)
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="akshare", tushare_token="", start_date=DAYS[0].isoformat()
        ),
        data_store=market,
        source=_Source(),
        policy=MarketUniversePolicy(
            minimum_master_member_count=8, minimum_history_rows=2
        ),
        throttle_seconds=0,
    )
    first = service.run_due(now=NOW)
    assert first["status"] == "failed"
    payload = json.loads(first["payload_json"])
    assert payload["market_universe_snapshot_id"] == master["snapshot_id"]
    assert payload["retryable"] is False
    assert service.run_due(now=NOW + timedelta(hours=2)) == first
    assert len(attempts) == 1


def test_market_universe_does_not_freeze_snapshot_before_name_batch_persists(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()

    def reject_metadata_batch(items):
        raise RuntimeError("fixture metadata persistence rejected")

    db.upsert_instrument_metadata_batch_sync = reject_metadata_batch
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture",
            tushare_token="",
            start_date="2026-04-01",
        ),
        data_store=store,
        source=source,
    )

    result = service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )

    assert result["status"] == "failed"
    assert source.calls == 1
    assert store.get_market_universe_snapshot(trade_date="2026-08-21") is None
    payload = json.loads(result["payload_json"])
    assert payload["error"]["message"] == "fixture metadata persistence rejected"


def test_market_universe_automation_resumes_without_refetching_frozen_dates(
    tmp_path,
) -> None:
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    snapshot = store.save_market_universe_snapshot(
        trade_date="2026-08-21",
        provider_name="unit_fixture",
        members=normalize_a_share_members(source.list_symbols()),
    )
    trading_dates = [
        market_date.date().isoformat()
        for market_date in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    for market_date in trading_dates[:10]:
        store.ingest_market_daily_batch(
            trade_date=market_date,
            provider_name="unit_fixture",
            bars=source.fetch_market_daily_bars(market_date),
        )
    source.daily_calls.clear()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture",
            tushare_token="",
            start_date="2026-04-01",
            initial_cash=100_000,
        ),
        data_store=store,
        source=source,
    )

    result = service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )

    assert result["status"] == "completed"
    assert source.daily_calls == trading_dates[10:]
    payload = json.loads(result["payload_json"])
    assert payload["persisted_receipt_skipped_count"] == 10
    assert payload["remote_bar_refresh_attempt_count"] == 70


def test_internal_partial_receipt_cannot_freeze_full_market_history(tmp_path):
    """Enough rows and a full final day do not prove internal daily coverage."""
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    dates = [
        day.date().isoformat() for day in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    partial_day = dates[20]
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        if day == partial_day:
            frame = frame.iloc[:1]
        store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=frame
        )
    original = store.get_market_daily_ingestion_receipt(
        trade_date=partial_day, provider_name="unit_fixture"
    )
    source.daily_calls.clear()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=source,
    )
    result = service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    payload = json.loads(result["payload_json"])
    assert result["status"] == "failed"
    assert payload["full_market_history_frozen"] is False
    assert payload["full_market_missing_receipt_date_count"] == 0
    assert payload["full_market_partial_receipt_dates"] == [partial_day]
    assert payload["full_market_uncovered_symbol_session_count"] == 999
    assert payload["persisted_bar_ready_count"] == 1000
    assert payload["latest_cross_section_row_count"] == 1000
    assert payload["history_repair_entrypoint"] == "market_sync.full-market"
    assert source.daily_calls == []  # Legacy receipt bytes must remain immutable.
    assert (
        store.get_market_daily_ingestion_receipt(
            trade_date=partial_day, provider_name="unit_fixture"
        )
        == original
    )


def test_subtle_single_symbol_omission_cannot_freeze_full_market_history(tmp_path):
    """Omitting even 1 of 1000 symbols (99.9% coverage) fails closed under strict identity."""
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    dates = [
        day.date().isoformat() for day in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    partial_day = dates[20]
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        if day == partial_day:
            frame = frame.iloc[:999]  # 999 out of 1000 symbols present
        store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=frame
        )
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=source,
    )
    result = service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    payload = json.loads(result["payload_json"])
    assert result["status"] == "failed"
    assert payload["full_market_history_frozen"] is False
    assert payload["full_market_partial_receipt_dates"] == [partial_day]
    assert payload["full_market_uncovered_symbol_session_count"] == 1
    assert "full_market_daily_symbol_coverage_unverified" in payload["blockers"]

    source.daily_calls.clear()
    repaired = service.run_due(
        now=datetime(2026, 8, 23, 11, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    assert source.daily_calls == [partial_day]
    assert repaired["status"] == "completed"
    assert (
        json.loads(repaired["payload_json"])["history_recovery"]["recovered_rows"] == 1
    )
    assert db.get_automation_run_sync(result["run_id"])["status"] == "failed"
    assert (
        len(
            store.get_market_daily_ingestion_receipt(
                trade_date=partial_day, provider_name="unit_fixture"
            )["symbols"]
        )
        == 999
    )


def test_unqualified_completed_market_run_disqualified_and_reverified_under_strict_policy(
    tmp_path,
):
    """A completed run lacking strict validation policy identity is disqualified and re-evaluated strictly."""
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    dates = [
        day.date().isoformat() for day in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    partial_day = dates[20]
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        if day == partial_day:
            frame = frame.iloc[:999]  # 999 out of 1000 symbols present
        store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=frame
        )

    # Seed stale completed run in db that lacks strict validation policy identity
    sync_run_id = "market_universe_sync:v7:unit_fixture:unit_fixture:2026-08-21"
    stale_payload = {
        "schema_version": "karkinos.market_universe_automation.v7",
        "trigger": "scheduled_after_close",
        "security_master_provider": "unit_fixture",
        "daily_bar_provider": "unit_fixture",
        "policy": {"schema_version": "karkinos.market_universe_policy.v2"},
        "asset_scope": "a_share",
        "full_market_history_frozen": True,
        "full_market_partial_receipt_dates": [],
        "full_market_uncovered_symbol_session_count": 0,
        "blockers": [],
    }
    db.upsert_automation_run_sync(
        {
            "run_id": sync_run_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "completed",
            "execution_mode": "read_only_research",
            "started_at": "2026-08-23T10:00:00+08:00",
            "finished_at": "2026-08-23T10:05:00+08:00",
            "payload": stale_payload,
        }
    )

    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=source,
    )

    result = service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    payload = json.loads(result["payload_json"])

    # 1. Existing completed run disqualified due to missing strict policy identity; re-evaluates and fails
    assert result["run_id"] != sync_run_id
    assert result["run_id"].startswith("market_universe_sync:2026-08-21:")
    assert result["source_ref"] == sync_run_id
    assert (
        payload["task_key"]
        == "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"
    )
    assert payload["supersedes_run_id"] == sync_run_id
    assert payload["prior_run_id"] == sync_run_id
    assert (
        payload["validation_policy_id"]
        == "karkinos.market_universe_coverage.strict_per_symbol.v1"
    )
    assert payload["schema_version"] == "karkinos.market_universe_automation.v7"
    assert result["status"] == "failed"
    assert payload["full_market_history_frozen"] is False
    assert payload["full_market_partial_receipt_dates"] == [partial_day]
    assert payload["full_market_uncovered_symbol_session_count"] == 1
    assert "full_market_daily_symbol_coverage_unverified" in payload["blockers"]

    # Historical legacy record in DB remains preserved immutably
    preserved_legacy = db.get_automation_run_sync(sync_run_id)
    assert preserved_legacy is not None
    assert preserved_legacy["status"] == "completed"

    # 2. Test valid completion with policy identity and idempotency on complete data store
    complete_db = AppDatabase(tmp_path / "complete_app.db")
    complete_db.init_sync()
    _verified_calendar(complete_db)
    complete_store = DataStore(tmp_path / "complete_market")
    complete_source = _Source()
    for day in dates:
        complete_frame = complete_source.fetch_market_daily_bars(day)
        complete_store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=complete_frame
        )
    complete_service = MarketUniverseAutomationService(
        db=complete_db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=complete_store,
        source=complete_source,
    )
    res1 = complete_service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    assert res1["status"] == "completed"
    assert res1["run_id"].startswith("market_universe_sync:2026-08-21:")
    res1_payload = json.loads(res1["payload_json"])
    assert res1_payload["schema_version"] == "karkinos.market_universe_automation.v7"
    assert (
        res1_payload["validation_policy_id"]
        == "karkinos.market_universe_coverage.strict_per_symbol.v1"
    )
    assert (
        res1_payload["task_key"]
        == "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"
    )
    assert res1_payload["full_market_history_frozen"] is True
    assert bool(res1_payload.get("evidence_fingerprint")) is True

    # Subsequent run_due returns the completed run idempotently via evidence qualification
    res2 = complete_service.run_due(
        now=datetime(2026, 8, 23, 11, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    assert res2["run_id"] == res1["run_id"]
    assert res2["status"] == "completed"


def test_market_universe_routes_security_master_and_daily_bars_separately(
    monkeypatch,
    tmp_path,
) -> None:
    from data.source_policy import MarketDataUseCase
    from server.services.market import market_universe_automation

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    symbols = [f"{600000 + index:06d}" for index in range(1_000)]

    class MasterSource:
        def __init__(self) -> None:
            self.calls = 0

        def list_symbol_metadata(self):
            self.calls += 1
            return [
                {
                    "symbol": symbol,
                    "display_name": f"主数据{symbol}",
                    "provider_symbol": f"{symbol}.SH",
                }
                for symbol in symbols
            ]

    class DailySource:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def fetch_market_daily_bars(self, trade_date: str) -> pd.DataFrame:
            self.calls.append(trade_date)
            return pd.DataFrame(
                {
                    "symbol": symbols,
                    "timestamp": [pd.Timestamp(trade_date)] * len(symbols),
                    "open": [10.0] * len(symbols),
                    "high": [10.1] * len(symbols),
                    "low": [9.9] * len(symbols),
                    "close": [10.0] * len(symbols),
                    "volume": [1_000_000] * len(symbols),
                    "amount": [10_000_000] * len(symbols),
                }
            )

    master = MasterSource()
    daily = DailySource()
    monkeypatch.setattr(
        market_universe_automation,
        "build_sources_for_config",
        lambda config: {"akshare": master, "tushare": daily},
    )

    def route_names(config, use_case):
        if use_case is MarketDataUseCase.SECURITY_MASTER:
            return ("akshare",)
        if use_case is MarketDataUseCase.DAILY_BARS:
            return ("tushare", "akshare")
        raise AssertionError(use_case)

    monkeypatch.setattr(
        market_universe_automation,
        "configured_legacy_provider_names",
        route_names,
    )

    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            market_data_source_policy="karkinos.market.source.cn_research.v1",
            tushare_token="fixture",
            start_date="2026-04-01",
        ),
        data_store=store,
        throttle_seconds=0,
    )
    result = service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )

    assert result["status"] == "completed"
    assert master.calls == 1
    assert len(daily.calls) == 80

    snapshot = store.get_market_universe_snapshot(
        trade_date="2026-08-21",
        provider_name="akshare",
    )
    assert snapshot is not None
    assert snapshot["provider_name"] == "akshare"
    assert (
        store.get_market_universe_snapshot(
            trade_date="2026-08-21",
            provider_name="tushare",
        )
        is None
    )

    receipts = store.list_market_daily_ingestion_receipts(
        start_date=daily.calls[0],
        end_date=daily.calls[-1],
        provider_name="tushare",
    )
    assert len(receipts) == 80

    payload = json.loads(result["payload_json"])
    validate_market_universe_automation_payload(payload)
    assert payload["schema_version"] == MARKET_UNIVERSE_AUTOMATION_SCHEMA_VERSION
    assert payload["security_master_provider"] == "akshare"
    assert payload["daily_bar_provider"] == "tushare"
    assert payload["market_universe_snapshot_id"] == snapshot["snapshot_id"]


def test_research_calendar_rejects_missing_year_and_broken_verification(
    tmp_path, monkeypatch
):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    with pytest.raises(ValueError, match="research_calendar_incomplete:2025"):
        verified_trading_dates(db, start_date="2025-01-02", end_date="2026-08-21")
    assert (
        len(verified_trading_dates(db, start_date="2026-01-01", end_date="2026-08-21"))
        == 80
    )
    read_calendar = db.get_market_calendar_snapshot_sync

    def stale_verification(**kwargs):
        row = read_calendar(**kwargs)
        return {**row, "verification_source_fingerprint": "a" * 64}

    monkeypatch.setattr(db, "get_market_calendar_snapshot_sync", stale_verification)
    with pytest.raises(
        ValueError, match="market_calendar_verification_binding_invalid"
    ):
        verified_trading_dates(db, start_date="2026-01-01", end_date="2026-08-21")


def test_per_symbol_ingestion_never_relabels_existing_cache_as_provider_evidence(
    tmp_path,
):
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    calls = []

    class Source:
        def list_symbols(self):
            return [f"{600000 + i:06d}" for i in range(41)]

        def list_symbol_metadata(self):
            return [
                {
                    "symbol": symbol,
                    "display_name": f"示例股票{symbol}",
                    "list_date": "2026-08-24" if symbol == "600040" else "2020-01-01",
                }
                for symbol in self.list_symbols()
            ]

        def fetch_bars(self, symbol, **kwargs):
            calls.append(symbol)
            frame = pd.DataFrame(
                {
                    "timestamp": pd.bdate_range(end="2026-08-21", periods=80),
                    "open": 10.0,
                    "high": 11.0,
                    "low": 9.0,
                    "close": 10.0,
                    "volume": 10000.0,
                    "amount": 100000.0,
                }
            )
            frame.attrs.update(
                volume_unit="shares", amount_unit="CNY", adjustment_mode="none"
            )
            # One newly listed member has no bars in this historical window.
            return frame.iloc[:0] if symbol == "600040" else frame

    # A complete-looking cache is not a source-bound observation.
    source = Source()
    stale = source.fetch_bars("600000")
    stale["volume"] = 100
    store.save_bars("600000", BarFrequency.DAILY, stale, instrument_type="stock")
    calls.clear()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(data_source="fixture", start_date="2026-01-01"),
        data_store=store,
        source=source,
        policy=MarketUniversePolicy(minimum_master_member_count=40),
        throttle_seconds=0,
    )
    result = service.run_due(
        now=datetime(2026, 8, 23, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    assert result["status"] == "completed"
    assert len(calls) == 41
    assert store.load_bars("600000", instrument_type="stock")["volume"].eq(10000).all()
    service.run_due(now=datetime(2026, 8, 23, 11, tzinfo=ZoneInfo("Asia/Shanghai")))
    assert len(calls) == 41


def test_failed_retry_on_unchanged_evidence_creates_distinct_successor_without_overwriting_or_self_link(
    tmp_path,
):
    """When a failed run is retried after backoff with unchanged broken inputs,

    it produces a distinct successor run, preserves the original terminal run immutably,
    and never creates a self-referencing supersedes_run_id.
    """
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    dates = [
        day.date().isoformat() for day in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    # The source must remain incomplete even when historical repair is attempted.
    source.partial_day = dates[20]
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=frame
        )

    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=source,
    )

    # Run 1: 10:00 fails closed
    t1 = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    res1 = service.run_due(now=t1)
    assert res1["status"] == "failed"
    run_1_id = res1["run_id"]
    assert res1["finished_at"] == t1.isoformat()

    # Verify Run 1 persisted in DB
    persisted_1 = db.get_automation_run_sync(run_1_id)
    assert persisted_1 is not None
    assert persisted_1["finished_at"] == t1.isoformat()
    assert persisted_1["status"] == "failed"

    # Run 2: 11:01 (after 1-hour backoff) retries with unchanged broken data
    t2 = datetime(2026, 8, 23, 11, 1, tzinfo=ZoneInfo("Asia/Shanghai"))
    res2 = service.run_due(now=t2)
    assert res2["status"] == "failed"
    run_2_id = res2["run_id"]

    # 1. Distinct successor run ID (not overwritten)
    assert run_2_id != run_1_id
    assert res2["finished_at"] == t2.isoformat()

    # 2. Source ref & supersedes point to Run 1, with NO self-link
    payload2 = json.loads(res2["payload_json"])
    assert payload2["supersedes_run_id"] == run_1_id
    assert payload2["supersedes_run_id"] != run_2_id
    assert res2["source_ref"] == run_1_id
    assert res2["source_ref"] != run_2_id

    # 3. Run 1 remains immutable in DB with original finished_at
    orig_check = db.get_automation_run_sync(run_1_id)
    assert orig_check is not None
    assert orig_check["finished_at"] == t1.isoformat()
    assert orig_check["status"] == "failed"

    # Run 3: 11:02 (within 1-hour backoff of Run 2) throttles and returns Run 2 without writing
    t3 = datetime(2026, 8, 23, 11, 2, tzinfo=ZoneInfo("Asia/Shanghai"))
    res3 = service.run_due(now=t3)
    assert res3["run_id"] == run_2_id
    assert res3["finished_at"] == t2.isoformat()


def test_cross_day_prior_resolution_finds_previous_day_run_by_task_key(tmp_path):
    """find_prior_market_universe_run resolves across natural dates by stable task_key."""
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    dates = [
        day.date().isoformat() for day in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    # The source must remain incomplete even when historical repair is attempted.
    source.partial_day = dates[20]
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=frame
        )

    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=source,
    )

    # Run 1: 23:30 fails closed
    t1 = datetime(2026, 8, 23, 23, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    res1 = service.run_due(now=t1)
    assert res1["status"] == "failed"
    run_1_id = res1["run_id"]
    assert res1["run_date"] == "2026-08-23"

    # Backoff check: 00:15 (45 minutes later, across calendar midnight)
    # 1-hour backoff is still active, so scheduler must return run_1_id under same-task backoff!
    t_backoff = datetime(2026, 8, 24, 0, 15, tzinfo=ZoneInfo("Asia/Shanghai"))
    res_backoff = service.run_due(now=t_backoff)
    assert res_backoff["run_id"] == run_1_id
    assert res_backoff["status"] == "failed"

    # Run 2 on next calendar day: 2026-08-24 00:45 (after midnight and after 1-hour backoff)
    # The verified closed trading date is still 2026-08-21, but calendar run_date is 2026-08-24!
    t2 = datetime(2026, 8, 24, 0, 45, tzinfo=ZoneInfo("Asia/Shanghai"))
    res2 = service.run_due(now=t2)
    assert res2["status"] == "failed"
    assert res2["run_date"] == "2026-08-24"

    # Production run_due correctly resolves the prior-day attempt across midnight
    assert res2["run_id"] != run_1_id
    payload2 = json.loads(res2["payload_json"])
    assert payload2["supersedes_run_id"] == run_1_id
    assert payload2["supersedes_run_id"] != res2["run_id"]
    assert res2["source_ref"] == run_1_id

    # Predecessor on day 1 remains completely intact
    pred = db.get_automation_run_sync(run_1_id)
    assert pred is not None
    assert pred["run_date"] == "2026-08-23"
    assert pred["finished_at"] == t1.isoformat()
    assert pred["status"] == "failed"


def test_exact_completed_run_requires_qualification(tmp_path):
    """An exact matching completed run ID in DB must still satisfy the qualification contract to be returned."""
    from server.ai_runtime.contracts import content_fingerprint
    from server.services.market.market_universe_coverage import (
        MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        automation_coverage_policy_dict,
        compute_market_coverage_evidence_fingerprint,
    )
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    dates = [
        day.date().isoformat() for day in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=frame
        )

    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=source,
    )
    snapshot, _, _, _, _ = service._ensure_market_universe_snapshot(
        trade_date="2026-08-21", master_provider_name="unit_fixture"
    )
    receipts = store.list_market_daily_ingestion_receipts(
        start_date="2026-04-01", end_date="2026-08-21", provider_name="unit_fixture"
    )

    members = [str(m.get("symbol") or "") for m in snapshot.get("members") or []]
    member_metadata = snapshot.get("member_metadata") or []
    ev_fp = compute_market_coverage_evidence_fingerprint(
        snapshot_id=snapshot["snapshot_id"],
        trading_dates=dates,
        receipts=receipts,
        members=members,
        member_metadata=member_metadata,
    )
    assert ev_fp is not None
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"
    exec_fp = content_fingerprint(
        {
            "task_key": task_key,
            "validation_policy_id": MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            "policy_fingerprint": content_fingerprint(
                automation_coverage_policy_dict(MarketUniversePolicy())
            ),
            "evidence_fingerprint": ev_fp,
        }
    )
    target_run_id = f"market_universe_sync:2026-08-21:{exec_fp[:16]}"

    # Seed an unqualified completed run with matching exact execution run_id (missing validation_policy_id)
    db.upsert_automation_run_sync(
        {
            "run_id": target_run_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "completed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-23T10:00:00+08:00",
            "finished_at": "2026-08-23T10:05:00+08:00",
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "task_key": task_key,
                "validation_policy_id": "legacy.loose.v0",
            },
        }
    )

    result = service.run_due(
        now=datetime(2026, 8, 23, 10, 10, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    # Production run_due computed exact target_run_id, found it unqualified,
    # completed fresh execution, allocated distinct successor, and preserved target_run_id!
    assert result["status"] == "completed"
    assert result["run_id"] != target_run_id
    assert result["source_ref"] == target_run_id

    # Original unqualified row remains in DB intact
    seeded = db.get_automation_run_sync(target_run_id)
    assert seeded is not None
    assert seeded["status"] == "completed"
    payload_seeded = json.loads(seeded["payload_json"])
    assert payload_seeded["validation_policy_id"] == "legacy.loose.v0"


def test_absent_current_snapshot_or_receipts_cannot_reuse_completed_run(tmp_path):
    """When a historical run is completed in DB, but the current data store is missing

    the snapshot or daily receipts, run_due MUST NOT reuse the completed run.
    Instead, it must re-verify and execute recovery.
    """
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    intact_store = DataStore(tmp_path / "intact_market")
    source = _Source()
    dates = [
        day.date().isoformat() for day in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        intact_store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=frame
        )

    intact_service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=intact_store,
        source=source,
    )
    t1 = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    res1 = intact_service.run_due(now=t1)
    assert res1["status"] == "completed"
    run_1_id = res1["run_id"]

    # 1. Positive case: identical intact data store reuses the completed run idempotently
    source.daily_calls.clear()
    res1_reuse = intact_service.run_due(
        now=datetime(2026, 8, 23, 10, 15, tzinfo=ZoneInfo("Asia/Shanghai"))
    )
    assert res1_reuse["run_id"] == run_1_id
    assert res1_reuse["status"] == "completed"
    assert len(source.daily_calls) == 0  # Zero provider calls on qualified reuse

    # 2. Counterexample case: empty data store (simulating missing snapshot or wiped data directory)
    # Even though DB contains the completed run_1_id, absent current proof must NOT qualify for reuse!
    empty_store = DataStore(tmp_path / "empty_market")

    class _FailingDailySource(_Source):
        def fetch_market_daily_bars(self, trade_date: str) -> pd.DataFrame:
            raise RuntimeError("provider_temporarily_unavailable")

    failing_source = _FailingDailySource()
    empty_service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=empty_store,
        source=failing_source,
    )

    t2 = datetime(2026, 8, 23, 11, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
    res2 = empty_service.run_due(now=t2)

    # Must NOT reuse run_1_id!
    assert res2["run_id"] != run_1_id
    # Must fail closed rather than claiming completed
    assert res2["status"] == "failed"
    # Original run_1_id in DB remains preserved immutably
    orig_in_db = db.get_automation_run_sync(run_1_id)
    assert orig_in_db is not None
    assert orig_in_db["status"] == "completed"
    assert orig_in_db["finished_at"] == t1.isoformat()


def test_snapshot_retained_with_zero_receipts_cannot_reuse_completed_run(tmp_path):
    """When a snapshot exists on disk but zero receipts exist for the verified trading dates,

    run_due MUST NOT compute a valid fingerprint and MUST NOT reuse an existing completed run.
    """
    import shutil

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    source = _Source()
    dates = [
        day.date().isoformat() for day in pd.bdate_range(end="2026-08-21", periods=80)
    ]
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        store.ingest_market_daily_batch(
            trade_date=day, provider_name="unit_fixture", bars=frame
        )

    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=source,
    )
    t1 = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    res1 = service.run_due(now=t1)
    assert res1["status"] == "completed"
    completed_run_id = res1["run_id"]

    # Create store2 with snapshot retained but zero receipts in meta.db
    store2 = DataStore(tmp_path / "market2")
    snapshot = store.get_market_universe_snapshot(
        trade_date="2026-08-21", provider_name="unit_fixture"
    )
    store2.save_market_universe_snapshot(
        trade_date="2026-08-21",
        provider_name="unit_fixture",
        members=snapshot["members"],
    )

    class _FailingBarsSource(_Source):
        def fetch_market_daily_bars(self, trade_date: str) -> pd.DataFrame:
            raise RuntimeError("upstream_outage")

    failing_service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store2,
        source=_FailingBarsSource(),
    )
    t2 = datetime(2026, 8, 23, 11, 30, tzinfo=ZoneInfo("Asia/Shanghai"))
    res2 = failing_service.run_due(now=t2)

    # Must NOT reuse completed_run_id!
    assert res2["run_id"] != completed_run_id
    assert res2["status"] == "failed"


def test_calendar_blocked_repeated_calls_preserve_record_without_rewriting(tmp_path):
    """Repeated calendar-blocked calls return existing blocked run without rewriting timestamps."""
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    # Calendar is empty, so verified closed trading date is unavailable
    store = DataStore(tmp_path / "market")
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=_Source(),
    )
    t1 = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    res1 = service.run_due(now=t1)
    assert res1["status"] == "blocked"
    pending_id = res1["run_id"]

    row_after_first = db.get_automation_run_sync(pending_id)
    assert row_after_first is not None
    t1_started = row_after_first["started_at"]
    t1_updated = row_after_first["updated_at"]

    # Second call at 11:00 on the same date
    t2 = datetime(2026, 8, 23, 11, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    res2 = service.run_due(now=t2)
    assert res2["run_id"] == pending_id
    assert res2["status"] == "blocked"

    row_after_second = db.get_automation_run_sync(pending_id)
    assert row_after_second is not None
    # Timestamps are completely preserved; no overwrite occurred
    assert row_after_second["started_at"] == t1_started
    assert row_after_second["updated_at"] == t1_updated


def test_find_prior_run_handles_malformed_json_and_conflicting_task_key(tmp_path):
    """find_prior_market_universe_run skips malformed JSON and rejects conflicting explicit task_key."""
    from server.services.market.market_universe_runs import (
        find_prior_market_universe_run,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"

    # 1. Candidate with malformed JSON
    db.upsert_automation_run_sync(
        {
            "run_id": "run_malformed_json",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-23T10:00:00+08:00",
            "finished_at": "2026-08-23T10:01:00+08:00",
            "payload": None,
        }
    )
    # Manually corrupt payload_json to simulate disk/store corruption
    import sqlite3

    with sqlite3.connect(db._path) as conn:
        conn.execute(
            "UPDATE automation_runs SET payload_json = '{' WHERE run_id = 'run_malformed_json'"
        )
        conn.commit()

    # 2. Candidate with identical trade date and provider, but conflicting explicit task_key
    db.upsert_automation_run_sync(
        {
            "run_id": "run_conflicting_key",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-23T10:05:00+08:00",
            "finished_at": "2026-08-23T10:06:00+08:00",
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "task_key": "market_universe_sync:other:other:2026-08-21",
            },
        }
    )

    # 3. Target candidate with matching task_key
    db.upsert_automation_run_sync(
        {
            "run_id": "run_target_valid",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "completed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-23T09:00:00+08:00",
            "finished_at": "2026-08-23T09:05:00+08:00",
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "task_key": task_key,
            },
        }
    )

    prior = find_prior_market_universe_run(
        db,
        task_key=task_key,
        trade_date="2026-08-21",
        master_provider_name="unit_fixture",
        daily_provider_name="unit_fixture",
    )
    assert prior is not None
    assert prior["run_id"] == "run_target_valid"


def test_evidence_fingerprint_requires_snapshot_and_complete_date_receipts():
    """compute_market_coverage_evidence_fingerprint returns None on incomplete or empty coverage."""
    from server.services.market.market_universe_coverage import (
        compute_market_coverage_evidence_fingerprint,
    )

    dates = ["2026-08-19", "2026-08-20", "2026-08-21"]
    receipts_complete = [
        {"trade_date": d, "provider_name": "fix", "row_count": 100} for d in dates
    ]
    receipts_missing_one = [
        {"trade_date": d, "provider_name": "fix", "row_count": 100} for d in dates[:2]
    ]
    receipts_zero_rows = [
        {"trade_date": d, "provider_name": "fix", "row_count": 0} for d in dates
    ]

    # Valid complete coverage produces non-empty fingerprint
    fp_valid = compute_market_coverage_evidence_fingerprint(
        snapshot_id="snap_1", trading_dates=dates, receipts=receipts_complete
    )
    assert fp_valid is not None and len(fp_valid) > 0

    # Incomplete: missing one date
    assert (
        compute_market_coverage_evidence_fingerprint(
            snapshot_id="snap_1", trading_dates=dates, receipts=receipts_missing_one
        )
        is None
    )

    # Incomplete: zero row count
    assert (
        compute_market_coverage_evidence_fingerprint(
            snapshot_id="snap_1", trading_dates=dates, receipts=receipts_zero_rows
        )
        is None
    )

    # Incomplete: empty receipts
    assert (
        compute_market_coverage_evidence_fingerprint(
            snapshot_id="snap_1", trading_dates=dates, receipts=[]
        )
        is None
    )

    # Incomplete: absent snapshot_id
    assert (
        compute_market_coverage_evidence_fingerprint(
            snapshot_id=None, trading_dates=dates, receipts=receipts_complete
        )
        is None
    )


def test_atomic_record_run_preserves_colliding_terminal_runs(tmp_path):
    """_record_run atomically preserves existing terminal runs and allocates distinct successor."""
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=DataStore(tmp_path / "market"),
        source=_Source(),
    )
    t1 = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    initial_run_id = "market_universe_sync:2026-08-21:initial_attempt"

    # Seed terminal row in database
    db.upsert_automation_run_sync(
        {
            "run_id": initial_run_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t1.isoformat(),
            "finished_at": t1.isoformat(),
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "trade_date": "2026-08-21",
                "attempt": 1,
            },
        }
    )

    # Attempt to record with same run_id but attempt 2 at t2
    t2 = datetime(2026, 8, 23, 11, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    recorded = service._record_run(
        run_id=initial_run_id,
        run_date="2026-08-23",
        status="failed",
        now=t2,
        payload={
            "schema_version": "karkinos.market_universe_automation.v7",
            "trade_date": "2026-08-21",
            "attempt": 2,
        },
    )

    # Successor must have distinct run_id and point to initial_run_id
    assert recorded["run_id"] != initial_run_id
    assert recorded["source_ref"] == initial_run_id
    payload_recorded = json.loads(recorded["payload_json"])
    assert payload_recorded["supersedes_run_id"] == initial_run_id

    # Original terminal row in database remains completely intact and unmodified
    original_row = db.get_automation_run_sync(initial_run_id)
    assert original_row is not None
    assert original_row["started_at"] == t1.isoformat()
    original_payload = json.loads(original_row["payload_json"])
    assert original_payload["attempt"] == 1


def test_find_prior_run_pages_beyond_first_page_when_unrelated_runs_precede(tmp_path):
    """find_prior_market_universe_run pages beyond the 100-limit when matching row is deeper in history."""
    from server.services.market.market_universe_runs import (
        find_prior_market_universe_run,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"

    # Seed the matching target predecessor FIRST so its created_at / updated_at is older
    db.upsert_automation_run_sync(
        {
            "run_id": "target_predecessor_at_pos_106",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-19",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-19T09:00:00+08:00",
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
            },
        }
    )

    # Seed 105 unrelated runs of market_universe_sync AFTER the target run
    for i in range(105):
        db.upsert_automation_run_sync(
            {
                "run_id": f"unrelated_run_{i:03d}",
                "run_type": "market_universe_sync",
                "run_date": "2026-08-20",
                "status": "failed",
                "execution_mode": "market_data_ingestion",
                "started_at": f"2026-08-20T{10 + i // 60:02d}:{i % 60:02d}:00+08:00",
                "payload": {"task_key": f"other_task_{i}"},
            }
        )

    # Verify target predecessor is NOT on page 1 (limit 100)
    page1 = db.list_automation_runs_sync(run_type="market_universe_sync", limit=100)
    assert not any(r["run_id"] == "target_predecessor_at_pos_106" for r in page1)

    prior = find_prior_market_universe_run(
        db,
        task_key=task_key,
        trade_date="2026-08-21",
        master_provider_name="unit_fixture",
        daily_provider_name="unit_fixture",
    )
    assert prior is not None
    assert prior["run_id"] == "target_predecessor_at_pos_106"


def test_find_prior_run_ignores_falsy_task_key_and_does_not_admit_via_fallback(
    tmp_path,
):
    """find_prior_market_universe_run ignores falsy task keys and does not fall back to them."""
    from server.services.market.market_universe_runs import (
        find_prior_market_universe_run,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    valid_task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"

    # Seed row with falsy empty string task_key matching trade_date and providers
    db.upsert_automation_run_sync(
        {
            "run_id": "malformed_falsy_task_key_run",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-20",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-20T10:00:00+08:00",
            "payload": {
                "task_key": "",
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
            },
        }
    )

    # When querying for valid_task_key, it must NOT match the falsy row via legacy fallback
    assert (
        find_prior_market_universe_run(
            db,
            task_key=valid_task_key,
            trade_date="2026-08-21",
            master_provider_name="unit_fixture",
            daily_provider_name="unit_fixture",
        )
        is None
    )

    # Seed row with None task_key matching trade_date and providers
    db.upsert_automation_run_sync(
        {
            "run_id": "none_task_key_run",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-20",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-20T10:05:00+08:00",
            "payload": {
                "task_key": None,
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
            },
        }
    )

    assert (
        find_prior_market_universe_run(
            db,
            task_key=valid_task_key,
            trade_date="2026-08-21",
            master_provider_name="unit_fixture",
            daily_provider_name="unit_fixture",
        )
        is None
    )

    # Now seed a valid predecessor with matching task_key
    db.upsert_automation_run_sync(
        {
            "run_id": "valid_predecessor_run",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-20",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-20T10:10:00+08:00",
            "payload": {
                "task_key": valid_task_key,
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
            },
        }
    )

    matched = find_prior_market_universe_run(
        db,
        task_key=valid_task_key,
        trade_date="2026-08-21",
        master_provider_name="unit_fixture",
        daily_provider_name="unit_fixture",
    )
    assert matched is not None
    assert matched["run_id"] == "valid_predecessor_run"


def test_calendar_blocked_concurrent_conflict_reuses_pending_row(tmp_path):
    """When concurrent callers write a calendar-blocked pending run, the loser reuses the existing pending row."""
    import concurrent.futures

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=DataStore(tmp_path / "market"),
        source=_Source(),
    )
    t = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    pending_id = "market_universe_sync:pending:2026-08-23"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(
            service._record_run,
            run_id=pending_id,
            run_date="2026-08-23",
            status="blocked",
            now=t,
            payload={"blockers": ["verified_closed_trading_date_unavailable"]},
        )
        f2 = executor.submit(
            service._record_run,
            run_id=pending_id,
            run_date="2026-08-23",
            status="blocked",
            now=t,
            payload={"blockers": ["verified_closed_trading_date_unavailable"]},
        )
        res1 = f1.result()
        res2 = f2.result()

    assert res1["run_id"] == pending_id
    assert res2["run_id"] == pending_id
    runs = db.list_automation_runs_sync(run_type="market_universe_sync")
    assert len(runs) == 1


def test_collision_exhaustion_raises_and_never_overwrites_terminal_rows(tmp_path):
    """When candidate successor IDs are exhausted, _record_run fails with RuntimeError rather than overwriting."""
    from server.ai_runtime.contracts import content_fingerprint

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=DataStore(tmp_path / "market"),
        source=_Source(),
    )
    t = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    base_id = "market_universe_sync:2026-08-21:collision_exhaustion_base"

    # Compute and pre-seed all 10 candidate collision IDs into real database
    candidates = [base_id]
    curr_colliding = base_id
    for att in range(10):
        attempt_fp = content_fingerprint(
            {
                "initial_run_id": base_id,
                "colliding_run_id": curr_colliding,
                "target_predecessor": curr_colliding,
                "attempt": att + 1,
                "started_at": t.isoformat(),
            }
        )
        next_id = f"market_universe_sync:2026-08-21:{attempt_fp[:16]}"
        candidates.append(next_id)
        curr_colliding = next_id

    pred = None
    for cand_id in candidates:
        payload = {"attempt": "seed", "candidate_id": cand_id}
        if pred is not None:
            payload["supersedes_run_id"] = pred
        db.upsert_automation_run_sync(
            {
                "run_id": cand_id,
                "run_type": "market_universe_sync",
                "run_date": "2026-08-23",
                "status": "failed",
                "execution_mode": "market_data_ingestion",
                "started_at": t.isoformat(),
                "finished_at": t.isoformat(),
                "source_ref": pred,
                "payload": payload,
            }
        )
        pred = cand_id

    with pytest.raises(RuntimeError, match="automation_run_collision_exhaustion"):
        service._record_run(
            run_id=base_id,
            run_date="2026-08-23",
            status="failed",
            now=t,
            payload={
                "schema_version": "karkinos.market_universe_automation.v7",
                "trade_date": "2026-08-21",
                "attempt": "overwrite_attempt",
            },
        )

    # Verify all pre-seeded terminal rows remain completely untouched
    rows = db.list_automation_runs_sync(run_type="market_universe_sync", limit=100)
    assert len(rows) == len(candidates)
    for r in rows:
        payload = json.loads(r["payload_json"])
        assert payload.get("attempt") == "seed"


def test_collision_routing_preserves_latest_retry_predecessor(tmp_path):
    """Production run_due preserves lineage across multiple attempts, linking each retry to its latest predecessor."""
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")

    class _FailingDailySource(_Source):
        def fetch_market_daily_bars(self, trade_date: str) -> pd.DataFrame:
            raise ValueError("simulated_provider_bar_failure")

    failing_source = _FailingDailySource()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=store,
        source=failing_source,
    )

    t1 = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    t2 = t1 + timedelta(hours=2)
    t3 = t2 + timedelta(hours=2)

    # Attempt 1 through production run_due: records initial terminal failure
    run_1 = service.run_due(now=t1)
    assert run_1["status"] == "failed"
    run_1_id = run_1["run_id"]
    p1 = json.loads(run_1["payload_json"])
    assert p1.get("supersedes_run_id") is None

    # Attempt 2 through production run_due: discovers run_1 as predecessor and attaches to it
    run_2 = service.run_due(now=t2)
    assert run_2["status"] == "failed"
    run_2_id = run_2["run_id"]
    assert run_2_id != run_1_id
    assert run_2["source_ref"] == run_1_id
    p2 = json.loads(run_2["payload_json"])
    assert p2["supersedes_run_id"] == run_1_id
    assert p2["prior_run_id"] == run_1_id

    # Attempt 3 through production run_due: discovers run_2 as latest retry and attaches to run_2, NOT run_1!
    run_3 = service.run_due(now=t3)
    assert run_3["status"] == "failed"
    run_3_id = run_3["run_id"]
    assert run_3_id != run_2_id
    assert run_3_id != run_1_id
    assert run_3["source_ref"] == run_2_id
    p3 = json.loads(run_3["payload_json"])
    assert p3["supersedes_run_id"] == run_2_id
    assert p3["prior_run_id"] == run_2_id

    # In real SQLite database: all 3 attempts are preserved immutably with exact predecessor links
    runs = db.list_automation_runs_sync(run_type="market_universe_sync", limit=10)
    assert len(runs) == 3
    run_map = {r["run_id"]: r for r in runs}
    assert (
        json.loads(run_map[run_1_id]["payload_json"]).get("supersedes_run_id") is None
    )
    assert (
        json.loads(run_map[run_2_id]["payload_json"])["supersedes_run_id"] == run_1_id
    )
    assert (
        json.loads(run_map[run_3_id]["payload_json"])["supersedes_run_id"] == run_2_id
    )
    assert run_map[run_2_id]["source_ref"] == run_1_id
    assert run_map[run_3_id]["source_ref"] == run_2_id


def test_allocation_after_second_collision_preserves_lineage(tmp_path):
    """When attempt 0 and attempt 1 both collide, attempt 2 allocates and links to the latest same-task retry."""
    from server.ai_runtime.contracts import content_fingerprint

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=DataStore(tmp_path / "market"),
        source=_Source(),
    )
    t = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    base_id = "market_universe_sync:2026-08-21:second_collision_base"
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"

    # Pre-seed base_id (Run 1)
    db.upsert_automation_run_sync(
        {
            "run_id": base_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t.isoformat(),
            "finished_at": t.isoformat(),
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "attempt": 1,
            },
        }
    )

    # Compute candidate 1 ID (which collides on attempt 0 conflict)
    cand_1_fp = content_fingerprint(
        {
            "initial_run_id": base_id,
            "colliding_run_id": base_id,
            "target_predecessor": base_id,
            "attempt": 1,
            "started_at": t.isoformat(),
        }
    )
    cand_1_id = f"market_universe_sync:2026-08-21:{cand_1_fp[:16]}"

    # Pre-seed candidate 1 (Run 2)
    db.upsert_automation_run_sync(
        {
            "run_id": cand_1_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t.isoformat(),
            "finished_at": t.isoformat(),
            "source_ref": base_id,
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "attempt": 2,
                "supersedes_run_id": base_id,
                "prior_run_id": base_id,
            },
        }
    )

    # Now call _record_run with base_id:
    # Attempt 0: collides with base_id.
    # Attempt 1: collides with cand_1_id.
    # Attempt 2: allocates cand_2_id, which successfully inserts!
    run_3 = service._record_run(
        run_id=base_id,
        run_date="2026-08-23",
        status="failed",
        now=t,
        payload={
            "task_key": task_key,
            "trade_date": "2026-08-21",
            "attempt": 3,
        },
    )

    assert run_3["run_id"] != base_id
    assert run_3["run_id"] != cand_1_id
    assert run_3["source_ref"] == cand_1_id
    p3 = json.loads(run_3["payload_json"])
    assert p3["supersedes_run_id"] == cand_1_id
    assert p3["prior_run_id"] == cand_1_id

    # Also verify task-identity isolation: a collision with an unrelated task key
    # does NOT replace the target predecessor.
    unrelated_task_key = "market_universe_sync:other:other:2026-08-21"
    known_pred = "market_universe_sync:2026-08-21:my_pred"

    # Pre-compute exact candidate 1 ID generated when colliding at base_id with known_pred
    unrelated_cand_fp = content_fingerprint(
        {
            "initial_run_id": base_id,
            "colliding_run_id": base_id,
            "target_predecessor": known_pred,
            "attempt": 1,
            "started_at": t.isoformat(),
        }
    )
    unrelated_cand_id = f"market_universe_sync:2026-08-21:{unrelated_cand_fp[:16]}"

    db.upsert_automation_run_sync(
        {
            "run_id": unrelated_cand_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t.isoformat(),
            "finished_at": t.isoformat(),
            "source_ref": "other_ref",
            "payload": {
                "task_key": unrelated_task_key,
                "trade_date": "2026-08-21",
            },
        }
    )
    run_isolated = service._record_run(
        run_id=base_id,
        run_date="2026-08-23",
        status="failed",
        source_ref=known_pred,
        now=t,
        payload={
            "task_key": task_key,
            "trade_date": "2026-08-21",
            "supersedes_run_id": known_pred,
            "prior_run_id": known_pred,
        },
    )
    assert run_isolated["run_id"] != base_id
    assert run_isolated["run_id"] != unrelated_cand_id
    assert run_isolated["source_ref"] == known_pred
    p_iso = json.loads(run_isolated["payload_json"])
    assert p_iso["supersedes_run_id"] == known_pred
    assert p_iso["prior_run_id"] == known_pred


def test_collision_handling_rejects_contradictory_and_snapshot_predecessors(tmp_path):
    """Collision routing rejects colliding rows with conflicting predecessor fields or snapshot source_ref."""
    from server.ai_runtime.contracts import content_fingerprint

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-04-01"
        ),
        data_store=DataStore(tmp_path / "market"),
        source=_Source(),
    )
    t = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    base_id = "market_universe_sync:2026-08-21:predecessor_defense_base"
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"
    initial_pred = "market_universe_sync:2026-08-21:verified_pred"

    # Pre-seed base_id (Run 1)
    db.upsert_automation_run_sync(
        {
            "run_id": base_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t.isoformat(),
            "finished_at": t.isoformat(),
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "attempt": 1,
            },
        }
    )

    # Compute candidate 1 ID (collides when target_predecessor is initial_pred)
    cand_1_fp = content_fingerprint(
        {
            "initial_run_id": base_id,
            "colliding_run_id": base_id,
            "target_predecessor": initial_pred,
            "attempt": 1,
            "started_at": t.isoformat(),
        }
    )
    cand_1_id = f"market_universe_sync:2026-08-21:{cand_1_fp[:16]}"

    # Scenario 1: Seed candidate 1 with contradictory predecessor fields
    db.upsert_automation_run_sync(
        {
            "run_id": cand_1_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t.isoformat(),
            "finished_at": t.isoformat(),
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "supersedes_run_id": initial_pred,
                "prior_run_id": "contradictory_other_run",
            },
        }
    )

    # Calling _record_run should collide with base_id (attempt 0), then collide with cand_1_id (attempt 1).
    # Since cand_1_id has contradictory fields, target_predecessor must NOT advance to cand_1_id.
    run_res = service._record_run(
        run_id=base_id,
        run_date="2026-08-23",
        status="failed",
        source_ref=initial_pred,
        now=t,
        payload={
            "task_key": task_key,
            "trade_date": "2026-08-21",
            "supersedes_run_id": initial_pred,
            "prior_run_id": initial_pred,
        },
    )
    assert run_res["run_id"] != base_id
    assert run_res["run_id"] != cand_1_id
    # Verified predecessor must remain initial_pred, NOT advance to contradictory cand_1_id!
    assert run_res["source_ref"] == initial_pred
    p_res = json.loads(run_res["payload_json"])
    assert p_res["supersedes_run_id"] == initial_pred
    assert p_res["prior_run_id"] == initial_pred

    # Scenario 2: Colliding row has explicit None for payload predecessor fields but snapshot in source_ref
    snapshot_id = "market_universe:snapshot:2026-08-21:sha256_mock"
    snap_cand_fp = content_fingerprint(
        {
            "initial_run_id": base_id,
            "colliding_run_id": base_id,
            "target_predecessor": base_id,
            "attempt": 1,
            "started_at": t.isoformat(),
        }
    )
    snap_cand_id = f"market_universe_sync:2026-08-21:{snap_cand_fp[:16]}"
    db.upsert_automation_run_sync(
        {
            "run_id": snap_cand_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t.isoformat(),
            "finished_at": t.isoformat(),
            "source_ref": snapshot_id,
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "supersedes_run_id": None,
                "prior_run_id": None,
                "market_universe_snapshot_id": snapshot_id,
            },
        }
    )
    run_snap_res = service._record_run(
        run_id=base_id,
        run_date="2026-08-23",
        status="failed",
        now=t,
        payload={
            "task_key": task_key,
            "trade_date": "2026-08-21",
            "market_universe_snapshot_id": snapshot_id,
        },
    )
    # Must NOT adopt snap_cand_id or snapshot_id as predecessor
    assert run_snap_res["source_ref"] == base_id
    p_snap = json.loads(run_snap_res["payload_json"])
    assert p_snap["supersedes_run_id"] == base_id
    assert p_snap["prior_run_id"] == base_id
    assert run_snap_res["source_ref"] != snap_cand_id
    assert p_snap["supersedes_run_id"] != snap_cand_id
    assert run_snap_res["source_ref"] != snapshot_id
    assert p_snap["supersedes_run_id"] != snapshot_id

    # Scenario 3: Initial collision with row having contradictory ancestry when caller has NO predecessor
    corrupt_base_id = "market_universe_sync:2026-08-21:corrupt_base"
    db.upsert_automation_run_sync(
        {
            "run_id": corrupt_base_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-23",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t.isoformat(),
            "finished_at": t.isoformat(),
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "supersedes_run_id": "run_X",
                "prior_run_id": "run_Y_contradicts",
            },
        }
    )
    run_corrupt = service._record_run(
        run_id=corrupt_base_id,
        run_date="2026-08-23",
        status="failed",
        now=t,
        payload={
            "task_key": task_key,
            "trade_date": "2026-08-21",
        },
    )
    # The allocator must NOT adopt the corrupt row as its target predecessor
    p_corrupt = json.loads(run_corrupt["payload_json"])
    assert p_corrupt.get("supersedes_run_id") is None
    assert p_corrupt.get("prior_run_id") is None
    assert run_corrupt["source_ref"] is None


def test_validate_run_predecessor_ancestry_rejects_malformed_and_conflicting_aliases(
    tmp_path,
):
    """validate_run_predecessor_ancestry strictly enforces consistency across aliases, source_ref, and chain."""
    from server.services.market.market_universe_runs import (
        validate_run_predecessor_ancestry,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()

    # Malformed explicit empty string alias
    is_valid, pred = validate_run_predecessor_ancestry(
        {"payload": {"supersedes_run_id": ""}}
    )
    assert not is_valid and pred is None

    # Malformed explicit whitespace alias
    is_valid, pred = validate_run_predecessor_ancestry(
        {"payload": {"prior_run_id": "   "}}
    )
    assert not is_valid and pred is None

    # Space-padded alias
    is_valid, pred = validate_run_predecessor_ancestry(
        {"payload": {"supersedes_run_id": "  padded_id  "}}
    )
    assert not is_valid and pred is None

    # Contradictory payload aliases
    is_valid, pred = validate_run_predecessor_ancestry(
        {"payload": {"supersedes_run_id": "run_A", "prior_run_id": "run_B"}}
    )
    assert not is_valid and pred is None

    # Conflicting source_ref with payload alias
    is_valid, pred = validate_run_predecessor_ancestry(
        {
            "payload": {"supersedes_run_id": "run_A", "prior_run_id": "run_A"},
            "source_ref": "run_B",
        }
    )
    assert not is_valid and pred is None

    # Explicit None in payload but conflicting source_ref naming a run
    is_valid, pred = validate_run_predecessor_ancestry(
        {
            "payload": {
                "supersedes_run_id": None,
                "prior_run_id": None,
                "market_universe_snapshot_id": "snap_1",
            },
            "source_ref": "run_other",
        }
    )
    assert not is_valid and pred is None

    # One explicit string alias and one explicit None (null)
    is_valid, pred = validate_run_predecessor_ancestry(
        {"payload": {"supersedes_run_id": "attempt_A", "prior_run_id": None}}
    )
    assert not is_valid and pred is None

    # Aliases naming the snapshot ID
    is_valid, pred = validate_run_predecessor_ancestry(
        {
            "payload": {
                "supersedes_run_id": "snap_1",
                "prior_run_id": "snap_1",
                "market_universe_snapshot_id": "snap_1",
            }
        }
    )
    assert not is_valid and pred is None

    # Numeric source_ref
    is_valid, pred = validate_run_predecessor_ancestry({"source_ref": 123})
    assert not is_valid and pred is None

    # Self-reference using persisted run_id without passing current_run_id
    is_valid, pred = validate_run_predecessor_ancestry(
        {
            "run_id": "persisted_run_1",
            "payload": {"supersedes_run_id": "persisted_run_1"},
        }
    )
    assert not is_valid and pred is None

    # Self-reference with explicit current_run_id
    is_valid, pred = validate_run_predecessor_ancestry(
        {"payload": {"supersedes_run_id": "self_run"}},
        current_run_id="self_run",
    )
    assert not is_valid and pred is None

    # Space-padded self-reference
    is_valid, pred = validate_run_predecessor_ancestry(
        {"run_id": "  padded_self  ", "payload": {"supersedes_run_id": "padded_self"}},
        current_run_id="  padded_self  ",
    )
    assert not is_valid and pred is None

    # Valid matching aliases and source_ref
    is_valid, pred = validate_run_predecessor_ancestry(
        {
            "payload": {"supersedes_run_id": "valid_run", "prior_run_id": "valid_run"},
            "source_ref": "valid_run",
        }
    )
    assert is_valid and pred == "valid_run"

    # Deep chain cycle detection through db: B -> A -> B
    db.upsert_automation_run_sync(
        {
            "run_id": "cycle_A",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-21T10:00:00+08:00",
            "payload": {"supersedes_run_id": "cycle_B", "prior_run_id": "cycle_B"},
        }
    )
    db.upsert_automation_run_sync(
        {
            "run_id": "cycle_B",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-21T10:05:00+08:00",
            "payload": {"supersedes_run_id": "cycle_A", "prior_run_id": "cycle_A"},
        }
    )
    is_valid, _ = validate_run_predecessor_ancestry(
        db.get_automation_run_sync("cycle_B"), db=db
    )
    assert not is_valid

    # Deep chain contradictory ancestor: B -> A where A has contradictory aliases
    db.upsert_automation_run_sync(
        {
            "run_id": "corrupt_ancestor_A",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-21T10:00:00+08:00",
            "payload": {
                "supersedes_run_id": "root_1",
                "prior_run_id": "root_2_contradicts",
            },
        }
    )
    db.upsert_automation_run_sync(
        {
            "run_id": "child_B",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-21T10:05:00+08:00",
            "payload": {
                "supersedes_run_id": "corrupt_ancestor_A",
                "prior_run_id": "corrupt_ancestor_A",
            },
        }
    )
    is_valid, _ = validate_run_predecessor_ancestry(
        db.get_automation_run_sync("child_B"), db=db
    )
    assert not is_valid

    # Valid root run with snapshot source_ref
    is_valid, pred = validate_run_predecessor_ancestry(
        {
            "payload": {
                "supersedes_run_id": None,
                "prior_run_id": None,
                "market_universe_snapshot_id": "snap_1",
            },
            "source_ref": "snap_1",
        }
    )
    assert is_valid and pred is None


def test_find_prior_run_and_run_due_rejects_contradictory_historical_predecessor(
    tmp_path,
):
    """find_prior_market_universe_run skips rows with contradictory ancestry."""
    from server.services.market.market_universe_runs import (
        find_prior_market_universe_run,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"

    # Seed corrupt row with contradictory predecessor aliases
    db.upsert_automation_run_sync(
        {
            "run_id": "corrupt_predecessor_run",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-20",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-20T10:00:00+08:00",
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "supersedes_run_id": "run_1",
                "prior_run_id": "run_2_contradicts",
            },
        }
    )

    # find_prior_market_universe_run must skip the corrupt row
    assert (
        find_prior_market_universe_run(
            db,
            task_key=task_key,
            trade_date="2026-08-21",
            master_provider_name="unit_fixture",
            daily_provider_name="unit_fixture",
        )
        is None
    )

    # Seed valid root run and older valid successor
    db.upsert_automation_run_sync(
        {
            "run_id": "root_run",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-18",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-18T10:00:00+08:00",
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "supersedes_run_id": None,
                "prior_run_id": None,
            },
        }
    )
    db.upsert_automation_run_sync(
        {
            "run_id": "valid_older_predecessor",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-19",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-19T10:00:00+08:00",
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-21",
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "supersedes_run_id": "root_run",
                "prior_run_id": "root_run",
            },
        }
    )

    found = find_prior_market_universe_run(
        db,
        task_key=task_key,
        trade_date="2026-08-21",
        master_provider_name="unit_fixture",
        daily_provider_name="unit_fixture",
    )
    assert found is not None
    assert found["run_id"] == "valid_older_predecessor"


def test_ancestor_chain_traversal_supports_deep_acyclic_chains_beyond_ten_links(
    tmp_path,
):
    """validate_run_predecessor_ancestry traverses acyclic predecessor chains beyond ten links without artificial limits."""
    from server.services.market.market_universe_runs import (
        find_prior_market_universe_run,
        validate_run_predecessor_ancestry,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"
    trade_date = "2026-08-21"

    # Chain 13 runs: run_00 (root) through run_12 (depth 12 > 10)
    for i in range(13):
        pred_id = f"run_{i - 1:02d}" if i > 0 else None
        db.upsert_automation_run_sync(
            {
                "run_id": f"run_{i:02d}",
                "run_type": "market_universe_sync",
                "run_date": "2026-08-21",
                "status": "failed",
                "execution_mode": "market_data_ingestion",
                "started_at": f"2026-08-21T10:{i:02d}:00+08:00",
                "payload": {
                    "task_key": task_key,
                    "trade_date": trade_date,
                    "security_master_provider": "unit_fixture",
                    "daily_bar_provider": "unit_fixture",
                    "supersedes_run_id": pred_id,
                    "prior_run_id": pred_id,
                },
            }
        )

    row_12 = db.get_automation_run_sync("run_12")
    assert row_12 is not None
    is_valid, pred = validate_run_predecessor_ancestry(
        row_12,
        db=db,
        task_key=task_key,
        trade_date=trade_date,
        master_provider_name="unit_fixture",
        daily_provider_name="unit_fixture",
    )
    assert is_valid is True
    assert pred == "run_11"

    prior = find_prior_market_universe_run(
        db,
        task_key=task_key,
        trade_date=trade_date,
        master_provider_name="unit_fixture",
        daily_provider_name="unit_fixture",
    )
    assert prior is not None
    assert prior["run_id"] == "run_12"


def test_production_run_due_rejects_contradictory_completed_and_recovers_from_self_linked_failure(
    tmp_path,
):
    """Production run_due refuses to reuse contradictory completed rows and recovers from self-linked failures."""
    from server.services.market.market_universe_truth import (
        MarketUniversePolicy,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    policy = MarketUniversePolicy(minimum_history_rows=2)
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-01"
        ),
        data_store=store,
        source=_Source(),
        policy=policy,
    )
    t = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    trade_date = "2026-08-21"
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"

    # Part 1: Real production run_due produces legitimate qualified completed run
    run_1 = service.run_due(now=t)
    assert run_1["status"] == "completed"
    p1 = json.loads(run_1["payload_json"])
    run_1_id = run_1["run_id"]
    val_policy_id = p1["validation_policy_id"]
    policy_fp = p1["policy_fingerprint"]

    # Corrupt run_1 in DB so its only defect is contradictory ancestry
    p1_corrupt = dict(p1)
    p1_corrupt["supersedes_run_id"] = "attempt_A"
    p1_corrupt["prior_run_id"] = "attempt_B_contradicts"
    db.upsert_automation_run_sync(
        {
            **run_1,
            "payload": p1_corrupt,
        }
    )

    # Production run_due must NOT reuse the exact-ID row because of contradictory ancestry!
    # Instead, it must re-execute, collide in _record_run, reject collision reuse, and insert a new completed run!
    run_2 = service.run_due(now=t + timedelta(minutes=5))
    assert run_2["status"] == "completed"
    assert run_2["run_id"] != run_1_id
    assert run_2["source_ref"] != run_1_id
    p2 = json.loads(run_2["payload_json"])
    assert p2["supersedes_run_id"] == p2["prior_run_id"]
    # The original corrupted row in DB remains completely intact and unchanged
    orig_in_db = db.get_automation_run_sync(run_1_id)
    assert orig_in_db is not None
    p_orig = json.loads(orig_in_db["payload_json"])
    assert p_orig["supersedes_run_id"] == "attempt_A"
    assert p_orig["prior_run_id"] == "attempt_B_contradicts"

    # Part 2: Self-linked failure must NOT suppress recovery in run_due
    self_linked_id = "market_universe_sync:2026-08-21:self_linked_failure"
    db.upsert_automation_run_sync(
        {
            "run_id": self_linked_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": t.isoformat(),
            "finished_at": t.isoformat(),
            "source_ref": self_linked_id,
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "task_key": task_key,
                "trade_date": trade_date,
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "validation_policy_id": val_policy_id,
                "policy_fingerprint": policy_fp,
                "retryable": False,
                "supersedes_run_id": self_linked_id,
                "prior_run_id": self_linked_id,
            },
        }
    )

    # Production run_due must ignore the self-linked unretryable failure and recover!
    run_result = service.run_due(now=t + timedelta(hours=1))
    assert run_result["status"] == "completed"
    assert run_result["run_id"] != self_linked_id
    assert run_result["source_ref"] != self_linked_id
    p_run = json.loads(run_result["payload_json"])
    assert p_run.get("supersedes_run_id") != self_linked_id
    assert p_run.get("prior_run_id") != self_linked_id

    # Part 3: Failure under identical policy throttles, while superseded policy allows fresh execution
    evidence_fp = p1["evidence_fingerprint"]
    snapshot_id = p1["market_universe_snapshot_id"]
    throttled_fail_id = "market_universe_sync:2026-08-21:matching_policy_fail"
    db.upsert_automation_run_sync(
        {
            "run_id": throttled_fail_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": (t + timedelta(hours=2)).isoformat(),
            "finished_at": (t + timedelta(hours=2)).isoformat(),
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "task_key": task_key,
                "trade_date": trade_date,
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "validation_policy_id": val_policy_id,
                "coverage_validation_policy_id": val_policy_id,
                "policy_fingerprint": policy_fp,
                "evidence_fingerprint": evidence_fp,
                "coverage_evidence_fingerprint": evidence_fp,
                "market_universe_snapshot_id": snapshot_id,
                "retryable": False,
            },
        }
    )
    # When policy and evidence match unretryable failure, run_due is throttled
    run_throttled = service.run_due(now=t + timedelta(hours=2, minutes=1))
    assert run_throttled["status"] == "failed"
    assert run_throttled["run_id"] == throttled_fail_id

    # Part 3b: Conflicting coverage policy alias does NOT suppress retry
    conflicting_policy_fail_id = (
        "market_universe_sync:2026-08-21:conflicting_policy_fail"
    )
    db.upsert_automation_run_sync(
        {
            "run_id": conflicting_policy_fail_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": (t + timedelta(hours=2, minutes=3)).isoformat(),
            "finished_at": (t + timedelta(hours=2, minutes=3)).isoformat(),
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "task_key": task_key,
                "trade_date": trade_date,
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "validation_policy_id": val_policy_id,
                "coverage_validation_policy_id": "conflicting_policy_v0",
                "policy_fingerprint": policy_fp,
                "evidence_fingerprint": evidence_fp,
                "coverage_evidence_fingerprint": evidence_fp,
                "market_universe_snapshot_id": snapshot_id,
                "retryable": False,
            },
        }
    )
    run_conflicting_policy = service.run_due(now=t + timedelta(hours=2, minutes=4))
    assert run_conflicting_policy["status"] == "completed"
    assert run_conflicting_policy["run_id"] != conflicting_policy_fail_id

    # Part 3c: Conflicting coverage evidence alias does NOT suppress retry
    conflicting_ev_fail_id = "market_universe_sync:2026-08-21:conflicting_ev_fail"
    db.upsert_automation_run_sync(
        {
            "run_id": conflicting_ev_fail_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": (t + timedelta(hours=2, minutes=5)).isoformat(),
            "finished_at": (t + timedelta(hours=2, minutes=5)).isoformat(),
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "task_key": task_key,
                "trade_date": trade_date,
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "validation_policy_id": val_policy_id,
                "coverage_validation_policy_id": val_policy_id,
                "policy_fingerprint": policy_fp,
                "evidence_fingerprint": evidence_fp,
                "coverage_evidence_fingerprint": "conflicting_evidence_fingerprint_old",
                "market_universe_snapshot_id": snapshot_id,
                "retryable": False,
            },
        }
    )
    run_conflicting_ev = service.run_due(now=t + timedelta(hours=2, minutes=6))
    assert run_conflicting_ev["status"] == "completed"
    assert run_conflicting_ev["run_id"] != conflicting_ev_fail_id

    # When policy changes, identical evidence does NOT suppress execution
    superseded_fail_id = "market_universe_sync:2026-08-21:superseded_policy_fail"
    db.upsert_automation_run_sync(
        {
            "run_id": superseded_fail_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-21",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": (t + timedelta(hours=2, minutes=7)).isoformat(),
            "finished_at": (t + timedelta(hours=2, minutes=7)).isoformat(),
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "task_key": task_key,
                "trade_date": trade_date,
                "security_master_provider": "unit_fixture",
                "daily_bar_provider": "unit_fixture",
                "validation_policy_id": "superseded_policy_v0",
                "policy_fingerprint": "superseded_fingerprint_00",
                "evidence_fingerprint": evidence_fp,
                "coverage_evidence_fingerprint": evidence_fp,
                "market_universe_snapshot_id": snapshot_id,
                "retryable": False,
            },
        }
    )
    run_policy_change = service.run_due(now=t + timedelta(hours=2, minutes=10))
    assert run_policy_change["status"] == "completed"
    assert run_policy_change["run_id"] != superseded_fail_id


def test_listing_inside_history_window_produces_fingerprint_and_reuses_completed(
    tmp_path,
):
    """When a stock lists midway through history window, complete coverage produces fingerprint and reuses completed."""
    from server.services.market.market_universe_coverage import (
        compute_market_coverage_evidence_fingerprint,
    )
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")

    # Day 1: only stock A is listed (1 row). Day 2: stock A and stock B are listed (2 rows).
    dates = ["2026-08-20", "2026-08-21"]
    members = normalize_a_share_members(["600000", "600001"])
    member_metadata = [
        {"symbol": "600000", "list_date": "2026-01-01"},
        {"symbol": "600001", "list_date": "2026-08-21"},  # Lists on Day 2!
    ]
    t_cap = datetime(2026, 8, 21, 9, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    store.save_market_universe_snapshot(
        trade_date="2026-08-21",
        provider_name="unit_fixture",
        members=members,
        source_metadata=member_metadata,
        capture_started_at=t_cap,
        capture_completed_at=t_cap,
    )

    # Ingest daily bars: Day 1 has 1 bar (600000), Day 2 has 2 bars (600000, 600001)
    df_day1 = pd.DataFrame(
        [
            {
                "symbol": "600000",
                "timestamp": "2026-08-20T15:00:00+08:00",
                "open": 10.0,
                "high": 10.5,
                "low": 9.8,
                "close": 10.2,
                "volume": 1000,
                "amount": 10200,
            }
        ]
    )
    df_day2 = pd.DataFrame(
        [
            {
                "symbol": "600000",
                "timestamp": "2026-08-21T15:00:00+08:00",
                "open": 10.2,
                "high": 10.6,
                "low": 10.0,
                "close": 10.4,
                "volume": 1000,
                "amount": 10400,
            },
            {
                "symbol": "600001",
                "timestamp": "2026-08-21T15:00:00+08:00",
                "open": 20.0,
                "high": 20.5,
                "low": 19.8,
                "close": 20.2,
                "volume": 500,
                "amount": 10100,
            },
        ]
    )
    store.ingest_market_daily_batch(
        trade_date="2026-08-20", provider_name="unit_fixture", bars=df_day1
    )
    store.ingest_market_daily_batch(
        trade_date="2026-08-21", provider_name="unit_fixture", bars=df_day2
    )

    receipts = store.list_market_daily_ingestion_receipts(
        start_date="2026-08-20", end_date="2026-08-21", provider_name="unit_fixture"
    )

    # 1. Fingerprint is computed properly despite Day 1 having 1 row (< len(members) == 2)
    fp = compute_market_coverage_evidence_fingerprint(
        snapshot_id="test_snap",
        trading_dates=dates,
        receipts=receipts,
        members=["600000", "600001"],
        member_metadata=member_metadata,
    )
    assert fp is not None

    # 2. End-to-end service execution verifies completion and deterministic reuse
    class _IpoSource:
        def __init__(self):
            self.daily_fetch_calls = 0

        def list_symbols(self):
            return ["600000", "600001"]

        def list_symbol_metadata(self):
            return [
                {"symbol": "600000", "display_name": "老股", "list_date": "2026-01-01"},
                {"symbol": "600001", "display_name": "新股", "list_date": "2026-08-21"},
            ]

        def fetch_market_daily_bars(self, trade_date: str):
            self.daily_fetch_calls += 1
            return pd.DataFrame()

    ipo_source = _IpoSource()
    policy = MarketUniversePolicy(
        panel_size=1,
        allocation_slots=1,
        minimum_master_member_count=2,
        minimum_history_rows=2,
    )
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture",
            tushare_token="",
            start_date="2026-08-20",
        ),
        data_store=store,
        source=ipo_source,
        policy=policy,
    )

    t_run = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    res1 = service.run_due(now=t_run)
    assert res1["status"] == "completed"
    payload1 = json.loads(res1["payload_json"])
    assert payload1.get("evidence_fingerprint") is not None
    assert payload1.get("full_market_uncovered_symbol_session_count") == 0

    daily_calls_prior = ipo_source.daily_fetch_calls

    # Second call must reuse res1 identically with 0 additional provider calls
    res2 = service.run_due(now=t_run)
    assert res2["run_id"] == res1["run_id"]
    assert res2["status"] == "completed"
    assert ipo_source.daily_fetch_calls == daily_calls_prior


def test_is_qualified_market_universe_coverage_run_strict_types():
    """is_qualified_market_universe_coverage_run strictly validates types and rejects malformed values."""
    from server.services.market.market_universe_coverage import (
        MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        is_qualified_market_universe_coverage_run,
    )

    base_payload = {
        "validation_policy_id": MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        "policy_fingerprint": "p_fp",
        "market_universe_snapshot_id": "snap_1",
        "evidence_fingerprint": "ev_fp",
        "full_market_history_frozen": True,
        "blockers": [],
        "full_market_partial_receipt_dates": [],
        "full_market_missing_receipt_dates": [],
        "full_market_uncovered_symbol_session_count": 0,
        "full_market_missing_receipt_date_count": 0,
        "full_market_partial_receipt_date_count": 0,
        "full_market_daily_receipt_count": 10,
    }

    def _make_run(payload):
        return {
            "status": "completed",
            "payload_json": json.dumps(payload),
        }

    # Baseline valid run qualifies
    assert is_qualified_market_universe_coverage_run(
        _make_run(base_payload),
        expected_snapshot_id="snap_1",
        expected_fingerprint="ev_fp",
        expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        expected_policy_fingerprint="p_fp",
    )

    # Disqualify if full_market_history_frozen is a truthy string instead of True boolean
    p_bad_frozen = dict(base_payload, full_market_history_frozen="false")
    assert not is_qualified_market_universe_coverage_run(
        _make_run(p_bad_frozen),
        expected_snapshot_id="snap_1",
        expected_fingerprint="ev_fp",
        expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        expected_policy_fingerprint="p_fp",
    )

    # Disqualify if uncovered count is a non-digit string or negative or boolean
    for bad_uncovered in ["broken", -1, True, False, 1]:
        p = dict(base_payload, full_market_uncovered_symbol_session_count=bad_uncovered)
        assert not is_qualified_market_universe_coverage_run(
            _make_run(p),
            expected_snapshot_id="snap_1",
            expected_fingerprint="ev_fp",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint="p_fp",
        )

    # Disqualify if daily receipt count is <= 0 or non-int
    for bad_receipt_count in [0, -5, "broken", False]:
        p = dict(base_payload, full_market_daily_receipt_count=bad_receipt_count)
        assert not is_qualified_market_universe_coverage_run(
            _make_run(p),
            expected_snapshot_id="snap_1",
            expected_fingerprint="ev_fp",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint="p_fp",
        )

    # Disqualify if blockers, partial dates, or missing dates are non-lists or non-empty
    for field in [
        "blockers",
        "full_market_partial_receipt_dates",
        "full_market_missing_receipt_dates",
    ]:
        for bad_val in [None, "", 0, {}, "none", ["item"]]:
            p = dict(base_payload, **{field: bad_val})
            assert not is_qualified_market_universe_coverage_run(
                _make_run(p),
                expected_snapshot_id="snap_1",
                expected_fingerprint="ev_fp",
                expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
                expected_policy_fingerprint="p_fp",
            )

    # Disqualify if policy alias counterpart contains falsy malformed value
    for bad_counterpart in ["", None, False, 0, "wrong"]:
        p_bad_alias = dict(
            base_payload,
            validation_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            coverage_validation_policy_id=bad_counterpart,
        )
        assert not is_qualified_market_universe_coverage_run(
            _make_run(p_bad_alias),
            expected_snapshot_id="snap_1",
            expected_fingerprint="ev_fp",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint="p_fp",
        )

    # Disqualify if evidence fingerprint alias counterpart contains falsy malformed value
    for bad_counterpart in ["", None, False, 0, "wrong"]:
        p_bad_fp_alias = dict(
            base_payload,
            evidence_fingerprint="ev_fp",
            coverage_evidence_fingerprint=bad_counterpart,
        )
        assert not is_qualified_market_universe_coverage_run(
            _make_run(p_bad_fp_alias),
            expected_snapshot_id="snap_1",
            expected_fingerprint="ev_fp",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint="p_fp",
        )

    # Disqualify if neither policy alias or neither fingerprint alias is present
    p_no_policy = dict(base_payload)
    p_no_policy.pop("validation_policy_id", None)
    p_no_policy.pop("coverage_validation_policy_id", None)
    assert not is_qualified_market_universe_coverage_run(
        _make_run(p_no_policy),
        expected_snapshot_id="snap_1",
        expected_fingerprint="ev_fp",
        expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        expected_policy_fingerprint="p_fp",
    )

    p_no_fp = dict(base_payload)
    p_no_fp.pop("evidence_fingerprint", None)
    p_no_fp.pop("coverage_evidence_fingerprint", None)
    assert not is_qualified_market_universe_coverage_run(
        _make_run(p_no_fp),
        expected_snapshot_id="snap_1",
        expected_fingerprint="ev_fp",
        expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        expected_policy_fingerprint="p_fp",
    )

    # Disqualify if task_key does not match expected_task_key
    p_bad_task_key = dict(base_payload, task_key="other_task_key")
    assert not is_qualified_market_universe_coverage_run(
        _make_run(p_bad_task_key),
        expected_snapshot_id="snap_1",
        expected_fingerprint="ev_fp",
        expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        expected_policy_fingerprint="p_fp",
        expected_task_key="expected_task_key",
    )

    # Qualify if task_key matches expected_task_key
    p_good_task_key = dict(base_payload, task_key="expected_task_key")
    assert is_qualified_market_universe_coverage_run(
        _make_run(p_good_task_key),
        expected_snapshot_id="snap_1",
        expected_fingerprint="ev_fp",
        expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        expected_policy_fingerprint="p_fp",
        expected_task_key="expected_task_key",
    )

    # Disqualify if embedded policy is not a Mapping
    for bad_policy in ["broken", 123, ["policy"], True]:
        p_bad_policy = dict(base_payload, policy=bad_policy)
        assert not is_qualified_market_universe_coverage_run(
            _make_run(p_bad_policy),
            expected_snapshot_id="snap_1",
            expected_fingerprint="ev_fp",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint="p_fp",
        )

    # Disqualify if embedded policy content does not match claimed fingerprint
    from server.contracts.content_identity import content_fingerprint

    real_policy = {"minimum_history_rows": 60, "panel_size": 20}
    real_policy_fp = content_fingerprint(real_policy)
    forged_policy = {"minimum_history_rows": 2, "panel_size": 20}
    p_forged = dict(
        base_payload,
        policy=forged_policy,
        policy_fingerprint=real_policy_fp,
    )
    assert not is_qualified_market_universe_coverage_run(
        _make_run(p_forged),
        expected_snapshot_id="snap_1",
        expected_fingerprint="ev_fp",
        expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        expected_policy_fingerprint=real_policy_fp,
    )

    # Qualify if embedded policy content matches claimed and expected fingerprint
    p_valid_policy = dict(
        base_payload,
        policy=real_policy,
        policy_fingerprint=real_policy_fp,
    )
    assert is_qualified_market_universe_coverage_run(
        _make_run(p_valid_policy),
        expected_snapshot_id="snap_1",
        expected_fingerprint="ev_fp",
        expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        expected_policy_fingerprint=real_policy_fp,
    )


def test_market_universe_automation_requires_atomic_inserter(tmp_path):
    """MarketUniverseAutomationService raises TypeError when db lacks insert_automation_run_if_absent_sync."""
    dummy_db = SimpleNamespace(
        get_automation_run_sync=lambda rid: None,
        upsert_automation_run_sync=lambda run: run,
    )
    with pytest.raises(
        TypeError,
        match="market_universe_automation_requires_atomic_run_inserter",
    ):
        MarketUniverseAutomationService(
            db=dummy_db,
            config=SimpleNamespace(
                data_source="unit_fixture",
                tushare_token="",
                start_date="2026-04-01",
            ),
            data_store=DataStore(tmp_path / "market"),
            source=_Source(),
        )


def test_historical_legacy_fixture_reuse_and_collision_consistency_preserves_lineage(
    tmp_path,
):
    """Historical keyless legacy runs qualify consistently across discovery, reuse, and collision handling."""
    from server.services.market.market_universe_runs import (
        market_universe_legacy_candidate_ids,
    )
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    trade_date = "2026-08-21"
    master_provider = "unit_fixture"
    daily_provider = "unit_fixture"
    task_key = f"market_universe_sync:{master_provider}:{daily_provider}:{trade_date}"
    legacy_ids = market_universe_legacy_candidate_ids(
        master_provider, daily_provider, trade_date, task_key
    )

    # Seed historical v7 keyless root with scope fields
    v7_root_id = (
        f"market_universe_sync:v7:{master_provider}:{daily_provider}:{trade_date}"
    )
    t_v7 = datetime(2026, 8, 20, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    db.upsert_automation_run_sync(
        {
            "run_id": v7_root_id,
            "run_type": "market_universe_sync",
            "run_date": "2026-08-20",
            "status": "completed",
            "execution_mode": "market_data_ingestion",
            "started_at": t_v7.isoformat(),
            "finished_at": t_v7.isoformat(),
            "payload": {
                "schema_version": "karkinos.market_universe_automation.v7",
                "trade_date": trade_date,
                "security_master_provider": master_provider,
                "daily_bar_provider": daily_provider,
                "supersedes_run_id": None,
                "prior_run_id": None,
            },
        }
    )

    policy = MarketUniversePolicy(minimum_history_rows=2)
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-01"
        ),
        data_store=DataStore(tmp_path / "market"),
        source=_Source(),
        policy=policy,
    )
    t_run = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    # 1. Derive completion through production run_due; adopts v7_root_id as predecessor
    run_1 = service.run_due(now=t_run)
    assert run_1["status"] == "completed"
    assert run_1["source_ref"] == v7_root_id
    p1 = json.loads(run_1["payload_json"])
    assert p1["supersedes_run_id"] == v7_root_id
    assert p1["prior_run_id"] == v7_root_id
    assert p1["task_key"] == task_key

    # 2. Assert exact-ID reuse on second invocation
    run_2 = service.run_due(now=t_run + timedelta(minutes=5))
    assert run_2["run_id"] == run_1["run_id"]
    assert run_2["status"] == "completed"

    # 3. Verify original historical v7 row remains completely untouched
    orig_v7 = db.get_automation_run_sync(v7_root_id)
    assert orig_v7 is not None
    assert orig_v7["started_at"] == t_v7.isoformat()
    p_v7 = json.loads(orig_v7["payload_json"])
    assert p_v7["schema_version"] == "karkinos.market_universe_automation.v7"
    assert p_v7["supersedes_run_id"] is None


def test_pending_calendar_blocked_run_reuse_and_foreign_collision_preservation(
    tmp_path,
):
    """Pending calendar-blocked runs reuse on same scope, reject corrupt lineage, and preserve rows on foreign collision."""
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    store = DataStore(tmp_path / "market")
    policy = MarketUniversePolicy(minimum_history_rows=2)
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-01"
        ),
        data_store=store,
        source=_Source(),
        policy=policy,
    )
    sunday = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    run_date = "2026-08-23"
    pending_id = f"market_universe_sync:pending:{run_date}"

    # 1. First run records calendar-blocked pending run
    res1 = service.run_due(now=sunday)
    assert res1["status"] == "blocked"
    assert res1["run_id"] == pending_id

    # 2. Second run reuses the existing pending run via lookup
    res2 = service.run_due(now=sunday + timedelta(minutes=5))
    assert res2["run_id"] == pending_id
    assert res2["status"] == "blocked"

    # 3. Simulate same-scope race at insert collision: returns existing pending row
    race_res = service._record_run(
        run_id=pending_id,
        run_date=run_date,
        status="blocked",
        now=sunday + timedelta(minutes=6),
        payload={
            **service._base_payload("unit_fixture", "unit_fixture"),
            "trade_date": None,
            "blockers": ["verified_closed_trading_date_unavailable"],
            "retryable": True,
        },
    )
    assert race_res["run_id"] == pending_id

    # 4. Corrupt lineage rejection: alter pending row in DB to have self-referencing lineage
    db.upsert_automation_run_sync(
        {
            **res1,
            "source_ref": pending_id,
            "payload": {
                **json.loads(res1["payload_json"]),
                "supersedes_run_id": pending_id,
                "prior_run_id": pending_id,
            },
        }
    )
    res_corrupt_rejected = service.run_due(now=sunday + timedelta(minutes=7))
    assert res_corrupt_rejected["status"] == "blocked"
    assert res_corrupt_rejected["run_id"] != pending_id
    assert res_corrupt_rejected["source_ref"] != pending_id

    # 5. Foreign collision: clean DB with foreign run at pending_id
    db_foreign = AppDatabase(tmp_path / "app_foreign.db")
    db_foreign.init_sync()
    foreign_row = {
        "run_id": pending_id,
        "run_type": "foreign_automation_type",
        "run_date": run_date,
        "status": "blocked",
        "execution_mode": "market_data_ingestion",
        "started_at": sunday.isoformat(),
        "finished_at": sunday.isoformat(),
        "payload": {
            "trade_date": None,
            "security_master_provider": "unit_fixture",
            "daily_bar_provider": "unit_fixture",
            "blockers": ["verified_closed_trading_date_unavailable"],
        },
    }
    db_foreign.upsert_automation_run_sync(foreign_row)

    service_foreign = MarketUniverseAutomationService(
        db=db_foreign,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-01"
        ),
        data_store=DataStore(tmp_path / "market_foreign"),
        source=_Source(),
        policy=policy,
    )
    # Call 1: rejects foreign row, derives alternative stable ID, and does not adopt foreign row as predecessor
    res_foreign_1 = service_foreign.run_due(now=sunday)
    assert res_foreign_1["status"] == "blocked"
    assert res_foreign_1["run_id"] != pending_id
    assert res_foreign_1["source_ref"] is None
    p_foreign_1 = json.loads(res_foreign_1["payload_json"])
    assert p_foreign_1.get("supersedes_run_id") is None
    expected_alt_id = (
        f"market_universe_sync:pending:{run_date}:unit_fixture:unit_fixture"
    )
    assert res_foreign_1["run_id"] == expected_alt_id

    # Call 2 (5 minutes later): reuses the alternative stable pending run without creating another record
    res_foreign_2 = service_foreign.run_due(now=sunday + timedelta(minutes=5))
    assert res_foreign_2["run_id"] == expected_alt_id
    assert res_foreign_2["status"] == "blocked"

    # Audit record count is exactly 2 (the foreign row + the single alternative pending run)
    all_runs = db_foreign.list_automation_runs_sync(limit=10)
    assert len(all_runs) == 2
    orig_foreign = db_foreign.get_automation_run_sync(pending_id)
    assert orig_foreign is not None
    assert orig_foreign["run_type"] == "foreign_automation_type"


def test_run_due_rejects_exact_id_and_collision_reuse_on_conflicting_provider(
    tmp_path,
):
    """run_due rejects exact-ID and collision reuse when candidate row has conflicting daily provider."""
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    policy = MarketUniversePolicy(minimum_history_rows=2)
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-01"
        ),
        data_store=store,
        source=_Source(),
        policy=policy,
    )
    t = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    run_1 = service.run_due(now=t)
    assert run_1["status"] == "completed"
    run_1_id = run_1["run_id"]
    p1 = json.loads(run_1["payload_json"])

    # Alter daily provider in payload of exact deterministic row in DB
    p1_bad_provider = dict(p1)
    p1_bad_provider["daily_bar_provider"] = "conflicting_provider"
    db.upsert_automation_run_sync(
        {
            **run_1,
            "payload": p1_bad_provider,
        }
    )

    # run_due must reject exact-ID and collision reuse, creating a new completion
    run_2 = service.run_due(now=t + timedelta(minutes=5))
    assert run_2["status"] == "completed"
    assert run_2["run_id"] != run_1_id
    assert run_2["source_ref"] != run_1_id
    p2 = json.loads(run_2["payload_json"])
    assert p2.get("supersedes_run_id") != run_1_id

    # Conflicting row in DB remains preserved and untouched
    orig = db.get_automation_run_sync(run_1_id)
    assert orig is not None
    assert (
        json.loads(orig["payload_json"])["daily_bar_provider"] == "conflicting_provider"
    )


def test_run_due_rejects_exact_id_and_collision_reuse_on_foreign_run_type(
    tmp_path,
):
    """run_due rejects exact-ID and collision reuse when candidate row has foreign run_type."""
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    policy = MarketUniversePolicy(minimum_history_rows=2)
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-01"
        ),
        data_store=store,
        source=_Source(),
        policy=policy,
    )
    t = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    run_1 = service.run_due(now=t)
    assert run_1["status"] == "completed"
    run_1_id = run_1["run_id"]

    # Alter run_type in DB
    db.upsert_automation_run_sync(
        {
            **run_1,
            "run_type": "foreign_automation_type",
            "payload": json.loads(run_1["payload_json"]),
        }
    )

    # run_due must reject exact-ID and collision reuse, creating a new completion
    run_2 = service.run_due(now=t + timedelta(minutes=5))
    assert run_2["status"] == "completed"
    assert run_2["run_id"] != run_1_id
    assert run_2["source_ref"] != run_1_id
    p2 = json.loads(run_2["payload_json"])
    assert p2.get("supersedes_run_id") != run_1_id

    # Foreign row in DB remains preserved
    orig = db.get_automation_run_sync(run_1_id)
    assert orig is not None
    assert orig["run_type"] == "foreign_automation_type"


def test_collision_predecessor_adoption_rejects_scope_conflicts(
    tmp_path,
):
    """Collision predecessor adoption rejects colliding rows with conflicting daily provider at fingerprinted ID."""
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")
    policy = MarketUniversePolicy(minimum_history_rows=2)
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-01"
        ),
        data_store=store,
        source=_Source(),
        policy=policy,
    )
    t = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    trade_date = "2026-08-21"
    task_key = f"market_universe_sync:unit_fixture:unit_fixture:{trade_date}"

    # Determine fingerprinted ID produced from current verified snapshot and receipts
    run_initial = service.run_due(now=t)
    assert run_initial["status"] == "completed"
    fingerprinted_id = run_initial["run_id"]

    # Clean DB sharing the same store and verified snapshot to ensure identical capture timestamp and target execution ID
    bad_colliding_row = {
        "run_id": fingerprinted_id,
        "run_type": "market_universe_sync",
        "run_date": trade_date,
        "status": "failed",
        "execution_mode": "market_data_ingestion",
        "started_at": t.isoformat(),
        "finished_at": t.isoformat(),
        "payload": {
            "task_key": task_key,
            "trade_date": trade_date,
            "security_master_provider": "unit_fixture",
            "daily_bar_provider": "conflicting_provider",
            "supersedes_run_id": None,
            "prior_run_id": None,
        },
    }
    db.upsert_automation_run_sync(bad_colliding_row)

    # Execute run_due: targets fingerprinted_id, collides, must NOT adopt it as predecessor
    result = service.run_due(now=t + timedelta(minutes=5))
    assert result["status"] == "completed"
    assert result["run_id"] != fingerprinted_id
    assert result["source_ref"] != fingerprinted_id
    p_result = json.loads(result["payload_json"])
    assert p_result.get("supersedes_run_id") != fingerprinted_id
    assert p_result.get("prior_run_id") != fingerprinted_id

    # Verify colliding row remains untouched
    orig = db.get_automation_run_sync(fingerprinted_id)
    assert orig is not None
    assert orig["status"] == "failed"


def test_failed_run_with_null_coverage_fingerprint_throttled_during_backoff(
    tmp_path,
):
    """Failed run with null coverage evidence fingerprint is throttled during backoff window when primary fingerprint matches."""
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")

    symbols = [f"{600000 + i:06d}" for i in range(50)]
    dates = ["2026-08-17", "2026-08-18", "2026-08-19", "2026-08-20", "2026-08-21"]

    # Pre-ingest verified receipts covering all listing-eligible sessions for 5 trading dates
    for d in dates:
        active = symbols if d == "2026-08-21" else symbols[:35]
        frame = pd.DataFrame(
            {
                "symbol": active,
                "timestamp": [pd.Timestamp(d)] * len(active),
                "open": [10.0] * len(active),
                "high": [10.1] * len(active),
                "low": [9.9] * len(active),
                "close": [10.0] * len(active),
                "volume": [1_000_000] * len(active),
                "amount": [10_000_000] * len(active),
            }
        )
        store.ingest_market_daily_batch(
            trade_date=d, provider_name="unit_fixture", bars=frame
        )

    class _PartialCoverageSource:
        def list_symbols(self):
            return symbols

        def list_symbol_metadata(self):
            return [
                {
                    "symbol": s,
                    "display_name": s,
                    "provider_symbol": f"{s}.SH",
                    "provider_name": "unit_fixture",
                    "source": "stock_master",
                    "list_date": "2026-01-01" if i < 35 else "2026-08-21",
                }
                for i, s in enumerate(symbols)
            ]

        def fetch_market_daily_bars(self, trade_date: str) -> pd.DataFrame:
            active = symbols if trade_date == "2026-08-21" else symbols[:35]
            return pd.DataFrame(
                {
                    "symbol": active,
                    "timestamp": [pd.Timestamp(trade_date)] * len(active),
                    "open": [10.0] * len(active),
                    "high": [10.1] * len(active),
                    "low": [9.9] * len(active),
                    "close": [10.0] * len(active),
                    "volume": [1_000_000] * len(active),
                    "amount": [10_000_000] * len(active),
                }
            )

    policy = MarketUniversePolicy(
        minimum_master_member_count=50, panel_size=50, minimum_history_rows=5
    )
    t = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    clock_time = t
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-17"
        ),
        data_store=store,
        source=_PartialCoverageSource(),
        policy=policy,
        capture_clock=lambda: clock_time,
    )

    # Pre-create verified stock master snapshot so primary evidence fingerprint is computed
    service._ensure_market_universe_snapshot(
        trade_date="2026-08-21", master_provider_name="unit_fixture"
    )

    # 1. run_due records retryable failure with primary fingerprint and null coverage fingerprint
    run_1 = service.run_due(now=t)
    assert run_1["status"] == "failed"
    p1 = json.loads(run_1["payload_json"])
    assert p1["evidence_fingerprint"] is not None
    assert p1.get("coverage_evidence_fingerprint") is None
    assert p1["retryable"] is True
    assert p1["blockers"] == ["full_market_persisted_bar_coverage_incomplete"]
    run_1_id = run_1["run_id"]

    # 2. Call within backoff (1 minute later) returns the same persisted row without re-scanning
    run_2 = service.run_due(now=t + timedelta(minutes=1))
    assert run_2["run_id"] == run_1_id
    assert run_2["status"] == "failed"

    # 3. Changed immutable evidence during active backoff window (2 minutes later) bypasses backoff
    from server.services.market.market_universe_truth import normalize_a_share_members

    revised_metadata = [
        {
            "symbol": s,
            "display_name": f"Revised {s}",
            "provider_symbol": f"{s}.SH",
            "provider_name": "unit_fixture",
            "source": "stock_master",
            "list_date": "2026-01-01" if i < 35 else "2026-08-21",
        }
        for i, s in enumerate(symbols)
    ]
    store.save_market_universe_snapshot(
        trade_date="2026-08-21",
        provider_name="unit_fixture",
        members=normalize_a_share_members(symbols),
        capture_started_at=t + timedelta(minutes=2),
        capture_completed_at=t + timedelta(minutes=2),
        source_metadata=revised_metadata,
    )
    run_changed = service.run_due(now=t + timedelta(minutes=2))
    assert run_changed["run_id"] != run_1_id
    assert run_changed["source_ref"] == run_1_id
    p_changed = json.loads(run_changed["payload_json"])
    assert p_changed.get("supersedes_run_id") == run_1_id
    assert p_changed.get("prior_run_id") == run_1_id
    assert p_changed["blockers"] == ["full_market_persisted_bar_coverage_incomplete"]
    assert p_changed["evidence_fingerprint"] != p1["evidence_fingerprint"]
    assert p_changed.get("coverage_evidence_fingerprint") is None
    assert p_changed["retryable"] is True

    # 4. Call after backoff expiry (2 hours later) creates a linked successor to run_changed
    run_3 = service.run_due(now=t + timedelta(hours=2))
    assert run_3["status"] == "failed"
    assert run_3["run_id"] != run_changed["run_id"]
    assert run_3["source_ref"] == run_changed["run_id"]
    p3 = json.loads(run_3["payload_json"])
    assert p3.get("supersedes_run_id") == run_changed["run_id"]
    assert p3.get("prior_run_id") == run_changed["run_id"]
    assert p3["blockers"] == ["full_market_persisted_bar_coverage_incomplete"]


def test_historical_deployment_scope_fingerprint_immutability_and_roundtrip():
    """Historical deployment scope fingerprint remains strictly immutable and round-trips through MarketUniversePolicy."""
    from server.services.market.market_universe_truth import (
        FORMULA_PORTFOLIO_POLICY_ID,
        MarketUniversePolicy,
        market_deployment_scope,
    )

    policy = MarketUniversePolicy()
    scope = market_deployment_scope(policy)
    # Exact canonical historical fingerprint referenced by research datasets and immutable observations
    expected_historical_fp = (
        "sha256:887e80eb19f1bbe6df031d1a2b39cf9441129e0093e4ec46d25dea507dfd0153"
    )
    assert scope["deployment_scope_fingerprint"] == expected_historical_fp

    # Roundtrip from_dict preserves the identical deployment scope
    restored = MarketUniversePolicy.from_dict(policy.to_dict())
    assert restored == policy
    restored_scope = market_deployment_scope(restored)
    assert restored_scope["deployment_scope_fingerprint"] == expected_historical_fp

    # Intermediate serialization compatibility: scope including panel_size is valid in consumers
    intermediate_scope = market_deployment_scope(policy, include_panel_size=True)
    assert (
        intermediate_scope["deployment_scope_fingerprint"]
        == "sha256:c3fc3472dc931ab8299b3f4750c1204769dea7007292693264a081e97ebecab4"
    )
    from server.services.research.research_observation_data_preparation import (
        _deployment_scope,
    )

    obs = {
        "source": {
            "selection": {
                "deployment_scope": intermediate_scope,
                "portfolio_policy_id": FORMULA_PORTFOLIO_POLICY_ID,
            }
        }
    }
    assert _deployment_scope(obs) == intermediate_scope


def test_policy_fingerprint_changes_with_panel_size_and_rejects_cross_qualification(
    tmp_path,
):
    """Different panel_size configurations yield different policy fingerprints and reject cross-qualification."""
    from server.ai_runtime.contracts import content_fingerprint
    from server.services.market.market_universe_coverage import (
        MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        automation_coverage_policy_dict,
        is_qualified_market_universe_coverage_run,
    )
    from server.services.market.market_universe_truth import MarketUniversePolicy

    policy_40 = MarketUniversePolicy(panel_size=40, minimum_master_member_count=40)
    policy_50 = MarketUniversePolicy(panel_size=50, minimum_master_member_count=50)
    dict_40 = automation_coverage_policy_dict(policy_40)
    dict_50 = automation_coverage_policy_dict(policy_50)
    fp_40 = content_fingerprint(dict_40)
    fp_50 = content_fingerprint(dict_50)
    assert fp_40 != fp_50

    # Historical policy dict (which omitted panel_size)
    hist_policy_dict = policy_40.to_dict().copy()
    hist_policy_dict.pop("panel_size", None)
    fp_historical_ambiguous = content_fingerprint(hist_policy_dict)
    assert fp_historical_ambiguous != fp_40
    assert fp_historical_ambiguous != fp_50

    # Seed completion under policy_40
    base_payload_40 = {
        "validation_policy_id": MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        "coverage_validation_policy_id": MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        "policy": dict_40,
        "policy_fingerprint": fp_40,
        "evidence_fingerprint": "ev_fp_test",
        "coverage_evidence_fingerprint": "ev_fp_test",
        "market_universe_snapshot_id": "snap_test",
        "task_key": "market_universe_sync:unit_fixture:unit_fixture:2026-08-21",
        "persisted_bar_ready_count": 40,
        "minimum_persisted_bar_ready_count": 40,
        "latest_cross_section_row_count": 40,
        "minimum_latest_cross_section_row_count": 40,
        "market_universe_member_count": 40,
        "full_market_history_frozen": True,
        "blockers": [],
        "full_market_partial_receipt_dates": [],
        "full_market_missing_receipt_dates": [],
        "full_market_uncovered_symbol_session_count": 0,
        "full_market_missing_receipt_date_count": 0,
        "full_market_daily_receipt_count": 5,
    }
    completed_row_40 = {
        "run_id": "test_completion_panel_40",
        "run_type": "market_universe_sync",
        "status": "completed",
        "payload_json": json.dumps(base_payload_40),
    }

    # 1. Under policy_40, completed_row_40 qualifies
    assert (
        is_qualified_market_universe_coverage_run(
            completed_row_40,
            expected_snapshot_id="snap_test",
            expected_fingerprint="ev_fp_test",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=fp_40,
            expected_task_key="market_universe_sync:unit_fixture:unit_fixture:2026-08-21",
            expected_panel_size=40,
        )
        is True
    )

    # 2. Targeted negative guards where expected_policy_fingerprint MATCHES,
    # but specific policy content or count guards independently reject:

    # 2a. Policy dict has missing panel_size (historical format)
    p_missing_panel = dict(base_payload_40)
    policy_without_panel = dict_40.copy()
    policy_without_panel.pop("panel_size", None)
    fp_missing_panel = content_fingerprint(policy_without_panel)
    p_missing_panel["policy"] = policy_without_panel
    p_missing_panel["policy_fingerprint"] = fp_missing_panel
    assert (
        is_qualified_market_universe_coverage_run(
            {"status": "completed", "payload_json": json.dumps(p_missing_panel)},
            expected_snapshot_id="snap_test",
            expected_fingerprint="ev_fp_test",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=fp_missing_panel,
            expected_panel_size=40,
        )
        is False
    )

    # 2b. Policy dict has malformed panel_size (float 40.0 or bool True)
    for bad_panel in (40.0, True, "40"):
        policy_bad_panel = {**dict_40, "panel_size": bad_panel}
        fp_bad_panel = content_fingerprint(policy_bad_panel)
        p_bad_panel = dict(base_payload_40)
        p_bad_panel["policy"] = policy_bad_panel
        p_bad_panel["policy_fingerprint"] = fp_bad_panel
        assert (
            is_qualified_market_universe_coverage_run(
                {"status": "completed", "payload_json": json.dumps(p_bad_panel)},
                expected_snapshot_id="snap_test",
                expected_fingerprint="ev_fp_test",
                expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
                expected_policy_fingerprint=fp_bad_panel,
                expected_panel_size=40,
            )
            is False
        )

    # 2c. Policy content contradictory to claimed fingerprint (minimum_history_rows=2 vs claimed 60)
    p_contradictory_policy = dict(base_payload_40)
    p_contradictory_policy["policy"] = {**dict_40, "minimum_history_rows": 2}
    p_contradictory_policy["policy_fingerprint"] = fp_40
    assert (
        is_qualified_market_universe_coverage_run(
            {"status": "completed", "payload_json": json.dumps(p_contradictory_policy)},
            expected_snapshot_id="snap_test",
            expected_fingerprint="ev_fp_test",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=fp_40,
            expected_panel_size=40,
        )
        is False
    )

    # 2d. Incomplete readiness count under 1000 members (40 ready < 800 required)
    # latest_cross_section_row_count is 1000 so cross-section passes, isolating readiness failure
    p_insufficient_ready = dict(base_payload_40)
    p_insufficient_ready["market_universe_member_count"] = 1000
    p_insufficient_ready["persisted_bar_ready_count"] = 40
    p_insufficient_ready["minimum_persisted_bar_ready_count"] = 800
    p_insufficient_ready["latest_cross_section_row_count"] = 1000
    p_insufficient_ready["minimum_latest_cross_section_row_count"] = 900
    assert (
        is_qualified_market_universe_coverage_run(
            {"status": "completed", "payload_json": json.dumps(p_insufficient_ready)},
            expected_snapshot_id="snap_test",
            expected_fingerprint="ev_fp_test",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=fp_40,
            expected_panel_size=40,
        )
        is False
    )

    # 2e. Incomplete cross-section count under 1000 members (40 cross-section < 900 required)
    # persisted_bar_ready_count is 1000 so readiness passes, isolating cross-section failure
    p_insufficient_cross = dict(base_payload_40)
    p_insufficient_cross["market_universe_member_count"] = 1000
    p_insufficient_cross["persisted_bar_ready_count"] = 1000
    p_insufficient_cross["minimum_persisted_bar_ready_count"] = 800
    p_insufficient_cross["latest_cross_section_row_count"] = 40
    p_insufficient_cross["minimum_latest_cross_section_row_count"] = 900
    assert (
        is_qualified_market_universe_coverage_run(
            {"status": "completed", "payload_json": json.dumps(p_insufficient_cross)},
            expected_snapshot_id="snap_test",
            expected_fingerprint="ev_fp_test",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=fp_40,
            expected_panel_size=40,
        )
        is False
    )

    # 2f. Malformed or non-positive market_universe_member_count
    for bad_members in (None, False, "broken", 0, -10):
        p_bad_members = dict(base_payload_40)
        p_bad_members["market_universe_member_count"] = bad_members
        assert (
            is_qualified_market_universe_coverage_run(
                {"status": "completed", "payload_json": json.dumps(p_bad_members)},
                expected_snapshot_id="snap_test",
                expected_fingerprint="ev_fp_test",
                expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
                expected_policy_fingerprint=fp_40,
                expected_panel_size=40,
            )
            is False
        )

    # 2g. Contradictory member count compared to expected_member_count
    p_member_mismatch = dict(base_payload_40)
    p_member_mismatch["market_universe_member_count"] = 500
    p_member_mismatch["persisted_bar_ready_count"] = 500
    p_member_mismatch["minimum_persisted_bar_ready_count"] = 400
    p_member_mismatch["latest_cross_section_row_count"] = 500
    p_member_mismatch["minimum_latest_cross_section_row_count"] = 450
    assert (
        is_qualified_market_universe_coverage_run(
            {"status": "completed", "payload_json": json.dumps(p_member_mismatch)},
            expected_snapshot_id="snap_test",
            expected_fingerprint="ev_fp_test",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=fp_40,
            expected_panel_size=40,
            expected_member_count=1000,
        )
        is False
    )

    # 2h. Extremely large integer count avoids OverflowError and evaluates correctly
    p_large = dict(base_payload_40)
    p_large["market_universe_member_count"] = 10**400
    p_large["persisted_bar_ready_count"] = 40
    p_large["minimum_persisted_bar_ready_count"] = 40
    assert (
        is_qualified_market_universe_coverage_run(
            {"status": "completed", "payload_json": json.dumps(p_large)},
            expected_snapshot_id="snap_test",
            expected_fingerprint="ev_fp_test",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=fp_40,
            expected_panel_size=40,
        )
        is False
    )

    # 2i. Inconsistent claimed minimum counts rejected even if observed counts pass
    p_bad_min = dict(base_payload_40)
    p_bad_min["market_universe_member_count"] = 1000
    p_bad_min["persisted_bar_ready_count"] = 1000
    p_bad_min["minimum_persisted_bar_ready_count"] = 40  # Should be 800
    p_bad_min["latest_cross_section_row_count"] = 1000
    p_bad_min["minimum_latest_cross_section_row_count"] = 900
    assert (
        is_qualified_market_universe_coverage_run(
            {"status": "completed", "payload_json": json.dumps(p_bad_min)},
            expected_snapshot_id="snap_test",
            expected_fingerprint="ev_fp_test",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=fp_40,
            expected_panel_size=40,
        )
        is False
    )


def test_historical_coverage_under_smaller_panel_size_rejected_in_run_due_with_persisted_evidence(
    tmp_path,
):
    """Production run_due under panel_size=20 completes, but subsequent run_due under panel_size=40 rejects reuse, re-evaluates, and fails."""
    from server.services.market.market_universe_truth import (
        MarketUniversePolicy,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")

    symbols_20 = [f"{600000 + i:06d}" for i in range(20)]
    dates = ["2026-08-17", "2026-08-18", "2026-08-19", "2026-08-20", "2026-08-21"]
    for d in dates:
        frame = pd.DataFrame(
            {
                "symbol": symbols_20,
                "timestamp": [pd.Timestamp(d)] * len(symbols_20),
                "open": [10.0] * len(symbols_20),
                "high": [10.1] * len(symbols_20),
                "low": [9.9] * len(symbols_20),
                "close": [10.0] * len(symbols_20),
                "volume": [1_000_000] * len(symbols_20),
                "amount": [10_000_000] * len(symbols_20),
            }
        )
        store.ingest_market_daily_batch(
            trade_date=d, provider_name="unit_fixture", bars=frame
        )

    class _Source20:
        def list_symbols(self):
            return symbols_20

        def list_symbol_metadata(self):
            return [
                {
                    "symbol": s,
                    "display_name": s,
                    "provider_symbol": f"{s}.SH",
                    "provider_name": "unit_fixture",
                    "source": "stock_master",
                    "list_date": "2026-01-01",
                }
                for s in symbols_20
            ]

        def fetch_market_daily_bars(self, trade_date: str) -> pd.DataFrame:
            return pd.DataFrame(
                {
                    "symbol": symbols_20,
                    "timestamp": [pd.Timestamp(trade_date)] * len(symbols_20),
                    "open": [10.0] * len(symbols_20),
                    "high": [10.1] * len(symbols_20),
                    "low": [9.9] * len(symbols_20),
                    "close": [10.0] * len(symbols_20),
                    "volume": [1_000_000] * len(symbols_20),
                    "amount": [10_000_000] * len(symbols_20),
                }
            )

    t = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    clock_time = t

    # 1. Run under policy panel_size=20
    policy_20 = MarketUniversePolicy(
        minimum_master_member_count=20, panel_size=20, minimum_history_rows=5
    )
    service_20 = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-17"
        ),
        data_store=store,
        source=_Source20(),
        policy=policy_20,
        capture_clock=lambda: clock_time,
    )
    run_20 = service_20.run_due(now=t)
    assert run_20["status"] == "completed"
    orig_20_before = dict(db.get_automation_run_sync(run_20["run_id"]))

    # 2. Upgrade to policy panel_size=40 on the exact same database and market store
    policy_40 = MarketUniversePolicy(
        minimum_master_member_count=20, panel_size=40, minimum_history_rows=5
    )
    service_40 = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-17"
        ),
        data_store=store,
        source=_Source20(),
        policy=policy_40,
        capture_clock=lambda: clock_time,
    )
    # run_due MUST reject reusing the 20-member completion, re-evaluate coverage, and fail because 20 < 40!
    run_40 = service_40.run_due(now=t + timedelta(minutes=5))
    assert run_40["status"] == "failed"
    assert run_40["run_id"] != run_20["run_id"]
    p_40 = json.loads(run_40["payload_json"])
    assert "full_market_persisted_bar_coverage_incomplete" in p_40["blockers"]
    assert "full_market_latest_cross_section_incomplete" in p_40["blockers"]
    assert p_40.get("persisted_bar_ready_count") == 20
    assert p_40.get("minimum_persisted_bar_ready_count") == 40
    assert p_40.get("supersedes_run_id") == run_20["run_id"]

    # Verify original panel_size=20 completed row remains completely untouched
    orig_20_after = dict(db.get_automation_run_sync(run_20["run_id"]))
    assert orig_20_after == orig_20_before


def test_historical_coverage_under_omitted_panel_size_rejected_in_run_due_with_persisted_evidence(
    tmp_path,
):
    """Real market evidence: a genuine historical completion (omitting panel_size from policy) is rejected by run_due under panel_size=40."""
    from server.contracts.content_identity import content_fingerprint
    from server.services.market.market_universe_coverage import (
        MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        compute_market_coverage_evidence_fingerprint,
    )
    from server.services.market.market_universe_truth import (
        MarketUniversePolicy,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(tmp_path / "market")

    # Ingest 20 symbols with complete bars
    symbols_20 = [f"{600000 + i:06d}" for i in range(20)]
    dates = ["2026-08-17", "2026-08-18", "2026-08-19", "2026-08-20", "2026-08-21"]
    for d in dates:
        frame = pd.DataFrame(
            {
                "symbol": symbols_20,
                "timestamp": [pd.Timestamp(d)] * len(symbols_20),
                "open": [10.0] * len(symbols_20),
                "high": [10.1] * len(symbols_20),
                "low": [9.9] * len(symbols_20),
                "close": [10.0] * len(symbols_20),
                "volume": [1_000_000] * len(symbols_20),
                "amount": [10_000_000] * len(symbols_20),
            }
        )
        store.ingest_market_daily_batch(
            trade_date=d, provider_name="unit_fixture", bars=frame
        )

    class _Source20:
        def list_symbols(self):
            return symbols_20

        def list_symbol_metadata(self):
            return [
                {
                    "symbol": s,
                    "display_name": s,
                    "provider_symbol": f"{s}.SH",
                    "provider_name": "unit_fixture",
                    "source": "stock_master",
                    "list_date": "2026-01-01",
                }
                for s in symbols_20
            ]

        def fetch_market_daily_bars(self, trade_date: str) -> pd.DataFrame:
            return pd.DataFrame(
                {
                    "symbol": symbols_20,
                    "timestamp": [pd.Timestamp(trade_date)] * len(symbols_20),
                    "open": [10.0] * len(symbols_20),
                    "high": [10.1] * len(symbols_20),
                    "low": [9.9] * len(symbols_20),
                    "close": [10.0] * len(symbols_20),
                    "volume": [1_000_000] * len(symbols_20),
                    "amount": [10_000_000] * len(symbols_20),
                }
            )

    t = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    clock_time = t

    policy_40 = MarketUniversePolicy(
        minimum_master_member_count=20, panel_size=40, minimum_history_rows=5
    )
    service_40 = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-17"
        ),
        data_store=store,
        source=_Source20(),
        policy=policy_40,
        capture_clock=lambda: clock_time,
    )

    # 1. Pre-seed verified snapshot and genuine historical completion matching parent representation
    # (policy omits panel_size and policy_fingerprint was computed without panel_size)
    service_40._ensure_market_universe_snapshot(
        trade_date="2026-08-21", master_provider_name="unit_fixture"
    )
    snap = store.get_market_universe_snapshot(
        trade_date="2026-08-21", provider_name="unit_fixture"
    )
    assert snap is not None

    parent_policy_dict = policy_40.to_dict()  # Omits panel_size
    parent_policy_fp = content_fingerprint(parent_policy_dict)

    receipts = store.list_market_daily_ingestion_receipts(
        start_date="2026-08-17", end_date="2026-08-21", provider_name="unit_fixture"
    )
    ev_fp = compute_market_coverage_evidence_fingerprint(
        snapshot_id=snap["snapshot_id"],
        trading_dates=dates,
        receipts=receipts,
        members=symbols_20,
        member_metadata=snap.get("member_metadata") or [],
    )
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"
    historical_run_id = "market_universe_sync:2026-08-21:historical_parent_completion"

    historical_row = {
        "run_id": historical_run_id,
        "run_type": "market_universe_sync",
        "run_date": "2026-08-21",
        "status": "completed",
        "execution_mode": "market_data_ingestion",
        "started_at": t.isoformat(),
        "finished_at": t.isoformat(),
        "source_ref": snap["snapshot_id"],
        "payload": {
            "task_key": task_key,
            "trade_date": "2026-08-21",
            "security_master_provider": "unit_fixture",
            "daily_bar_provider": "unit_fixture",
            "validation_policy_id": MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            "coverage_validation_policy_id": MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            "policy": parent_policy_dict,
            "policy_fingerprint": parent_policy_fp,
            "evidence_fingerprint": ev_fp,
            "coverage_evidence_fingerprint": ev_fp,
            "market_universe_snapshot_id": snap["snapshot_id"],
            "market_universe_member_count": 20,
            "persisted_bar_ready_count": 20,
            "minimum_persisted_bar_ready_count": 20,
            "latest_cross_section_row_count": 20,
            "minimum_latest_cross_section_row_count": 20,
            "full_market_history_frozen": True,
            "blockers": [],
            "full_market_partial_receipt_dates": [],
            "full_market_missing_receipt_dates": [],
            "full_market_uncovered_symbol_session_count": 0,
            "full_market_missing_receipt_date_count": 0,
            "full_market_daily_receipt_count": 5,
        },
    }
    db.upsert_automation_run_sync(historical_row)
    orig_before = dict(db.get_automation_run_sync(historical_run_id))

    # 2. Call run_due under current service with panel_size=40:
    # Must reject reusing the historical completion, re-evaluate coverage, and record a failed run!
    run_result = service_40.run_due(now=t + timedelta(minutes=5))
    assert run_result["status"] == "failed"
    assert run_result["run_id"] != historical_run_id
    p_result = json.loads(run_result["payload_json"])
    assert "full_market_persisted_bar_coverage_incomplete" in p_result["blockers"]
    assert "full_market_latest_cross_section_incomplete" in p_result["blockers"]
    assert p_result.get("persisted_bar_ready_count") == 20
    assert p_result.get("minimum_persisted_bar_ready_count") == 40
    assert p_result.get("supersedes_run_id") == historical_run_id

    # Verify historical completed row in DB remains completely untouched
    orig_after = dict(db.get_automation_run_sync(historical_run_id))
    assert orig_after == orig_before


def test_pending_blocked_run_reuse_rejects_cross_scope_ancestors_at_multiple_depths(
    tmp_path,
):
    """Pending blocked run reuse rejects candidate runs whose ancestry contains cross-scope ancestors at depth 1 or depth 2."""
    from server.services.market.market_universe_runs import (
        validate_run_predecessor_ancestry,
    )
    from server.services.market.market_universe_truth import MarketUniversePolicy

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    store = DataStore(tmp_path / "market")
    policy = MarketUniversePolicy(minimum_history_rows=2)
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-01"
        ),
        data_store=store,
        source=_Source(),
        policy=policy,
    )
    t = datetime(2026, 8, 23, 10, 0, tzinfo=ZoneInfo("Asia/Shanghai"))
    run_date = "2026-08-23"

    # Pre-seed conflicting ancestor at depth 2 (different provider)
    conflicting_depth_2 = {
        "run_id": "market_universe_sync:pending:2026-08-23:foreign_ancestor",
        "run_type": "market_universe_sync",
        "run_date": run_date,
        "status": "blocked",
        "execution_mode": "market_data_ingestion",
        "started_at": t.isoformat(),
        "finished_at": t.isoformat(),
        "payload": {
            "security_master_provider": "foreign_master",
            "daily_bar_provider": "foreign_daily",
            "trade_date": None,
            "blockers": ["verified_closed_trading_date_unavailable"],
        },
    }
    db.upsert_automation_run_sync(conflicting_depth_2)

    # Pre-seed pending run at depth 1 matching scope on surface but superseding conflicting_depth_2
    pending_depth_1 = {
        "run_id": "market_universe_sync:pending:2026-08-23:depth_1",
        "run_type": "market_universe_sync",
        "run_date": run_date,
        "status": "blocked",
        "execution_mode": "market_data_ingestion",
        "started_at": t.isoformat(),
        "finished_at": t.isoformat(),
        "source_ref": conflicting_depth_2["run_id"],
        "payload": {
            "security_master_provider": "unit_fixture",
            "daily_bar_provider": "unit_fixture",
            "trade_date": None,
            "blockers": ["verified_closed_trading_date_unavailable"],
            "supersedes_run_id": conflicting_depth_2["run_id"],
            "prior_run_id": conflicting_depth_2["run_id"],
        },
    }
    db.upsert_automation_run_sync(pending_depth_1)

    # Pre-seed pending run at canonical pending ID pointing to depth 1
    canonical_pending_id = f"market_universe_sync:pending:{run_date}"
    canonical_row = {
        "run_id": canonical_pending_id,
        "run_type": "market_universe_sync",
        "run_date": run_date,
        "status": "blocked",
        "execution_mode": "market_data_ingestion",
        "started_at": t.isoformat(),
        "finished_at": t.isoformat(),
        "source_ref": pending_depth_1["run_id"],
        "payload": {
            "security_master_provider": "unit_fixture",
            "daily_bar_provider": "unit_fixture",
            "trade_date": None,
            "blockers": ["verified_closed_trading_date_unavailable"],
            "supersedes_run_id": pending_depth_1["run_id"],
            "prior_run_id": pending_depth_1["run_id"],
        },
    }
    db.upsert_automation_run_sync(canonical_row)

    # validate_run_predecessor_ancestry MUST reject canonical_row because its ancestor at depth 2 has conflicting providers
    is_valid, _ = validate_run_predecessor_ancestry(
        canonical_row,
        current_run_id=canonical_pending_id,
        db=db,
        pending_run_date=run_date,
        master_provider_name="unit_fixture",
        daily_provider_name="unit_fixture",
    )
    assert is_valid is False

    # Calling run_due targets canonical_pending_id, detects invalid ancestry, refuses to reuse it,
    # collides on insert, refuses to adopt it as predecessor, and allocates a clean deterministic scoped ID!
    result = service.run_due(now=t)
    assert result["status"] == "blocked"
    assert result["run_id"] != canonical_pending_id
    assert result["run_id"] != pending_depth_1["run_id"]
    p_res = json.loads(result["payload_json"])
    assert p_res.get("supersedes_run_id") != canonical_pending_id
    assert p_res.get("supersedes_run_id") != pending_depth_1["run_id"]

    # Verify original rows in DB remain completely untouched
    orig_c = db.get_automation_run_sync(canonical_pending_id)
    assert orig_c is not None
    assert orig_c["source_ref"] == pending_depth_1["run_id"]
    orig_1 = db.get_automation_run_sync(pending_depth_1["run_id"])
    assert orig_1 is not None
    assert orig_1["source_ref"] == conflicting_depth_2["run_id"]
    orig_2 = db.get_automation_run_sync(conflicting_depth_2["run_id"])
    assert orig_2 is not None


def test_pending_blocked_run_predicate_strictly_validates_task_key_identity():
    """Pending blocked run predicate strictly accepts keyless or scope-bound pending keys, rejecting arbitrary, malformed, or dated keys."""
    from server.services.market.market_universe_runs import (
        is_matching_pending_blocked_run,
    )

    base_row = {
        "run_type": "market_universe_sync",
        "run_date": "2026-08-23",
        "status": "blocked",
        "payload": {
            "security_master_provider": "fixture_master",
            "daily_bar_provider": "fixture_daily",
            "trade_date": None,
            "blockers": ["verified_closed_trading_date_unavailable"],
        },
    }

    # 1. Keyless pending record passes
    assert (
        is_matching_pending_blocked_run(
            base_row,
            run_date="2026-08-23",
            master_provider_name="fixture_master",
            daily_provider_name="fixture_daily",
        )
        is True
    )

    # 2. Scope-bound pending keys pass
    for valid_key in (
        "market_universe_sync:fixture_master:fixture_daily",
        "market_universe_sync:fixture_master:fixture_daily:pending",
    ):
        row = {
            **base_row,
            "payload": {**base_row["payload"], "task_key": valid_key},
        }
        assert (
            is_matching_pending_blocked_run(
                row,
                run_date="2026-08-23",
                master_provider_name="fixture_master",
                daily_provider_name="fixture_daily",
            )
            is True
        )

    # 3. Arbitrary, incomplete, foreign, or dated task keys are rejected
    for bad_key in (
        "unknown_task",
        "market_universe_sync",
        "other_task:fixture_master:fixture_daily:2025-01-01",
        "market_universe_sync:fixture_master:fixture_daily:2026-08-21",
        "market_universe_sync:foreign:foreign",
        "",
        123,
    ):
        row = {
            **base_row,
            "payload": {**base_row["payload"], "task_key": bad_key},
        }
        assert (
            is_matching_pending_blocked_run(
                row,
                run_date="2026-08-23",
                master_provider_name="fixture_master",
                daily_provider_name="fixture_daily",
            )
            is False
        )


def test_ancestor_scope_validation_rejects_explicit_conflicts_and_foreign_run_types(
    tmp_path,
):
    """validate_run_predecessor_ancestry rejects explicit date/provider conflicts and foreign run types."""
    from server.services.market.market_universe_runs import (
        find_prior_market_universe_run,
        validate_run_predecessor_ancestry,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"
    trade_date = "2026-08-21"
    master_provider = "unit_fixture"
    daily_provider = "unit_fixture"

    # Seed ancestor with matching task key but conflicting trade_date (Aug 20 vs Aug 21)
    db.upsert_automation_run_sync(
        {
            "run_id": "anc_conflict_date",
            "run_type": "market_universe_sync",
            "run_date": "2026-08-20",
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-20T10:00:00+08:00",
            "payload": {
                "task_key": task_key,
                "trade_date": "2026-08-20",  # Explicit conflict with 2026-08-21!
                "security_master_provider": master_provider,
                "daily_bar_provider": daily_provider,
            },
        }
    )
    child_bad_date = {
        "run_id": "child_conflict_date",
        "payload": {
            "task_key": task_key,
            "supersedes_run_id": "anc_conflict_date",
            "prior_run_id": "anc_conflict_date",
        },
    }
    is_valid, _ = validate_run_predecessor_ancestry(
        child_bad_date,
        db=db,
        task_key=task_key,
        trade_date=trade_date,
        master_provider_name=master_provider,
        daily_provider_name=daily_provider,
    )
    assert not is_valid

    # Seed foreign run type at legacy ID
    legacy_v7_id = (
        f"market_universe_sync:v7:{master_provider}:{daily_provider}:{trade_date}"
    )
    db.upsert_automation_run_sync(
        {
            "run_id": legacy_v7_id,
            "run_type": "forward_seed_preparation",  # Foreign run type!
            "run_date": "2026-08-21",
            "status": "completed",
            "execution_mode": "market_data_ingestion",
            "started_at": "2026-08-21T10:00:00+08:00",
            "payload": {
                "trade_date": trade_date,
                "security_master_provider": master_provider,
                "daily_bar_provider": daily_provider,
            },
        }
    )
    # find_prior_market_universe_run must reject the foreign run type
    assert (
        find_prior_market_universe_run(
            db,
            task_key=task_key,
            trade_date=trade_date,
            master_provider_name=master_provider,
            daily_provider_name=daily_provider,
        )
        is None
    )


def test_prior_discovery_ancestry_traversal_is_linear_and_scope_filtered(tmp_path):
    """find_prior_market_universe_run filters candidates by scope and caches ancestor validity to avoid quadratic lookups."""
    from server.services.market.market_universe_runs import (
        find_prior_market_universe_run,
    )

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    task_key = "market_universe_sync:unit_fixture:unit_fixture:2026-08-21"
    trade_date = "2026-08-21"

    # Seed 50 descendants of a missing root (chain: 49 -> 48 -> ... -> 0 -> missing_root)
    pred = "missing_root_id"
    for i in range(50):
        run_id = f"descendant_run_{i:03d}"
        db.upsert_automation_run_sync(
            {
                "run_id": run_id,
                "run_type": "market_universe_sync",
                "run_date": "2026-08-21",
                "status": "failed",
                "execution_mode": "market_data_ingestion",
                "started_at": f"2026-08-21T10:{i // 60:02d}:{i % 60:02d}+08:00",
                "payload": {
                    "task_key": task_key,
                    "trade_date": trade_date,
                    "security_master_provider": "unit_fixture",
                    "daily_bar_provider": "unit_fixture",
                    "supersedes_run_id": pred,
                    "prior_run_id": pred,
                },
            }
        )
        pred = run_id

    getter_call_count = 0
    orig_getter = db.get_automation_run_sync

    def counted_getter(run_id):
        nonlocal getter_call_count
        getter_call_count += 1
        return orig_getter(run_id)

    db.get_automation_run_sync = counted_getter

    prior = find_prior_market_universe_run(
        db,
        task_key=task_key,
        trade_date=trade_date,
        master_provider_name="unit_fixture",
        daily_provider_name="unit_fixture",
    )
    assert prior is None
    # With ancestry caching, each ancestor is fetched at most once, strictly O(N) (< 60 calls)
    assert getter_call_count <= 60


def test_empty_status_roster_triggers_refetch_and_subsequent_reuse(
    tmp_path, monkeypatch
):
    from data.store import DataStore
    from server.db import AppDatabase
    from server.services.market.market_universe_truth import normalize_a_share_members
    from tests.data.providers.test_official_stock_master import DAYS, _capture
    from tests.server.test_deployment_scope_datasets import _composed

    p = tmp_path.resolve()
    objects, _ = _composed(p)
    store = DataStore(p)
    app_db = AppDatabase(p / "app.db")
    app_db.init_sync()
    trade_date = DAYS[-1].isoformat()

    # Capture initial snapshot with status_rows=[] (empty status roster)
    rows, refs, started, completed = _capture(objects, status_rows=[])
    snap = store.save_market_universe_snapshot(
        trade_date=trade_date,
        provider_name="akshare",
        members=normalize_a_share_members([r["symbol"] for r in rows]),
        capture_started_at=started,
        capture_completed_at=completed,
        source_metadata=rows,
        source_capture_ids=refs,
    )
    assert snap is not None

    fetch_count = 0

    class CaptureSource:
        def capture_symbol_metadata(self, obj_store, *, trade_date):
            nonlocal fetch_count
            fetch_count += 1
            import tests.data.providers.test_official_stock_master as test_master

            monkeypatch.setattr(
                test_master, "NOW", test_master.NOW + timedelta(minutes=10)
            )
            v_rows, v_refs, v_started, v_completed = _capture(
                obj_store, status_rows=[["sh.600000", "1", "普通股票"]]
            )
            return v_rows, v_refs, v_started, v_completed

    from server.services.market.market_universe_truth import MarketUniversePolicy

    svc = MarketUniverseAutomationService(
        db=app_db,
        data_store=store,
        config=SimpleNamespace(data_source="akshare"),
        source=CaptureSource(),
        policy=MarketUniversePolicy(minimum_master_member_count=5),
    )

    # First call: detects empty status roster in existing snapshot, re-fetches
    res_snap, contacted, _, _, _ = svc._ensure_market_universe_snapshot(
        trade_date=trade_date,
        master_provider_name="akshare",
    )
    assert contacted is True
    assert fetch_count == 1
    assert res_snap is not None

    # Second call: valid status now present, reuses without contacting provider
    res_snap2, contacted2, _, _, _ = svc._ensure_market_universe_snapshot(
        trade_date=trade_date,
        master_provider_name="akshare",
    )
    assert contacted2 is False
    assert fetch_count == 1


def test_pending_halts_refresh_without_fetching_exchange_lists(tmp_path, monkeypatch):
    from data.market.capture import read_provider_capture
    from data.providers import eastmoney
    from data.providers.akshare import AKShareSource
    from data.store import (
        require_stock_master_capture_evidence,
        stock_master_nontrading_instruments,
    )
    from tests.data.providers import test_official_stock_master as master
    from tests.server.test_deployment_scope_datasets import _composed

    objects, _ = _composed(tmp_path)
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    store = DataStore(tmp_path)
    day = master.DAYS[-1].isoformat()
    rows, refs, started, completed = master._capture(objects, status_rows=[])
    original = store.save_market_universe_snapshot(
        trade_date=day,
        provider_name="akshare",
        members=normalize_a_share_members([row["symbol"] for row in rows]),
        capture_started_at=started,
        capture_completed_at=completed,
        source_metadata=rows,
        source_capture_ids=refs,
    )
    source = AKShareSource()
    service = MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(data_source="akshare"),
        data_store=store,
        source=source,
    )
    monkeypatch.setattr(
        source,
        "capture_symbol_metadata",
        lambda *_args, **_kwargs: pytest.fail("exchange lists are already verified"),
    )
    # Collect a later response without changing the original capture timestamps.
    monkeypatch.setattr(master, "NOW", completed + timedelta(minutes=20))
    _, later, _, available = master._capture(objects)

    def status_ref(ids):
        return next(
            cid
            for cid in ids
            if read_provider_capture(objects, objects.resolve_ref(cid)).provider
            == "baostock"
        )

    pending, ready = status_ref(refs), status_ref(later)
    responses = iter([pending, ready])

    def retry(store, *, trade_date):
        assert trade_date == day
        return next(responses)

    monkeypatch.setattr(eastmoney, "capture_baostock_stock_status", retry)

    def ensure():
        from server.services.market.stock_session_status import refresh_session_status

        roster, fetched, metadata, names, writes = (
            service._ensure_market_universe_snapshot(
                trade_date=day, master_provider_name="akshare"
            )
        )
        snapshot, contacted = refresh_session_status(
            db=db,
            store=store,
            source=source,
            daily_provider="akshare",
            snapshot=roster,
            now=master.NOW,
            details={},
        )
        return snapshot, fetched or contacted, metadata, names, writes

    assert ensure() == (original, True, False, 0, 0)
    refreshed, contacted, fetched, names, writes = ensure()
    assert (contacted, fetched, names, writes) == (True, False, 0, 0)
    assert refreshed["source_capture_ids"] == sorted((set(refs) - {pending}) | {ready})
    assert refreshed["members"] == original["members"]
    assert refreshed["capture_started_at"] == original["capture_started_at"]
    assert (
        store.get_market_universe_snapshot(
            trade_date=day, as_of=available - timedelta(seconds=1)
        )
        == original
    )
    assert (
        store.get_market_universe_snapshot(trade_date=day, as_of=available) == refreshed
    )
    require_stock_master_capture_evidence(objects, refreshed)
    assert [
        key.symbol
        for key in stock_master_nontrading_instruments(refreshed, session_date=day)
    ] == ["000001"]
    assert ensure() == (refreshed, False, False, 0, 0)


def test_partial_receipt_with_verified_halts_skips_provider_and_has_no_blockers(
    tmp_path,
):
    from data.store import DataStore
    from server.db import AppDatabase
    from server.services.market.market_universe_truth import normalize_a_share_members
    from tests.data.providers.test_official_stock_master import DAYS, _capture
    from tests.server.test_deployment_scope_datasets import _composed

    p = tmp_path.resolve()
    objects, _ = _composed(p)
    app_db = AppDatabase(p / "app.db")
    app_db.init_sync()
    store = DataStore(p)
    trade_date = DAYS[-1].isoformat()

    rows, refs, started, completed = _capture(
        objects,
        status_rows=[["sh.600000", "0", "停牌股票"], ["sz.000001", "1", "普通银行"]],
    )
    members_list = normalize_a_share_members([r["symbol"] for r in rows])
    snap = store.save_market_universe_snapshot(
        trade_date=trade_date,
        provider_name="akshare",
        members=members_list,
        capture_started_at=started,
        capture_completed_at=completed,
        source_metadata=rows,
        source_capture_ids=refs,
    )
    all_syms = [m["symbol"] for m in members_list]
    active_syms = [s for s in all_syms if s != "600000"]

    bars = pd.DataFrame(
        {
            "symbol": active_syms,
            "timestamp": [pd.Timestamp(trade_date)] * len(active_syms),
            "open": [10.0] * len(active_syms),
            "high": [10.1] * len(active_syms),
            "low": [9.9] * len(active_syms),
            "close": [10.0] * len(active_syms),
            "volume": [1000] * len(active_syms),
            "amount": [10000] * len(active_syms),
        }
    )
    store.ingest_market_daily_batch(
        trade_date=trade_date, provider_name="akshare", bars=bars
    )

    class DummySource:
        def fetch_market_daily_bars(self, dt):
            raise RuntimeError("Should not be called")

    svc = MarketUniverseAutomationService(
        db=app_db,
        data_store=store,
        config=SimpleNamespace(data_source="akshare"),
        source=DummySource(),
    )
    updated, failed, attempted, skipped = svc._refresh_daily_bars(
        daily_provider_name="akshare",
        trading_dates=[trade_date],
        members=all_syms,
        snapshot=snap,
    )
    assert skipped == 1
    assert updated == 0
    assert attempted == 0

    cov = svc._history_coverage(
        start_date=DAYS[0],
        trade_date=trade_date,
        daily_provider_name="akshare",
        trading_dates=[trade_date],
        members=all_syms,
        member_metadata=snap.get("member_metadata"),
        snapshot_id=snap.get("snapshot_id"),
    )
    assert "full_market_daily_symbol_coverage_unverified" not in cov["blockers"]
    assert cov["full_market_partial_receipt_dates"] == []
    # A later roster need not repeat old trading status. The frozen session's
    # actual capture must still be available at the evaluation cutoff.
    receipts = store.list_market_daily_ingestion_receipts(
        start_date=trade_date, end_date=trade_date, provider_name="akshare"
    )
    current = [{"symbol": sym} for sym in all_syms]
    args = ([trade_date], receipts, [], all_syms, current)
    assert (
        svc._verified_session_halts(*args, as_of=completed - timedelta(seconds=1)) == {}
    )
    halts = svc._verified_session_halts(*args, as_of=completed)
    assert halts == {
        trade_date: StockSessionStatus(snap["snapshot_id"], frozenset({"600000"}))
    }
    from server.services.market.market_universe_coverage import (
        compute_market_coverage_evidence_fingerprint,
    )

    evidence = dict(
        snapshot_id="new-master",
        trading_dates=[trade_date],
        receipts=receipts,
        members=all_syms,
        member_metadata=current,
    )
    assert compute_market_coverage_evidence_fingerprint(**evidence) is None
    bound = compute_market_coverage_evidence_fingerprint(
        **evidence, verified_halts=halts
    )
    assert bound and bound != compute_market_coverage_evidence_fingerprint(
        **evidence,
        verified_halts={
            trade_date: StockSessionStatus("different-master", frozenset({"600000"}))
        },
    )


def test_partial_receipt_with_unverified_missing_recovers_via_scoped_batch(tmp_path):
    import sqlite3

    from data.store import DataStore
    from server.db import AppDatabase
    from server.services.market.market_universe_truth import normalize_a_share_members
    from tests.data.providers.test_official_stock_master import DAYS, _capture
    from tests.server.test_deployment_scope_datasets import _composed

    p = tmp_path.resolve()
    objects, _ = _composed(p)
    app_db = AppDatabase(p / "app.db")
    app_db.init_sync()
    store = DataStore(p)
    trade_date = DAYS[-1].isoformat()

    rows, refs, started, completed = _capture(
        objects,
        status_rows=[["sh.600000", "0", "停牌股票"], ["sz.000001", "1", "普通银行"]],
    )
    members_list = normalize_a_share_members([r["symbol"] for r in rows])
    snap = store.save_market_universe_snapshot(
        trade_date=trade_date,
        provider_name="akshare",
        members=members_list,
        capture_started_at=started,
        capture_completed_at=completed,
        source_metadata=rows,
        source_capture_ids=refs,
    )
    all_syms = [m["symbol"] for m in members_list]
    initial_syms = [s for s in all_syms if s not in {"600000", "000001"}]

    bars = pd.DataFrame(
        {
            "symbol": initial_syms,
            "timestamp": [pd.Timestamp(trade_date)] * len(initial_syms),
            "open": [10.0] * len(initial_syms),
            "high": [10.1] * len(initial_syms),
            "low": [9.9] * len(initial_syms),
            "close": [10.0] * len(initial_syms),
            "volume": [1000] * len(initial_syms),
            "amount": [10000] * len(initial_syms),
        }
    )
    store.ingest_market_daily_batch(
        trade_date=trade_date, provider_name="akshare", bars=bars
    )

    recovered_bars = pd.DataFrame(
        {
            "symbol": ["000001"],
            "timestamp": [pd.Timestamp(trade_date)],
            "open": [12.0],
            "high": [12.5],
            "low": [11.9],
            "close": [12.2],
            "volume": [5000],
            "amount": [60000],
        }
    )

    fetch_calls = []

    class ProviderSource:
        def fetch_market_daily_bars(self, dt):
            fetch_calls.append(dt)
            return recovered_bars

    svc = MarketUniverseAutomationService(
        db=app_db,
        data_store=store,
        config=SimpleNamespace(data_source="akshare"),
        source=ProviderSource(),
    )
    updated, failed, attempted, skipped = svc._refresh_daily_bars(
        daily_provider_name="akshare",
        trading_dates=[trade_date],
        members=all_syms,
        snapshot=snap,
    )
    assert len(fetch_calls) == 1
    assert updated == 1
    assert skipped == 0
    assert failed == 0

    scoped_receipts = store.list_market_daily_scoped_receipts(
        trade_date=trade_date, provider_name="akshare"
    )
    assert len(scoped_receipts) == 1
    assert set(scoped_receipts[0]["symbols"]) == {"000001"}

    cov = svc._history_coverage(
        start_date=DAYS[0],
        trade_date=trade_date,
        daily_provider_name="akshare",
        trading_dates=[trade_date],
        members=all_syms,
        member_metadata=snap.get("member_metadata"),
        snapshot_id=snap.get("snapshot_id"),
    )
    assert "full_market_daily_symbol_coverage_unverified" not in cov["blockers"]
    assert cov["full_market_partial_receipt_dates"] == []
    assert cov["full_market_history_frozen"] is True

    # Second call skips provider!
    updated2, failed2, attempted2, skipped2 = svc._refresh_daily_bars(
        daily_provider_name="akshare",
        trading_dates=[trade_date],
        members=all_syms,
        snapshot=snap,
    )
    assert len(fetch_calls) == 1
    assert skipped2 == 1
    assert updated2 == 0

    # Corrupted scoped receipt fingerprint triggers receipt drift blocker and fails closed!
    with sqlite3.connect(store._meta_path) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute(
            "SELECT receipt_json FROM market_daily_scoped_receipts"
        ).fetchone()
        assert row is not None
        corrupted_payload = json.loads(str(row["receipt_json"]))
        corrupted_payload["receipt_fingerprint"] = (
            "sha256:0000000000000000000000000000000000000000000000000000000000000000"
        )
        conn.execute(
            "UPDATE market_daily_scoped_receipts SET receipt_json = ?",
            (json.dumps(corrupted_payload),),
        )

    cov_corrupt = svc._history_coverage(
        start_date=DAYS[0],
        trade_date=trade_date,
        daily_provider_name="akshare",
        trading_dates=[trade_date],
        members=all_syms,
        member_metadata=snap.get("member_metadata"),
        snapshot_id=snap.get("snapshot_id"),
    )
    assert "market_daily_ingestion_receipt_drift" in cov_corrupt["blockers"]
    assert cov_corrupt["full_market_history_frozen"] is False
    assert cov_corrupt["coverage_evidence_fingerprint"] is None
    assert trade_date in cov_corrupt["full_market_partial_receipt_dates"]
    assert cov_corrupt["full_market_uncovered_symbol_session_count"] > 0


def test_partial_receipt_unresolved_missing_blocks(tmp_path):
    from data.store import DataStore
    from server.db import AppDatabase
    from server.services.market.market_universe_truth import normalize_a_share_members
    from tests.data.providers.test_official_stock_master import DAYS, _capture
    from tests.server.test_deployment_scope_datasets import _composed

    p = tmp_path.resolve()
    objects, _ = _composed(p)
    app_db = AppDatabase(p / "app.db")
    app_db.init_sync()
    store = DataStore(p)
    trade_date = DAYS[-1].isoformat()

    rows, refs, started, completed = _capture(
        objects,
        status_rows=[["sh.600000", "0", "停牌股票"], ["sz.000001", "1", "普通银行"]],
    )
    members_list = normalize_a_share_members([r["symbol"] for r in rows])
    snap = store.save_market_universe_snapshot(
        trade_date=trade_date,
        provider_name="akshare",
        members=members_list,
        capture_started_at=started,
        capture_completed_at=completed,
        source_metadata=rows,
        source_capture_ids=refs,
    )
    all_syms = [m["symbol"] for m in members_list]
    initial_syms = [s for s in all_syms if s not in {"600000", "000001"}]

    bars = pd.DataFrame(
        {
            "symbol": initial_syms,
            "timestamp": [pd.Timestamp(trade_date)] * len(initial_syms),
            "open": [10.0] * len(initial_syms),
            "high": [10.1] * len(initial_syms),
            "low": [9.9] * len(initial_syms),
            "close": [10.0] * len(initial_syms),
            "volume": [1000] * len(initial_syms),
            "amount": [10000] * len(initial_syms),
        }
    )
    store.ingest_market_daily_batch(
        trade_date=trade_date, provider_name="akshare", bars=bars
    )

    class ProviderSource:
        def fetch_market_daily_bars(self, dt):
            # Still returns bars without 000001
            return bars

    svc = MarketUniverseAutomationService(
        db=app_db,
        data_store=store,
        config=SimpleNamespace(data_source="akshare"),
        source=ProviderSource(),
    )
    svc._refresh_daily_bars(
        daily_provider_name="akshare",
        trading_dates=[trade_date],
        members=all_syms,
        snapshot=snap,
    )

    cov = svc._history_coverage(
        start_date=DAYS[0],
        trade_date=trade_date,
        daily_provider_name="akshare",
        trading_dates=[trade_date],
        members=all_syms,
        member_metadata=snap.get("member_metadata"),
        snapshot_id=snap.get("snapshot_id"),
    )
    assert "full_market_daily_symbol_coverage_unverified" in cov["blockers"]
    assert trade_date in cov["full_market_partial_receipt_dates"]


def test_tdx_provider_configured_truthfulness(monkeypatch):
    from server.routes.settings import _provider_configured
    from server.services.market_views.health_inputs import provider_configured

    fake_state = SimpleNamespace(config=SimpleNamespace(data_source="akshare"))

    monkeypatch.delenv("KARKINOS_TDX_DATA_SERVICE_KEY", raising=False)
    assert provider_configured(fake_state, "tdx") is False
    assert _provider_configured(fake_state.config, "tdx") is False

    monkeypatch.setenv("KARKINOS_TDX_DATA_SERVICE_KEY", "test_key_12345")
    assert provider_configured(fake_state, "tdx") is True
    assert _provider_configured(fake_state.config, "tdx") is True


def test_is_qualified_market_universe_coverage_run_bounds_and_master_validation():
    from server.ai_runtime.contracts import content_fingerprint
    from server.services.market.market_universe_coverage import (
        MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        is_qualified_market_universe_coverage_run,
    )

    policy_dict = {
        "panel_size": 2,
        "minimum_history_rows": 1,
        "minimum_master_member_count": 100,
    }
    pfp = content_fingerprint(policy_dict)

    base_payload = {
        "validation_policy_id": MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        "policy": policy_dict,
        "policy_fingerprint": pfp,
        "evidence_fingerprint": "efp_123",
        "market_universe_snapshot_id": "snap_123",
        "task_key": "market_universe_sync:akshare:akshare:2026-08-24",
        "full_market_daily_receipt_count": 1,
        "full_market_missing_receipt_date_count": 0,
        "full_market_partial_receipt_date_count": 0,
        "full_market_uncovered_symbol_session_count": 0,
        "full_market_missing_receipt_dates": [],
        "full_market_partial_receipt_dates": [],
        "market_universe_member_count": 5581,
        "persisted_bar_ready_count": 5000,
        "persisted_bar_excluded_count": 581,
        "minimum_persisted_bar_ready_count": 4464,  # 5581 * 8 // 10
        "latest_cross_section_row_count": 5500,
        "minimum_latest_cross_section_row_count": 5022,  # 5581 * 9 // 10
        "full_market_history_frozen": True,
        "blockers": [],
    }

    def _row(payload: dict) -> dict:
        return {
            "run_id": "test_run_123",
            "run_type": "market_universe_sync",
            "status": "completed",
            "payload_json": json.dumps(payload),
        }

    # 1. Base run is fully qualified
    assert (
        is_qualified_market_universe_coverage_run(
            _row(base_payload),
            expected_snapshot_id="snap_123",
            expected_fingerprint="efp_123",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=pfp,
            expected_panel_size=2,
        )
        is True
    )

    # 2. Impossible ready count (> member_count) MUST be disqualified
    impossible_ready = {
        **base_payload,
        "persisted_bar_ready_count": 5681,  # 100 more than 5581 members
        "persisted_bar_excluded_count": 0,
    }
    assert (
        is_qualified_market_universe_coverage_run(
            _row(impossible_ready),
            expected_snapshot_id="snap_123",
            expected_fingerprint="efp_123",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=pfp,
            expected_panel_size=2,
        )
        is False
    )

    # 3. Impossible cross section count (> member_count) MUST be disqualified
    impossible_cross = {
        **base_payload,
        "latest_cross_section_row_count": 5681,  # 100 more than 5581 members
    }
    assert (
        is_qualified_market_universe_coverage_run(
            _row(impossible_cross),
            expected_snapshot_id="snap_123",
            expected_fingerprint="efp_123",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=pfp,
            expected_panel_size=2,
        )
        is False
    )

    # 4. Inconsistent excluded count (ready + excluded != member_count) MUST be disqualified
    inconsistent_excluded = {
        **base_payload,
        "persisted_bar_excluded_count": 100,  # 5000 + 100 = 5100 != 5581
    }
    assert (
        is_qualified_market_universe_coverage_run(
            _row(inconsistent_excluded),
            expected_snapshot_id="snap_123",
            expected_fingerprint="efp_123",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=pfp,
            expected_panel_size=2,
        )
        is False
    )

    # 5. Master count below policy minimum MUST be disqualified
    below_min_policy = {
        **policy_dict,
        "minimum_master_member_count": 6000,
    }
    below_min_master = {
        **base_payload,
        "policy": below_min_policy,
        "policy_fingerprint": content_fingerprint(below_min_policy),
    }
    assert (
        is_qualified_market_universe_coverage_run(
            _row(below_min_master),
            expected_snapshot_id="snap_123",
            expected_fingerprint="efp_123",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=content_fingerprint(below_min_policy),
            expected_panel_size=2,
        )
        is False
    )

    # 6. Default policy with min_master=1000 and small panel member_count=40 MUST be disqualified
    # without exempting member_count <= expected_panel_size
    small_panel_under_min_master = {
        **base_payload,
        "market_universe_member_count": 40,
        "persisted_bar_ready_count": 40,
        "minimum_persisted_bar_ready_count": 40,
        "latest_cross_section_row_count": 40,
        "minimum_latest_cross_section_row_count": 40,
        "persisted_bar_excluded_count": 0,
    }
    small_panel_policy = {
        **policy_dict,
        "panel_size": 40,
        "minimum_master_member_count": 1000,
    }
    small_panel_under_min_master["policy"] = small_panel_policy
    small_panel_under_min_master["policy_fingerprint"] = content_fingerprint(
        small_panel_policy
    )
    assert (
        is_qualified_market_universe_coverage_run(
            _row(small_panel_under_min_master),
            expected_snapshot_id="snap_123",
            expected_fingerprint="efp_123",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=content_fingerprint(small_panel_policy),
            expected_panel_size=40,
            expected_member_count=40,
        )
        is False
    )

    # But with an explicit valid small policy (min_master=40), it qualifies:
    small_panel_valid_policy = {
        **policy_dict,
        "panel_size": 40,
        "minimum_master_member_count": 40,
    }
    small_panel_valid = {
        **small_panel_under_min_master,
        "policy": small_panel_valid_policy,
        "policy_fingerprint": content_fingerprint(small_panel_valid_policy),
    }
    assert (
        is_qualified_market_universe_coverage_run(
            _row(small_panel_valid),
            expected_snapshot_id="snap_123",
            expected_fingerprint="efp_123",
            expected_policy_id=MARKET_UNIVERSE_COVERAGE_POLICY_ID,
            expected_policy_fingerprint=content_fingerprint(small_panel_valid_policy),
            expected_panel_size=40,
            expected_member_count=40,
        )
        is True
    )


def test_scoped_batch_recovery_full_run_due_and_subsequent_reuse(tmp_path):
    from data.store import DataStore
    from server.db import AppDatabase
    from server.services.market.market_universe_truth import MarketUniversePolicy

    p = tmp_path.resolve()
    db = AppDatabase(p / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(p / "market")
    trade_date = "2026-08-21"

    all_20 = [f"{600000 + i:06d}" for i in range(20)]
    partial_19 = all_20[:-1]

    class _ScopedRecoverySource:
        def __init__(self):
            self.fetch_calls = []

        def list_symbols(self):
            return all_20

        def list_symbol_metadata(self):
            return [
                {
                    "symbol": s,
                    "display_name": s,
                    "provider_symbol": f"{s}.SH",
                    "provider_name": "unit_fixture",
                    "source": "stock_master",
                    "list_date": "2026-01-01",
                }
                for s in all_20
            ]

        def fetch_market_daily_bars(self, dt: str) -> pd.DataFrame:
            self.fetch_calls.append(dt)
            return pd.DataFrame(
                {
                    "symbol": ["600019"],
                    "timestamp": [pd.Timestamp(dt)],
                    "open": [10.0],
                    "high": [10.1],
                    "low": [9.9],
                    "close": [10.0],
                    "volume": [1_000_000],
                    "amount": [10_000_000],
                }
            )

    # Ingest full batch for 2026-08-20
    day_0_bars = pd.DataFrame(
        {
            "symbol": all_20,
            "timestamp": [pd.Timestamp("2026-08-20")] * len(all_20),
            "open": [10.0] * len(all_20),
            "high": [10.1] * len(all_20),
            "low": [9.9] * len(all_20),
            "close": [10.0] * len(all_20),
            "volume": [1000] * len(all_20),
            "amount": [10000] * len(all_20),
        }
    )
    store.ingest_market_daily_batch(
        trade_date="2026-08-20",
        provider_name="unit_fixture",
        bars=day_0_bars,
    )

    # Ingest partial batch containing ONLY the first 19 symbols for 2026-08-21
    partial_bars = pd.DataFrame(
        {
            "symbol": partial_19,
            "timestamp": [pd.Timestamp(trade_date)] * len(partial_19),
            "open": [10.0] * len(partial_19),
            "high": [10.1] * len(partial_19),
            "low": [9.9] * len(partial_19),
            "close": [10.0] * len(partial_19),
            "volume": [1000] * len(partial_19),
            "amount": [10000] * len(partial_19),
        }
    )
    store.ingest_market_daily_batch(
        trade_date=trade_date,
        provider_name="unit_fixture",
        bars=partial_bars,
    )

    src = _ScopedRecoverySource()
    policy_20 = MarketUniversePolicy(
        minimum_master_member_count=20,
        panel_size=20,
        minimum_history_rows=2,
    )
    svc = MarketUniverseAutomationService(
        db=db,
        data_store=store,
        config=SimpleNamespace(
            data_source="unit_fixture", tushare_token="", start_date="2026-08-20"
        ),
        source=src,
        policy=policy_20,
    )

    t = datetime(2026, 8, 21, 16, 0, tzinfo=ZoneInfo("Asia/Shanghai"))

    # First run_due: executes recovery, succeeds with valid evidence fingerprint
    run_1 = svc.run_due(now=t)
    assert run_1["status"] == "completed"
    assert len(src.fetch_calls) == 1
    p1 = json.loads(run_1["payload_json"])
    assert p1["evidence_fingerprint"] is not None
    assert len(p1["evidence_fingerprint"]) == 64
    assert p1["full_market_history_frozen"] is True
    assert p1["blockers"] == []

    # Second run_due: reuses completed run without contacting provider!
    run_2 = svc.run_due(now=t + timedelta(minutes=5))
    assert run_2["status"] == "completed"
    assert run_2["run_id"] == run_1["run_id"]
    assert len(src.fetch_calls) == 1  # No additional provider call!


def test_source_volume_receipt_does_not_certify_unreplayable_scope(tmp_path):
    from datetime import date

    from data.research_market_data import resolve_daily_bar_receipts
    from data.store import DataStore
    from server.services.market.market_universe_truth import MarketUniversePolicy

    root = tmp_path.resolve()
    db = AppDatabase(root / "app.db")
    db.init_sync()
    _verified_calendar(db)
    store = DataStore(root / "market")
    day, previous = "2026-08-21", "2026-08-20"
    symbols = [str(600001 + i) for i in range(20)]

    def bars(names, session):
        return pd.DataFrame(
            {
                "symbol": names,
                "timestamp": [pd.Timestamp(session)] * len(names),
                "open": 10.0,
                "high": 10.1,
                "low": 9.9,
                "close": 10.0,
                "volume": 1000.0,
                "amount": 10000.0,
            }
        )

    store.ingest_scoped_market_daily_batch(
        trade_date=day, provider_name="akshare", bars=bars(symbols[:1], day)
    )
    partial = bars(symbols[:-1], day)
    partial.loc[0, "volume"] = 1009.0
    full = store.ingest_market_daily_batch(
        trade_date=day, provider_name="tushare", bars=partial
    )
    assert "source_volumes" in full
    store.ingest_market_daily_batch(
        trade_date=previous, provider_name="tushare", bars=bars(symbols, previous)
    )
    store.ingest_scoped_market_daily_batch(
        trade_date=day, provider_name="tushare", bars=bars(symbols[-1:], day)
    )

    class Source:
        def list_symbols(self):
            return symbols

        def fetch_market_daily_bars(self, session):
            pytest.fail("Unsupported supplemental authority must not be fetched again")

    svc = MarketUniverseAutomationService(
        db=db,
        data_store=store,
        config=SimpleNamespace(data_source="tushare", start_date=previous),
        source=Source(),
        policy=MarketUniversePolicy(
            minimum_master_member_count=20, panel_size=4, minimum_history_rows=2
        ),
    )
    coverage = svc._history_coverage(
        start_date=date.fromisoformat(previous),
        trade_date=day,
        daily_provider_name="tushare",
        trading_dates=[previous, day],
        members=symbols,
        snapshot_id="test-snapshot",
    )
    assert coverage["full_market_history_frozen"] is False
    assert coverage["full_market_uncovered_symbol_session_count"] == 1
    assert coverage["coverage_evidence_fingerprint"] is None
    assert "full_market_daily_symbol_coverage_unverified" in coverage["blockers"]
    receipts = resolve_daily_bar_receipts(
        data_store=store,
        start_date=previous,
        end_date=day,
        preferred_provider="tushare",
    )
    frames = store.load_market_bar_windows(
        symbols=symbols, start_date=previous, end_date=day, receipts=receipts
    )
    assert frames[symbols[0]]["volume"].iloc[-1] == 1009.0
    assert frames[symbols[-1]]["timestamp"].iloc[-1].date().isoformat() == previous
    assert svc._refresh_daily_bars(
        daily_provider_name="tushare",
        trading_dates=[previous, day],
        members=symbols,
        trade_date=day,
    ) == (0, 0, 0, 2)


def test_hourly_market_universe_check_cannot_skip_the_post_close_preparation():
    from server.services.market.market_universe_automation import (
        _next_universe_check_delay,
    )

    # A worker that starts at 15:55 must collect the new universe before the
    # 16:30 rehearsal, even when a long pre-close check crosses the cutoff.
    start = datetime.fromisoformat("2026-12-15T07:55:00+00:00")
    assert _next_universe_check_delay(start, start, 3600) == 600
    assert _next_universe_check_delay(start, start, 30) == 30
    assert _next_universe_check_delay(start, start + timedelta(minutes=8), 3600) == 120
    assert _next_universe_check_delay(start, start + timedelta(minutes=12), 3600) == 0
    after = start + timedelta(minutes=5)
    assert _next_universe_check_delay(after, after, 3600) == 3600


def test_history_prioritizes_largest_gaps_after_listing_and_halt_exclusions(
    tmp_path,
):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    store = DataStore(tmp_path / "history")
    source = _Source()
    source.list_symbols = lambda: ["600000", "600001", "600002"]
    dates = ["2026-08-17", "2026-08-18", "2026-08-19", "2026-08-20", "2026-08-21"]
    full = []
    for day in dates:
        frame = source.fetch_market_daily_bars(day)
        full.append(
            store.ingest_market_daily_batch(
                trade_date=day, provider_name="unit_fixture", bars=frame.iloc[:1].copy()
            )
        )
    source.daily_calls.clear()
    now = datetime(2026, 8, 21, 20, tzinfo=ZoneInfo("Asia/Shanghai"))

    def recover(at):
        service = MarketUniverseAutomationService(
            db=db,
            config=SimpleNamespace(),
            data_store=store,
            source=source,
            throttle_seconds=0,
        )
        return service._recover_history(
            current=at,
            trade_date=dates[-1],
            provider="unit_fixture",
            members=source.list_symbols(),
            metadata=[{"symbol": "600002", "list_date": dates[1]}],
            receipts=full,
            scoped=store.list_market_daily_scoped_receipts(
                provider_name="unit_fixture"
            ),
            halts={dates[1]: StockSessionStatus("master", frozenset(["600001"]))},
            sessions=dates,
        )

    first = recover(now)
    assert first["recovered_rows"] == 5 and first["attempted"] == 3
    assert source.daily_calls == [dates[2], dates[3], dates[0]]
    assert recover(now + timedelta(hours=1))["last_day"] == dates[1]
    assert recover(now + timedelta(hours=2)) == {}
    assert source.daily_calls == [dates[2], dates[3], dates[0], dates[1]]
    assert {
        x["trade_date"]: x["symbols"]
        for x in store.list_market_daily_scoped_receipts(provider_name="unit_fixture")
    } == {
        dates[0]: ["600001"],
        dates[1]: ["600002"],
        dates[2]: ["600001", "600002"],
        dates[3]: ["600001", "600002"],
    }
    assert all(
        store.get_market_daily_ingestion_receipt(
            trade_date=d, provider_name="unit_fixture"
        )
        == r
        for d, r in zip(dates, full, strict=True)
    )


def test_no_progress_history_retry_survives_restart_and_skips_unreplayable_days(
    tmp_path,
):
    source = _Source()
    source.list_symbols = lambda: ["600000"]
    dates = [
        "2026-08-14",
        "2026-08-17",
        "2026-08-18",
        "2026-08-19",
        "2026-08-20",
        "2026-08-21",
    ]
    records = []
    db = SimpleNamespace(
        insert_automation_run_if_absent_sync=lambda: None,
        list_automation_runs_sync=lambda **_: list(reversed(records)),
    )
    now = datetime(2026, 8, 21, 20, tzinfo=ZoneInfo("Asia/Shanghai"))

    def recover(at, *, status=None, more=False):
        svc = MarketUniverseAutomationService(
            db=db,
            config=SimpleNamespace(),
            source=source,
            data_store=DataStore(tmp_path / "history"),
            throttle_seconds=0,
        )
        full = [
            dict(provider_name="unit_fixture", trade_date=day, symbols=["600000"])
            for day in dates
        ]
        full[0]["source_volumes"] = {}
        info = svc._recover_history(
            current=at,
            trade_date=dates[-1],
            provider="unit_fixture",
            members=["600000", "600001"] + (["600002"] if more else []),
            metadata=[],
            receipts=full,
            scoped=[],
            halts=status or {},
            sessions=dates,
        )
        records.append(
            {
                "payload_json": json.dumps(
                    {"daily_bar_provider": "unit_fixture", "history_recovery": info}
                )
            }
        )
        return info

    assert recover(now)["stalls"] == 1
    assert recover(now + timedelta(hours=1))["cooling_down"]
    assert source.daily_calls == dates[1:4]
    assert recover(now + timedelta(hours=2))["stalls"] == 2
    assert source.daily_calls[3:] == [dates[4]]
    waiting = recover(now + timedelta(hours=6))
    assert waiting["attempted"] == 0 and set(waiting["awaiting_status"]) == set(
        dates[1:5]
    )
    assert recover(now + timedelta(days=1))["attempted"] == 0
    assert source.daily_calls == dates[1:5]
    active = StockSessionStatus(active=frozenset({"600001"}))
    assert recover(now + timedelta(days=1), status={dates[2]: active})["attempted"] == 1
    assert source.daily_calls[-1] == dates[2]
    assert recover(now + timedelta(days=2), more=True)["attempted"] == 3
