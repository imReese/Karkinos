from __future__ import annotations

import hashlib
import json
import sqlite3

import pandas as pd
import pytest

from analytics.dataset_snapshot import (
    build_backtest_dataset_snapshot,
    verify_backtest_dataset_snapshot_replay,
)
from core.types import AssetClass, BarFrequency, Symbol
from data.handler import DataHandler
from data.research_market_data import (
    VERIFIED_SUPPLEMENT_NORMALIZATION,
    complete_research_market_binding,
    load_research_market_frames,
    research_market_binding,
)
from data.store import DataStore


def _batch(day, volume=100, amount=1000):
    return pd.DataFrame(
        {
            "symbol": ["600001"],
            "timestamp": [pd.Timestamp(day)],
            "open": [10.0],
            "high": [11.0],
            "low": [9.0],
            "close": [10.0],
            "volume": [volume],
            "amount": [amount],
        }
    )


def _legacy_receipt(store, provider="tushare"):
    receipt = store.ingest_market_daily_batch(
        trade_date="2026-01-05", provider_name=provider, bars=_batch("2026-01-05")
    )
    receipt.pop("units")
    receipt.pop("price_basis")
    receipt.pop("receipt_fingerprint")
    receipt["schema_version"] = "karkinos.market_daily_ingestion_receipt.v2"
    receipt["storage_authority"] = "sqlite_market_bars_v2:stock"
    receipt["receipt_fingerprint"] = (
        "sha256:"
        + hashlib.sha256(
            json.dumps(
                receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode()
        ).hexdigest()
    )
    with sqlite3.connect(store._meta_path) as conn:
        conn.execute(
            "UPDATE market_daily_ingestion_receipts SET receipt_json=?",
            (json.dumps(receipt),),
        )
    return receipt


def test_research_normalizes_only_bound_legacy_units_and_replays_both_versions(
    tmp_path,
):
    store = DataStore(tmp_path)
    old = _legacy_receipt(store)
    new = store.ingest_market_daily_batch(
        trade_date="2026-01-06",
        provider_name="tushare",
        bars=_batch("2026-01-06", 10000, 1000000),
    )
    binding = research_market_binding([old, new])
    args = dict(
        binding=binding,
        symbols=["600001"],
        start_date="2026-01-05",
        end_date="2026-01-06",
    )
    frames = load_research_market_frames(tmp_path, **args)
    assert frames["600001"]["volume"].tolist() == [10000, 10000]
    assert frames["600001"]["amount"].tolist() == [1000000, 1000000]
    assert (
        store.get_market_daily_ingestion_receipt(
            trade_date="2026-01-05", provider_name="tushare"
        )
        == old
    )
    raw = store.load_bars(Symbol("600001"), instrument_type="stock")
    assert raw["volume"].tolist() == [100, 10000]
    snapshots = []
    for frame, provenance in [(raw, None), (frames["600001"], binding)]:
        snapshots.append(
            build_backtest_dataset_snapshot(
                start_date=args["start_date"],
                end_date=args["end_date"],
                configured_source=None,
                data_handlers={
                    Symbol("600001"): DataHandler(
                        frame, Symbol("600001"), asset_class=AssetClass.STOCK
                    )
                },
                store=store,
                source_names=[],
                market_data_binding=provenance,
            )
        )
    assert snapshots[0]["snapshot_id"] != snapshots[1]["snapshot_id"]
    for snapshot in snapshots:
        assert (
            verify_backtest_dataset_snapshot_replay(snapshot, store_root=tmp_path)[
                "status"
            ]
            == "pass"
        )
    with sqlite3.connect(store._meta_path) as conn:
        conn.execute("UPDATE market_bars SET amount=amount+1 WHERE symbol='600001'")
    assert (
        verify_backtest_dataset_snapshot_replay(snapshots[1], store_root=tmp_path)[
            "status"
        ]
        == "blocked"
    )


def test_unknown_legacy_units_are_not_guessed(tmp_path):
    store = DataStore(tmp_path)
    old = _legacy_receipt(store, "akshare")
    with pytest.raises(ValueError, match="legacy_units_unknown"):
        load_research_market_frames(
            tmp_path,
            binding=research_market_binding([old]),
            symbols=["600001"],
            start_date="2026-01-05",
            end_date="2026-01-05",
        )


def test_receipt_membership_excludes_unbound_rows(tmp_path):
    store = DataStore(tmp_path)
    receipt = store.ingest_market_daily_batch(
        trade_date="2026-01-05", provider_name="fixture", bars=_batch("2026-01-05")
    )
    store.save_bars(
        Symbol("600002"),
        BarFrequency.DAILY,
        _batch("2026-01-05").drop(columns="symbol"),
        instrument_type="stock",
    )
    frames = load_research_market_frames(
        tmp_path,
        binding=research_market_binding([receipt]),
        symbols=["600001", "600002"],
        start_date="2026-01-05",
        end_date="2026-01-05",
    )
    assert set(frames) == {"600001"}


def test_missing_history_binds_exact_verified_dataset_without_rewriting_receipts(
    tmp_path,
    monkeypatch,
):
    from dataclasses import replace
    from datetime import timedelta

    from data.dataset import reader
    from data.dataset.catalog import DatasetCatalog
    from data.dataset.manifest import publish_daily_bar_dataset_manifest
    from tests.server.test_deployment_scope_datasets import _composed
    from tests.server.test_verified_interval_dataset import (
        DAYS,
        NOW,
        STOCK,
        _verified_day,
    )

    objects, canonical = _composed(tmp_path)
    market = DataStore(tmp_path)
    receipts = [
        market.ingest_market_daily_batch(
            trade_date=day.isoformat(), provider_name="fixture", bars=_batch(day)
        )
        for day in DAYS
    ]
    original = research_market_binding(receipts)
    # A newer one-session result must not shadow a complete historical range.
    _verified_day(tmp_path / "research", DAYS[-1], instruments=(STOCK,))
    other = publish_daily_bar_dataset_manifest(
        objects,
        replace(
            canonical.snapshot, cutoff=canonical.snapshot.cutoff + timedelta(seconds=1)
        ),
    )
    DatasetCatalog(tmp_path / "research").register(objects, other)
    read_original = reader.read_daily_bar_dataset
    examined = []
    conflicting_ref = canonical.ref

    def read_candidate(store, ref):
        if ref == conflicting_ref:
            examined.append(ref)
            raise reader.DatasetReaderIntegrityError(
                "dataset_reader_verification_not_matched"
            )
        return read_original(store, ref)

    monkeypatch.setattr(reader, "read_daily_bar_dataset", read_candidate)
    arguments = dict(
        symbols=["600000", "600001"],
        start_date=DAYS[0].isoformat(),
        end_date=DAYS[-1].isoformat(),
    )
    binding, frames = complete_research_market_binding(
        tmp_path, binding=original, as_of=NOW + timedelta(seconds=2), **arguments
    )
    assert binding["normalizer_version"] == VERIFIED_SUPPLEMENT_NORMALIZATION
    assert conflicting_ref in examined
    canonical = read_original(objects, other)
    assert binding["point_in_time_verified"] is False
    assert binding["verified_dataset_supplements"] == [
        {
            "dataset_id": canonical.ref.dataset_id,
            "symbols": ["600000"],
            "session_memberships": [
                {"trade_date": day.isoformat(), "symbols": ["600000"]} for day in DAYS
            ],
        }
    ]
    assert frames["600000"]["volume"].tolist() == [123456, 123456]
    assert frames["600001"]["volume"].tolist() == [100, 100]
    assert (
        market.list_market_daily_ingestion_receipts(
            start_date=arguments["start_date"], end_date=arguments["end_date"]
        )
        == receipts
    )
    replayed = load_research_market_frames(tmp_path, binding=binding, **arguments)
    pd.testing.assert_frame_equal(frames["600000"], replayed["600000"])
    too_early = {
        **binding,
        "verified_supplement_as_of": (
            canonical.snapshot.cutoff - timedelta(seconds=1)
        ).isoformat(),
    }
    with pytest.raises(ValueError, match="supplement_unverified"):
        load_research_market_frames(tmp_path, binding=too_early, **arguments)
    overlapping = {
        **binding,
        "verified_dataset_supplements": [
            {"dataset_id": canonical.ref.dataset_id, "symbols": ["600001"]}
        ],
    }
    with pytest.raises(ValueError, match="supplement_overlap"):
        load_research_market_frames(tmp_path, binding=overlapping, **arguments)
    damaged = objects._path_for(canonical.ref.manifest_ref.object_id)
    damaged.chmod(0o644)
    damaged.write_bytes(b"corrupt")
    with pytest.raises(Exception, match="object_integrity_mismatch"):
        load_research_market_frames(tmp_path, binding=binding, **arguments)


@pytest.mark.parametrize("conflicting", [False, True])
def test_partial_symbol_history_adds_only_bound_missing_sessions(tmp_path, conflicting):
    from tests.server.test_deployment_scope_datasets import _composed
    from tests.server.test_verified_interval_dataset import DAYS, NOW

    _, canonical = _composed(tmp_path)
    market = DataStore(tmp_path)
    first = _batch(DAYS[0])
    partial = first.copy()
    partial["symbol"] = "600000"
    partial["open"] = 10.48
    partial["high"] = 10.58
    partial["low"] = 10.38
    partial["close"] = 10.25 if conflicting else 10.48
    if conflicting:
        partial["low"] = 10.20
    receipts = [
        market.ingest_market_daily_batch(
            trade_date=DAYS[0].isoformat(),
            provider_name="fixture",
            bars=pd.concat([first, partial], ignore_index=True),
        ),
        market.ingest_market_daily_batch(
            trade_date=DAYS[1].isoformat(),
            provider_name="fixture",
            bars=_batch(DAYS[1]),
        ),
    ]
    args = dict(
        symbols=["600000", "600001"],
        start_date=DAYS[0].isoformat(),
        end_date=DAYS[-1].isoformat(),
    )
    original = research_market_binding(receipts)
    if conflicting:
        with pytest.raises(
            ValueError, match="research_market_supplement_price_conflict:600000"
        ):
            complete_research_market_binding(
                tmp_path, binding=original, as_of=NOW, **args
            )
        # The earlier research binding remains immutable and replayable.
        binding = {
            **original,
            "normalizer_version": VERIFIED_SUPPLEMENT_NORMALIZATION,
            "verified_supplement_as_of": NOW.isoformat(),
            "verified_dataset_supplements": [
                {
                    "dataset_id": canonical.ref.dataset_id,
                    "symbols": ["600000"],
                    "session_memberships": [
                        {"trade_date": DAYS[-1].isoformat(), "symbols": ["600000"]}
                    ],
                }
            ],
        }
        frames = load_research_market_frames(tmp_path, binding=binding, **args)
        assert frames["600000"]["close"].tolist() == [10.25, 10.48]
    else:
        binding, frames = complete_research_market_binding(
            tmp_path, binding=original, as_of=NOW, **args
        )
        assert frames["600000"]["close"].tolist() == [10.48, 10.48]
    supplement = binding["verified_dataset_supplements"][0]
    assert supplement == {
        "dataset_id": canonical.ref.dataset_id,
        "symbols": ["600000"],
        "session_memberships": [
            {"trade_date": DAYS[-1].isoformat(), "symbols": ["600000"]}
        ],
    }
    replayed = load_research_market_frames(tmp_path, binding=binding, **args)
    for symbol in frames:
        pd.testing.assert_frame_equal(frames[symbol], replayed[symbol])
    bad = {
        **binding,
        "verified_dataset_supplements": [
            {
                **supplement,
                "session_memberships": [
                    {"trade_date": day.isoformat(), "symbols": ["600000"]}
                    for day in DAYS
                ],
            }
        ],
    }
    with pytest.raises(ValueError, match="supplement_overlap"):
        load_research_market_frames(tmp_path, binding=bad, **args)


def test_research_reuses_each_verified_receipt_read_and_keeps_typed_date_bounds(
    tmp_path, monkeypatch
):
    store = DataStore(tmp_path)
    receipts = [
        store.ingest_market_daily_batch(
            trade_date=day, provider_name="fixture", bars=_batch(day, amount=amount)
        )
        for day, amount in (("2026-01-05", 1000), ("2026-01-06", 2000))
    ]
    store.save_bars(
        Symbol("600001"),
        BarFrequency.DAILY,
        _batch("2026-01-05", amount=999999).drop(columns="symbol"),
        instrument_type="etf",
    )
    store.save_bars(
        Symbol("600001"),
        BarFrequency.DAILY,
        _batch("2026-01-07", amount=777777).drop(columns="symbol"),
        instrument_type="stock",
    )
    queries = []
    connect = sqlite3.connect

    def traced_connect(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connection.set_trace_callback(queries.append)
        return connection

    monkeypatch.setattr("data.research_market_data.sqlite3.connect", traced_connect)
    frames = load_research_market_frames(
        tmp_path,
        binding=research_market_binding(receipts),
        symbols=["600001"],
        start_date="2026-01-05",
        end_date="2026-01-06",
    )
    assert frames["600001"]["amount"].tolist() == [1000, 2000]
    assert len(
        [
            query
            for query in queries
            if query.lstrip().upper().startswith("SELECT")
            and "FROM main.market_bars" in query
        ]
    ) == len(receipts)

    # Reusing rows from the same transaction must still replay the complete
    # receipt, even when the caller requests only a subset of its members.
    with connect(store._meta_path) as connection:
        connection.execute(
            "UPDATE market_bars SET amount=amount+1 "
            "WHERE instrument_type='stock' AND timestamp<'2026-01-06'"
        )
    with pytest.raises(ValueError, match="research_market_receipt_drift"):
        load_research_market_frames(
            tmp_path,
            binding=research_market_binding(receipts),
            symbols=["600099"],
            start_date="2026-01-05",
            end_date="2026-01-06",
        )


def test_adjacent_verified_archives_cover_only_missing_sessions_and_replay_exactly(
    tmp_path,
):
    from datetime import timedelta

    from tests.server.test_verified_interval_dataset import DAYS, NOW, _verified_day

    store = DataStore(tmp_path)
    original = research_market_binding(
        [
            store.ingest_market_daily_batch(
                trade_date=d.isoformat(), provider_name="fixture", bars=_batch(d)
            )
            for d in DAYS
        ]
    )
    args = dict(
        symbols=["600000", "600001"],
        start_date=DAYS[0].isoformat(),
        end_date=DAYS[-1].isoformat(),
    )
    first = _verified_day(tmp_path / "research", DAYS[0])
    earlier, frames = complete_research_market_binding(
        tmp_path, binding=original, as_of=NOW, **args
    )
    _, none = complete_research_market_binding(
        tmp_path, binding=original, as_of=NOW, dataset_ids=[], **args
    )
    assert "600000" not in none
    assert len(frames["600000"]) == 1
    second = _verified_day(tmp_path / "research", DAYS[1])
    joined, frames = complete_research_market_binding(
        tmp_path, binding=original, as_of=NOW, **args
    )
    assert not joined["point_in_time_verified"]
    assert {
        x["dataset_id"]: x["session_memberships"]
        for x in joined["verified_dataset_supplements"]
    } == {
        ref.dataset_id: [{"trade_date": day.isoformat(), "symbols": ["600000"]}]
        for day, ref in zip(DAYS, [first, second], strict=True)
    }
    assert len(frames["600000"]) == len(frames["600001"]) == 2
    assert (
        len(load_research_market_frames(tmp_path, binding=earlier, **args)["600000"])
        == 1
    )
    assert "600000" not in load_research_market_frames(
        tmp_path, binding=original, **args
    )
    replay = load_research_market_frames(tmp_path, binding=joined, **args)
    for symbol in frames:
        pd.testing.assert_frame_equal(frames[symbol], replay[symbol])
    _, early = complete_research_market_binding(
        tmp_path, binding=original, as_of=NOW - timedelta(days=60), **args
    )
    assert "600000" not in early


@pytest.mark.parametrize("untyped", [False, True])
def test_typed_recovery_preserves_legacy_units_and_excludes_unbound_symbols(
    tmp_path, untyped
):
    from data.research_market_data import resolve_daily_bar_receipts

    market = DataStore(tmp_path)
    day = "2026-01-05"
    receipt = _legacy_receipt(market)
    if untyped:
        receipt["schema_version"] = "karkinos.market_daily_ingestion_receipt.v1"
        receipt["storage_authority"] = "sqlite_market_bars"
        receipt.pop("receipt_fingerprint")
        receipt["receipt_fingerprint"] = (
            "sha256:"
            + hashlib.sha256(
                json.dumps(
                    receipt, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode()
            ).hexdigest()
        )
        with sqlite3.connect(market._meta_path) as conn:
            conn.execute(
                "update market_daily_ingestion_receipts set receipt_json=?",
                (json.dumps(receipt),),
            )
    before = research_market_binding([receipt])
    scoped = market.ingest_scoped_market_daily_batch(
        trade_date=day,
        provider_name="tushare",
        bars=_batch(day, volume=1200, amount=14000).assign(symbol="920001"),
    )
    market.save_bars(
        Symbol("600003"),
        BarFrequency.DAILY,
        _batch(day).drop(columns="symbol"),
        instrument_type="stock",
    )
    receipts = resolve_daily_bar_receipts(
        data_store=market, start_date=day, end_date=day
    )
    args = dict(symbols=["600001", "920001", "600003"], start_date=day, end_date=day)
    assert receipts == [receipt, scoped]
    assert set(market.load_market_bar_windows(**args, receipts=[receipt])) == {"600001"}
    assert set(market.load_market_bar_windows(**args, receipts=receipts)) == {
        "600001",
        "920001",
    }
    assert set(load_research_market_frames(tmp_path, binding=before, **args)) == {
        "600001"
    }
    binding = research_market_binding(receipts)
    frames = load_research_market_frames(tmp_path, binding=binding, **args)
    assert set(frames) == {"600001", "920001"}
    assert frames["600001"]["volume"].tolist() == [10000]
    assert frames["920001"]["volume"].tolist() == [1200]
    assert frames["920001"]["amount"].tolist() == [14000]
    binding["receipts"][1]["scope_fingerprint"] = "sha256:" + "0" * 64
    with pytest.raises(ValueError, match="drift"):
        load_research_market_frames(tmp_path, binding=binding, **args)


def test_unrelated_scope_damage_does_not_block_a_different_history_window(tmp_path):
    from data.research_market_data import resolve_daily_bar_receipts

    market = DataStore(tmp_path)
    first, second = "2026-01-05", "2026-01-06"
    for day in [first, second]:
        market.ingest_market_daily_batch(
            trade_date=day, provider_name="fixture", bars=_batch(day)
        )
        market.ingest_scoped_market_daily_batch(
            trade_date=day,
            provider_name="fixture",
            bars=_batch(day).assign(symbol="600000"),
        )
    with sqlite3.connect(market._meta_path) as conn:
        conn.execute(
            "UPDATE market_daily_scoped_receipts SET receipt_json='{}' WHERE trade_date=?",
            (first,),
        )
    assert (
        len(
            resolve_daily_bar_receipts(
                data_store=market, start_date=second, end_date=second
            )
        )
        == 2
    )
    with pytest.raises(ValueError, match="drift"):
        resolve_daily_bar_receipts(data_store=market, start_date=first, end_date=second)
