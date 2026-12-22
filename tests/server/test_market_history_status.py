"""Only replayed, dated status can exempt an older session from price recovery."""

from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace

import pytest

from data.dataset.catalog import DatasetCatalog
from data.dataset.manifest import (
    publish_daily_bar_dataset_manifest,
    read_daily_bar_dataset_manifest,
)
from data.dataset.reader import read_daily_bar_dataset
from data.store import DataStore
from server.db import AppDatabase
from server.services.market.market_universe_automation import (
    MarketUniverseAutomationService,
)
from server.services.market.market_universe_coverage import (
    archived_stock_status,
    compute_market_coverage_evidence_fingerprint,
    measure_history_coverage,
)
from server.services.market.market_universe_truth import MarketUniversePolicy
from server.services.research.dataset_policy import (
    EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID,
)
from tests.data.dataset.test_historical_session_status import CAPTURED_AT, DAYS, _inputs
from tests.server.test_verified_interval_dataset import _verified_day


def _archived(tmp_path, inputs=_inputs):
    root = tmp_path / "research"
    objects, base, _, capture = inputs(root)
    parts = []
    for original in base.partitions:
        ref = _verified_day(
            root, original.partition_date, instruments=original.instruments
        )
        part = read_daily_bar_dataset_manifest(objects, ref).partitions[0]
        parts.append(replace(part, instruments=original.instruments))
    archive = replace(
        base,
        resolver_policy_id=EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID,
        verification_required=True,
        partitions=tuple(parts),
    )
    ref = publish_daily_bar_dataset_manifest(objects, archive)
    assert read_daily_bar_dataset(objects, ref).snapshot == archive
    DatasetCatalog(root).register(
        objects, ref, registered_at=CAPTURED_AT + timedelta(minutes=1)
    )
    return ref, objects, capture


def _service(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    return MarketUniverseAutomationService(
        db=db,
        config=SimpleNamespace(data_source="unit_fixture"),
        source=SimpleNamespace(),
        data_store=DataStore(tmp_path),
        throttle_seconds=0,
    )


def test_archive_only_exempts_exact_older_halts_at_a_replayable_cutoff(tmp_path):
    service = _service(tmp_path)
    ref, objects, capture = _archived(tmp_path)
    end = (DAYS[-1] + timedelta(days=1)).isoformat()
    days = [str(d) for d in DAYS] + [end]
    members = ["600000", "600001"]
    full = [
        dict(
            provider_name="unit_fixture",
            trade_date=day,
            symbols=members[1:],
            row_count=1,
        )
        for day in days
    ]
    args = days, full, [], members, []
    assert service._verified_session_halts(*args, as_of=CAPTURED_AT) == {}
    now = CAPTURED_AT + timedelta(hours=1)
    states = service._verified_session_halts(*args, as_of=now)
    assert states[days[0]].active == {"600000"}
    assert states[days[1]].archive_halts == {"600000"}
    assert states[days[1]].dataset_id == ref.dataset_id
    assert service._verified_session_halts(*args, as_of=CAPTURED_AT) == {}
    stats = measure_history_coverage(
        policy=MarketUniversePolicy(),
        frames={},
        trading_dates=days,
        trade_date=end,
        members=members,
        member_metadata=[],
        receipts=full,
        scoped_receipts=[],
        verified_halts=states,
        snapshot_id="master",
        scoped_drift=False,
    )
    assert stats["archived_halts"] == {
        days[1]: {"dataset_id": ref.dataset_id, "symbols": ["600000"]}
    }
    assert stats["latest_session_uncovered"] == 1
    assert stats["full_market_uncovered_symbol_session_count"] == 2
    assert stats["missing_bar_count"] == stats["unverified_session_count"] == 1
    assert end not in states
    assert days[1] not in archived_stock_status(
        tmp_path / "research", days[:2], as_of=now
    )
    attempted = []
    service._recover_missing_symbols = lambda day, provider, gap, **kwargs: (
        attempted.append(day) or 0
    )
    service._recover_history(
        current=now,
        trade_date=end,
        provider="unit_fixture",
        members=members,
        metadata=[],
        receipts=full,
        scoped=[],
        halts=states,
        sessions=days,
    )
    assert attempted == [days[0]]
    for day in (0, 2):
        full[day].update(symbols=members, row_count=2)
    info = dict(
        snapshot_id="master", trading_dates=days, receipts=full, members=members
    )
    fingerprint = compute_market_coverage_evidence_fingerprint(
        **info, verified_halts=states
    )
    assert fingerprint and compute_market_coverage_evidence_fingerprint(**info) is None
    assert fingerprint != compute_market_coverage_evidence_fingerprint(
        **info,
        verified_halts={
            days[1]: replace(states[days[1]], dataset_id="another-archive")
        },
    )
    # A late price contradicts the halt. Neither fact can silently win.
    full[1].update(symbols=members, row_count=2)
    states = service._verified_session_halts(*args, as_of=now)
    assert states[days[1]].conflicts == {"600000"}
    assert not states[days[1]].halted
    assert (
        compute_market_coverage_evidence_fingerprint(**info, verified_halts=states)
        is None
    )
    full[1].update(symbols=members[1:], row_count=1)
    objects._path_for(capture.raw_object_ref.object_id).unlink()
    assert service._verified_session_halts(*args, as_of=now) == {}


def test_exchange_missing_even_when_global_row_threshold_passes():
    members = [str(600000 + i) for i in range(100)] + ["920001"]
    day = str(DAYS[-1])
    args = dict(
        policy=MarketUniversePolicy(),
        frames={},
        trading_dates=[day],
        trade_date=day,
        members=members,
        member_metadata=[],
        snapshot_id="master",
        verified_halts={},
        scoped_drift=False,
        receipts=[dict(symbols=members[:-1], trade_date=day, row_count=100)],
        scoped_receipts=[],
    )
    cov = measure_history_coverage(**args)
    assert cov["missing_exchanges"] == ["BSE"]
    assert "full_market_exchange_missing" in cov["blockers"]
    assert "full_market_latest_cross_section_incomplete" not in cov["blockers"]
    assert cov["latest_session_uncovered"] == cov["unverified_session_count"] == 1
    args["scoped_receipts"] = [dict(trade_date=day, symbols=["920001"])]
    assert not measure_history_coverage(**args)["missing_exchanges"]


def test_absent_venue_and_incomplete_responses_never_park_price_recovery(tmp_path):
    import pandas as pd

    service = _service(tmp_path)
    day, end = map(str, DAYS)
    calls = []

    def fetch(session):
        calls.append(session)
        # The second response drops a previously observed stock.
        return pd.DataFrame(
            {"symbol": ["600000" if len(calls) != 2 else "600001"], "timestamp": [day]}
        )

    service._daily_batch_source = SimpleNamespace(fetch_market_daily_bars=fetch)

    def check(symbol):
        return service._recover_history(
            current=CAPTURED_AT,
            trade_date=end,
            provider="unit_fixture",
            members=["600000", symbol],
            metadata=[],
            receipts=[
                dict(provider_name="unit_fixture", trade_date=day, symbols=["600000"])
            ],
            scoped=[],
            halts={},
            sessions=[day, end],
        )

    absent = check("920001")
    assert absent["attempted"] == 1 and not absent["awaiting_status"]
    truncated = check("600002")
    assert truncated["failed"] == 1 and not truncated["awaiting_status"]
    pending = check("600002")
    assert list(pending["awaiting_status"]) == [day]
    assert calls == [day, day, day]


def test_archive_preserves_beijing_no_transaction_without_claiming_a_halt(tmp_path):
    from tests.data.dataset import test_bse_official_activity as bse

    svc = _service(tmp_path)
    ref, _, _ = _archived(tmp_path, bse._inputs)
    end = (bse.DAYS[-1] + timedelta(days=1)).isoformat()
    day = str(bse.DAYS[-1])
    members = [k.symbol for k in bse.KEYS]
    days = [day, end]
    prices = [
        dict(trade_date=day, symbols=members[1:], row_count=1),
        dict(trade_date=end, symbols=members, row_count=2),
    ]
    states = svc._verified_session_halts(
        days, prices, [], members, [], as_of=bse.CAPTURED_AT + timedelta(hours=1)
    )
    assert states[day].archive_no_transactions == {members[0]}
    assert not states[day].halted
    stats = measure_history_coverage(
        policy=MarketUniversePolicy(),
        frames={},
        trading_dates=days,
        trade_date=end,
        members=members,
        member_metadata=[],
        receipts=prices,
        scoped_receipts=[],
        verified_halts=states,
        snapshot_id="master",
        scoped_drift=False,
    )
    assert stats["verified_halt_session_count"] == stats["archived_halt_count"] == 0
    assert (
        stats["no_transaction_count"] == 1
        and stats["full_market_uncovered_symbol_session_count"] == 0
    )
    assert stats["archived_halts"][day] == {
        "dataset_id": ref.dataset_id,
        "symbols": [],
        "no_transactions": [members[0]],
    }
    assert compute_market_coverage_evidence_fingerprint(
        snapshot_id="master",
        trading_dates=days,
        receipts=prices,
        members=members,
        verified_halts=states,
    )
    prices[0]["symbols"] = members
    assert svc._verified_session_halts(
        days, prices, [], members, [], as_of=bse.CAPTURED_AT + timedelta(hours=1)
    )[day].conflicts == {members[0]}


def test_repeated_status_read_revalidates_master_bytes_and_cutoff(
    tmp_path, monkeypatch
):
    from data.market.capture import read_provider_capture
    from data.storage.objects import ContentAddressedObjectStore
    from server.services.market.market_universe_truth import normalize_a_share_members
    from tests.data.providers import test_official_stock_master as master

    svc = _service(tmp_path)
    objects = ContentAddressedObjectStore(tmp_path / "research" / "objects")
    rows, refs, started, completed = master._capture(objects)
    day = master.DAYS[-1].isoformat()
    members = [r["symbol"] for r in rows]
    svc._data_store.save_market_universe_snapshot(
        trade_date=day,
        provider_name="akshare",
        members=normalize_a_share_members(members),
        source_capture_ids=refs,
        source_metadata=rows,
        capture_started_at=started,
        capture_completed_at=completed,
    )
    full = [dict(trade_date=day, symbols=[s for s in members if s != "000001"])]

    def verify(at):
        return svc._verified_session_halts([day], full, [], members, [], as_of=at)

    assert verify(completed)[day].master_halts == {"000001"}
    monkeypatch.setattr(
        "pandas.read_excel",
        lambda *args, **kwargs: pytest.fail("unchanged workbook was decoded again"),
    )
    assert verify(completed)[day].master_halts == {"000001"}
    assert not verify(completed - timedelta(microseconds=1))
    captures = [read_provider_capture(objects, objects.resolve_ref(i)) for i in refs]
    raw = next(c.raw_object_ref for c in captures if c.provider == "szse")
    path = objects._path_for(raw.object_id)
    data = path.read_bytes()
    path.chmod(0o600)
    path.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    assert not verify(completed)
