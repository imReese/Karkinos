from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from core.types import AssetClass, Symbol
from data.research_market_data import resolve_daily_bar_receipts
from data.store import DataStore
from server.db import AppDatabase
from server.services.market.calendar import (
    resolve_latest_verified_closed_trading_date,
)
from server.services.market.post_close import publish_post_close_stock_quotes

_TRADE_DATE = "2026-05-29"
_CAPTURED_AT = datetime(2026, 5, 29, 16, 5, tzinfo=ZoneInfo("Asia/Shanghai"))
_SOURCE_FINGERPRINT = "c" * 64
_OFFICIAL_FINGERPRINT = "d" * 64


def _create_bars(symbols_with_prices: list[tuple[str, float]]) -> pd.DataFrame:
    rows = []
    for sym, px in symbols_with_prices:
        rows.append(
            {
                "symbol": sym,
                "timestamp": f"{_TRADE_DATE}T00:00:00",
                "open": px,
                "high": px * 1.01,
                "low": px * 0.99,
                "close": px,
                "volume": 1000.0,
                "amount": px * 1000.0,
            }
        )
    return pd.DataFrame(rows)


def _setup_calendar_database(db_path: Path) -> AppDatabase:
    database = AppDatabase(db_path)
    database.init_sync()
    current = date(2026, 1, 1)
    end = date(2027, 1, 1)
    days = []
    while current < end:
        days.append(
            {
                "date": current.isoformat(),
                "is_trading_day": current.weekday() < 5,
            }
        )
        current += pd.Timedelta(days=1)
    trading_count = sum(1 for d in days if d["is_trading_day"])
    database.upsert_market_calendar_snapshot_sync(
        {
            "exchange": "SSE",
            "year": 2026,
            "provider": "unit_fixture",
            "status": "available",
            "trading_day_count": trading_count,
            "closed_day_count": len(days) - trading_count,
            "source_fingerprint": _SOURCE_FINGERPRINT,
            "days": days,
            "limitations": [],
        }
    )
    database.update_market_calendar_verification_sync(
        exchange="SSE",
        year=2026,
        source_fingerprint=_SOURCE_FINGERPRINT,
        verification_status="verified",
        official_source_url="https://example.test/sse-calendar",
        official_source_fingerprint=_OFFICIAL_FINGERPRINT,
        verified_by="unit-test",
    )
    return database


def test_scoped_receipt_a_to_ab_extension_keeps_old_receipt_replayable(
    tmp_path: Path,
) -> None:
    store = DataStore(tmp_path / "data")

    # 1. First recover stock A (600001)
    bars_a = _create_bars([("600001", 10.0)])
    receipt_a = store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=bars_a,
    )
    assert receipt_a["scope_type"] == "scoped"
    assert receipt_a["symbols"] == ["600001"]

    # Full market receipts table must NOT have this scoped receipt
    assert (
        store.get_market_daily_ingestion_receipt(
            trade_date=_TRADE_DATE,
            provider_name="source1",
        )
        is None
    )

    # Scoped receipt lookup for [600001] succeeds
    fetched_a = store.get_market_daily_scoped_receipt(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        symbols=["600001"],
    )
    assert fetched_a == receipt_a

    # 2. Scope extended to A + B (600001, 600002)
    bars_ab = _create_bars([("600001", 10.0), ("600002", 20.0)])
    receipt_ab = store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=bars_ab,
    )
    assert receipt_ab["scope_type"] == "scoped"
    assert receipt_ab["symbols"] == ["600001", "600002"]
    assert receipt_ab["scope_fingerprint"] != receipt_a["scope_fingerprint"]

    # 3. Old receipt for A must still exist, be distinct, and be verifiable
    old_a_replay = store.get_market_daily_scoped_receipt(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        scope_fingerprint=str(receipt_a["scope_fingerprint"]),
        verify=True,
    )
    assert old_a_replay == receipt_a

    # Lookup by symbols=['600001', '600002'] returns receipt_ab
    covered = store.get_market_daily_ingestion_receipt(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        symbols=["600001", "600002"],
        verify=True,
    )
    assert covered == receipt_ab

    # Both receipts exist in scoped receipts list
    receipts_list = store.list_market_daily_scoped_receipts(
        trade_date=_TRADE_DATE,
        provider_name="source1",
    )
    assert len(receipts_list) == 2


def test_scoped_receipt_repeated_recovery_is_idempotent(tmp_path: Path) -> None:
    store = DataStore(tmp_path / "data")
    bars_a = _create_bars([("600001", 10.0)])

    first = store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=bars_a,
    )
    second = store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=bars_a,
    )
    assert first == second
    assert (
        len(
            store.list_market_daily_scoped_receipts(
                trade_date=_TRADE_DATE, provider_name="source1"
            )
        )
        == 1
    )


def test_scoped_receipt_coexists_with_full_market_batch(tmp_path: Path) -> None:
    store = DataStore(tmp_path / "data")

    # Scoped recovery first
    bars_scoped = _create_bars([("600001", 10.0)])
    scoped = store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=bars_scoped,
    )

    # Later full-market batch arrives with 600001 (same price) and 600002, 600003
    bars_full = _create_bars([("600001", 10.0), ("600002", 20.0), ("600003", 30.0)])
    full = store.ingest_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=bars_full,
    )
    assert full["schema_version"] == "karkinos.market_daily_ingestion_receipt"

    # Full batch lookup without symbols returns full batch
    assert (
        store.get_market_daily_ingestion_receipt(
            trade_date=_TRADE_DATE,
            provider_name="source1",
        )
        == full
    )

    # Scoped receipt remains accessible and uncorrupted
    assert (
        store.get_market_daily_scoped_receipt(
            trade_date=_TRADE_DATE,
            provider_name="source1",
            symbols=["600001"],
        )
        == scoped
    )


def test_different_provider_data_conflict_on_frozen_bar(tmp_path: Path) -> None:
    store = DataStore(tmp_path / "data")

    # Provider 1 freezes stock 600001 close at 10.0
    store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="provider_alpha",
        bars=_create_bars([("600001", 10.0)]),
    )

    # Provider 2 attempts to ingest stock 600001 with close at 15.0 on the same date
    with pytest.raises(ValueError, match="frozen_market_bar_conflict:600001"):
        store.ingest_scoped_market_daily_batch(
            trade_date=_TRADE_DATE,
            provider_name="provider_beta",
            bars=_create_bars([("600001", 15.0)]),
        )


def test_full_batch_preserves_source_volumes_and_the_existing_scoped_receipt(tmp_path):
    store = DataStore(tmp_path / "data")
    coarse = _create_bars([("600001", 10.0)])
    scoped = store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE, provider_name="akshare", bars=coarse
    )
    fine = _create_bars([("600001", 10.0), ("600002", 20.0)])
    fine.loc[0, "volume"] = 1009.0

    def ingest(frame):
        return store.ingest_market_daily_batch(
            trade_date=_TRADE_DATE, provider_name="tushare", bars=frame
        )

    with pytest.raises(ValueError, match="frozen_market_bar_conflict"):
        ingest(fine.assign(amount=123.0))
    with pytest.raises(ValueError, match="frozen_market_bar_conflict"):
        ingest(fine.assign(volume=1150.0))
    full = ingest(fine)
    assert (
        full["schema_version"]
        == scoped["schema_version"]
        == "karkinos.market_daily_ingestion_receipt"
    )
    assert (
        full["storage_authority"]
        == scoped["storage_authority"]
        == "sqlite_market_bars:stock"
    )
    assert full["source_volumes"] == {"600001": [1000.0, 1009.0]}
    assert full["scoped_receipt_fingerprints"] == [scoped["receipt_fingerprint"]]
    assert ingest(fine) == full
    assert (
        store.get_market_daily_ingestion_receipt(
            trade_date=_TRADE_DATE, provider_name="tushare"
        )
        == full
    )
    assert (
        store.get_market_daily_scoped_receipt(
            trade_date=_TRADE_DATE, provider_name="akshare"
        )
        == scoped
    )

    def volume(row):
        frames = store.load_market_bar_windows(
            symbols=["600001"],
            start_date=_TRADE_DATE,
            end_date=_TRADE_DATE,
            receipts=[row],
        )
        return frames["600001"]["volume"].iloc[0]

    assert volume(scoped) == 1000 and volume(full) == 1009
    with pytest.raises(ValueError, match="ingestion_receipt_drift"):
        volume({**full, "source_volumes": {"600001": [1000.0, 1010.0]}})

    # Actual resolver selects canonical full receipt and does not append redundant scoped receipt,
    # avoiding ValueError: market_daily_receipt_storage_authority_conflict in load_market_bar_windows.
    resolved = resolve_daily_bar_receipts(
        data_store=store, start_date=_TRADE_DATE, end_date=_TRADE_DATE
    )
    assert len(resolved) == 1
    assert resolved[0]["receipt_fingerprint"] == full["receipt_fingerprint"]
    assert "source_volumes" in resolved[0]

    replayed = store.load_market_bar_windows(
        symbols=["600001", "600002"],
        start_date=_TRADE_DATE,
        end_date=_TRADE_DATE,
        receipts=resolved,
    )
    assert replayed["600001"]["volume"].iloc[0] == 1009.0
    assert replayed["600002"]["volume"].iloc[0] == 1000.0


def test_resolve_daily_bar_receipts_supplements_recovered_missing_symbols(tmp_path):
    """resolve_daily_bar_receipts safely supplements non-overlapping recovered scoped symbols without conflict."""
    store = DataStore(tmp_path / "data")
    trade_date = _TRADE_DATE
    partial_bars = _create_bars([("600001", 10.0)])
    full_receipt = store.ingest_market_daily_batch(
        trade_date=trade_date, provider_name="unit_fixture", bars=partial_bars
    )
    scoped_bars = _create_bars([("600002", 20.0)])
    scoped_receipt = store.ingest_scoped_market_daily_batch(
        trade_date=trade_date, provider_name="unit_fixture", bars=scoped_bars
    )

    resolved = resolve_daily_bar_receipts(
        data_store=store, start_date=trade_date, end_date=trade_date
    )
    assert len(resolved) == 2
    fps = {r["receipt_fingerprint"] for r in resolved}
    assert full_receipt["receipt_fingerprint"] in fps
    assert scoped_receipt["receipt_fingerprint"] in fps

    replayed = store.load_market_bar_windows(
        symbols=["600001", "600002"],
        start_date=trade_date,
        end_date=trade_date,
        receipts=resolved,
    )
    assert "600001" in replayed and "600002" in replayed
    assert replayed["600001"]["volume"].iloc[0] == 1000.0
    assert replayed["600002"]["volume"].iloc[0] == 1000.0


def test_retry_reopens_historical_full_and_scoped_receipts_without_resigning(tmp_path):
    store = DataStore(tmp_path)
    frame = _create_bars([("600001", 10.0)])
    kwargs = {"trade_date": _TRADE_DATE, "provider_name": "akshare", "bars": frame}
    scoped = store.ingest_scoped_market_daily_batch(**kwargs)

    def store_historical(table, receipt, identity, authority):
        core = {**receipt, "schema_version": identity, "storage_authority": authority}
        core.pop("receipt_fingerprint")
        encoded = json.dumps(
            core, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        historical = {
            **core,
            "receipt_fingerprint": "sha256:"
            + hashlib.sha256(encoded.encode()).hexdigest(),
        }
        with sqlite3.connect(store._meta_path) as conn:
            conn.execute(
                f"UPDATE {table} SET receipt_json=?", (json.dumps(historical),)
            )
        return historical

    old_scoped = store_historical(
        "market_daily_scoped_receipts",
        scoped,
        "karkinos.market_daily_ingestion_receipt.v3",
        "sqlite_market_bars_v2:stock",
    )
    assert store.ingest_scoped_market_daily_batch(**kwargs) == old_scoped
    fine = {**kwargs, "provider_name": "tushare", "bars": frame.assign(volume=1009.0)}
    full = store.ingest_market_daily_batch(**fine)
    assert full["scoped_receipt_fingerprints"] == [old_scoped["receipt_fingerprint"]]
    old_full = store_historical(
        "market_daily_ingestion_receipts",
        full,
        "karkinos.market_daily_ingestion_receipt.v4",
        "sqlite_market_bars_v2:stock+reported_volume",
    )
    assert store.ingest_market_daily_batch(**fine) == old_full
    with pytest.raises(ValueError, match="ingestion_receipt_conflict"):
        store.ingest_market_daily_batch(**{**fine, "bars": frame.assign(volume=1010.0)})


def test_post_close_stock_quotes_publication_with_scoped_receipt(
    tmp_path: Path,
) -> None:
    db = _setup_calendar_database(tmp_path / "app.db")
    store = DataStore(tmp_path / "data")
    resolved = resolve_latest_verified_closed_trading_date(db, _CAPTURED_AT)
    assert resolved is not None
    refs = resolved.calendar_evidence_refs

    # Watchlist with 600001 and 600002
    watchlist = [
        (Symbol("600001"), AssetClass.STOCK),
        (Symbol("600002"), AssetClass.STOCK),
    ]

    # Ingest scoped batch for only 600001
    store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=_create_bars([("600001", 10.0)]),
    )

    # Publication must fail because 600002 is missing from receipt scope
    result1 = publish_post_close_stock_quotes(
        db,
        store,
        watchlist,
        provider_name="source1",
        trade_date=date.fromisoformat(_TRADE_DATE),
        calendar_evidence_refs=refs,
        captured_at=_CAPTURED_AT,
    )
    assert result1.published is False
    assert result1.error_message == "market_daily_ingestion_receipt_scope_incomplete"
    assert result1.missing_symbols == ("600002",)

    # Scope extended to 600001 and 600002
    store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=_create_bars([("600001", 10.0), ("600002", 20.0)]),
    )

    # Publication now succeeds covering both symbols
    result2 = publish_post_close_stock_quotes(
        db,
        store,
        watchlist,
        provider_name="source1",
        trade_date=date.fromisoformat(_TRADE_DATE),
        calendar_evidence_refs=refs,
        captured_at=_CAPTURED_AT,
    )
    assert result2.published is True
    assert result2.error_message is None
    assert result2.symbols == ("600001", "600002")


def test_legacy_full_market_receipt_for_partial_universe_upgrades_to_scoped_ab(
    tmp_path: Path,
) -> None:
    """Regression: old version wrote partial A to market_daily_ingestion_receipts.

    When new version writes scoped A+B to market_daily_scoped_receipts,
    querying for A+B must skip the incomplete full-batch receipt, select the covering
    scoped receipt, publish successfully, while keeping old receipt A valid and replayable.
    """
    store = DataStore(tmp_path / "data")
    db = _setup_calendar_database(tmp_path / "app.db")
    resolved = resolve_latest_verified_closed_trading_date(db, _CAPTURED_AT)
    assert resolved is not None
    refs = resolved.calendar_evidence_refs

    # 1. Legacy version wrote partial A (600001) into full market table
    store.ingest_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=_create_bars([("600001", 10.0)]),
    )

    # Old full receipt exists and only has 600001
    old_receipt = store.get_market_daily_ingestion_receipt(
        trade_date=_TRADE_DATE,
        provider_name="source1",
    )
    assert old_receipt is not None
    assert old_receipt["symbols"] == ["600001"]

    # 2. Watchlist requires 600001 and 600002
    watchlist = [
        (Symbol("600001"), AssetClass.STOCK),
        (Symbol("600002"), AssetClass.STOCK),
    ]

    # Before A+B is ingested, requesting A+B sees missing 600002
    result_before = publish_post_close_stock_quotes(
        db,
        store,
        watchlist,
        provider_name="source1",
        trade_date=date.fromisoformat(_TRADE_DATE),
        calendar_evidence_refs=refs,
        captured_at=_CAPTURED_AT,
    )
    assert result_before.published is False
    assert (
        result_before.error_message == "market_daily_ingestion_receipt_scope_incomplete"
    )
    assert result_before.missing_symbols == ("600002",)

    # 3. New version writes scoped A+B into scoped table
    store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        bars=_create_bars([("600001", 10.0), ("600002", 20.0)]),
    )

    # 4. Publication for A+B now succeeds!
    result_after = publish_post_close_stock_quotes(
        db,
        store,
        watchlist,
        provider_name="source1",
        trade_date=date.fromisoformat(_TRADE_DATE),
        calendar_evidence_refs=refs,
        captured_at=_CAPTURED_AT,
    )
    assert result_after.published is True
    assert result_after.error_message is None
    assert result_after.symbols == ("600001", "600002")

    # 5. Old receipt A is preserved, not overwritten, and still verifiable
    receipt_a = store.get_market_daily_ingestion_receipt(
        trade_date=_TRADE_DATE,
        provider_name="source1",
        symbols=["600001"],
        verify=True,
    )
    assert receipt_a is not None
    assert receipt_a["symbols"] == ["600001"]
    assert receipt_a.get("scope_type") != "scoped"


def test_review_reuses_only_unchanged_verified_receipts_across_worker_threads(
    tmp_path, monkeypatch
):
    import asyncio

    from data.market_daily_store import daily_receipt_verification_scope

    store = DataStore(tmp_path / "market")
    for ingest, symbol in [
        (store.ingest_market_daily_batch, "600001"),
        (store.ingest_scoped_market_daily_batch, "600002"),
    ]:
        ingest(
            trade_date=_TRADE_DATE,
            provider_name="unit_fixture",
            bars=_create_bars([(symbol, 10.0)]),
        )
    checks = []
    check = store._verify_market_daily_receipt

    def verify(conn, receipt):
        checks.append(receipt["receipt_fingerprint"])
        return check(conn, receipt)

    monkeypatch.setattr(store, "_verify_market_daily_receipt", verify)

    def read():
        return resolve_daily_bar_receipts(
            data_store=store, start_date=_TRADE_DATE, end_date=_TRADE_DATE
        )

    async def review():
        with daily_receipt_verification_scope():
            # An unverified read cannot prime the first verification.
            store.list_market_daily_ingestion_receipts(
                start_date=_TRADE_DATE, end_date=_TRADE_DATE, verify=False
            )
            original = await asyncio.to_thread(read)
            assert len(original) == len(checks) == 2
            original[0]["symbols"].clear()
            fresh = read()
            assert fresh[0]["symbols"] == ["600001"] and len(checks) == 2
            store.ingest_scoped_market_daily_batch(
                trade_date=_TRADE_DATE,
                provider_name="unit_fixture",
                bars=_create_bars([("600003", 20.0)]),
            )
            expanded = await asyncio.to_thread(read)
            assert {s for r in expanded for s in r["symbols"]} == {
                "600001",
                "600002",
                "600003",
            }
            assert len(checks) > 2
            total = len(checks)
        with daily_receipt_verification_scope():
            assert read() == expanded and len(checks) > total

    asyncio.run(review())


@pytest.mark.parametrize("symbol", ["600001", "600002"])
def test_unchanged_receipt_cannot_hide_a_committed_bar_change(tmp_path, symbol):

    from data.market_daily_store import daily_receipt_verification_scope

    store = DataStore(tmp_path / "market")
    store.ingest_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="unit_fixture",
        bars=_create_bars([("600001", 10.0)]),
    )
    store.ingest_scoped_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="unit_fixture",
        bars=_create_bars([("600002", 20.0)]),
    )

    def read():
        return resolve_daily_bar_receipts(
            data_store=store, start_date=_TRADE_DATE, end_date=_TRADE_DATE
        )

    with daily_receipt_verification_scope():
        assert len(read()) == 2
        with sqlite3.connect(store._meta_path) as writer:
            assert (
                writer.execute(
                    "UPDATE market_bars SET close=close+1 WHERE symbol=?", (symbol,)
                ).rowcount
                == 1
            )
        with pytest.raises(ValueError, match="market_daily_ingestion_receipt_drift"):
            read()


def test_receipt_reuse_never_crosses_database_or_file_identity(tmp_path):

    from data.market_daily_store import daily_receipt_verification_scope

    primary = DataStore(tmp_path / "primary")
    replacement = DataStore(tmp_path / "replacement")
    for store in (primary, replacement):
        store.ingest_market_daily_batch(
            trade_date=_TRADE_DATE,
            provider_name="unit_fixture",
            bars=_create_bars([("600001", 10.0)]),
        )

    def read(store):
        return store.list_market_daily_ingestion_receipts(
            start_date=_TRADE_DATE, end_date=_TRADE_DATE
        )

    assert read(primary) == read(replacement)
    with sqlite3.connect(replacement._meta_path) as conn:
        conn.execute("UPDATE market_bars SET close=12.50")
    with daily_receipt_verification_scope():
        assert read(primary)
        with pytest.raises(ValueError, match="market_daily_ingestion_receipt_drift"):
            read(replacement)
        (tmp_path / "primary").rename(tmp_path / "old")
        (tmp_path / "replacement").rename(tmp_path / "primary")
        with pytest.raises(ValueError, match="market_daily_ingestion_receipt_drift"):
            read(primary)


def test_observer_unavailable_falls_back_to_full_verification(tmp_path, monkeypatch):

    from data import market_daily_store as daily

    store = DataStore(tmp_path / "market")
    store.ingest_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="unit_fixture",
        bars=_create_bars([("600001", 10.0)]),
    )
    connect = daily.connect_meta_sqlite

    def unavailable(*args, **kwargs):
        if kwargs.get("serialized_observer"):
            raise sqlite3.OperationalError("no read-only observer")
        return connect(*args, **kwargs)

    monkeypatch.setattr(daily, "connect_meta_sqlite", unavailable)
    with daily.daily_receipt_verification_scope():
        assert store.list_market_daily_ingestion_receipts(
            start_date=_TRADE_DATE, end_date=_TRADE_DATE
        )
        with sqlite3.connect(store._meta_path) as conn:
            conn.execute("UPDATE market_bars SET close=12.50")
        with pytest.raises(ValueError, match="market_daily_ingestion_receipt_drift"):
            store.list_market_daily_ingestion_receipts(
                start_date=_TRADE_DATE, end_date=_TRADE_DATE
            )


def test_concurrent_revision_cannot_be_cached_as_verified(tmp_path, monkeypatch):

    from data.market_daily_store import daily_receipt_verification_scope

    store = DataStore(tmp_path / "market")
    store.ingest_market_daily_batch(
        trade_date=_TRADE_DATE,
        provider_name="unit_fixture",
        bars=_create_bars([("600001", 10.0)]),
    )
    verify = store._verify_market_daily_receipt

    def change_after_check(conn, receipt):
        result = verify(conn, receipt)
        if result:
            with sqlite3.connect(store._meta_path) as writer:
                writer.execute("UPDATE market_bars SET close=11.00")
        return result

    monkeypatch.setattr(store, "_verify_market_daily_receipt", change_after_check)
    with daily_receipt_verification_scope():
        for _ in range(2):
            with pytest.raises(
                ValueError, match="market_daily_ingestion_receipt_drift"
            ):
                store.list_market_daily_ingestion_receipts(
                    start_date=_TRADE_DATE, end_date=_TRADE_DATE
                )
