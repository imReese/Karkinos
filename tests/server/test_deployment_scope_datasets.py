"""Complete daily shards and dated selection retain their original evidence."""

import json
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone

import pytest

from core.types import InstrumentKey, InstrumentType
from data.dataset.manifest import (
    bind_stock_master_observation,
    publish_daily_bar_dataset_manifest,
)
from data.dataset.model import DailyBarDatasetMembership, DailyBarDatasetSnapshot
from data.dataset.reader import DatasetReaderIntegrityError, read_daily_bar_dataset
from data.market.contracts import DailyBarRequest
from data.storage.objects import ContentAddressedObjectStore
from data.store import DataStore
from server.persistence.jobs import SQLiteJobStore
from server.services.market.market_universe_truth import (
    MarketUniversePolicy,
    build_market_universe_truth,
    normalize_a_share_members,
)
from server.services.market.verified_daily_market_jobs import (
    enqueue_verified_daily_market_jobs_for_range,
)
from server.services.research.datasets import (
    ResearchDatasetError,
    ensure_forward_seed_for_source,
    publish_verified_interval_dataset,
)
from tests.server.test_market_universe_truth import _bars
from tests.server.test_verified_interval_dataset import (
    DAYS,
    NOW,
    STOCK,
    _db,
    _finished_job,
    _verified_day,
)

SECOND = InstrumentKey("600001", InstrumentType.STOCK)


def _composed(tmp_path, *, reverse=False):
    db = _db(tmp_path)
    root = tmp_path / "research"
    jobs = []
    for day, instruments in (
        (DAYS[0], (STOCK,)),
        (DAYS[1], (STOCK,)),
        (DAYS[1], (SECOND,)),
    ):
        ref = _verified_day(root, day, instruments=instruments)
        jobs.append(_finished_job(db, day, ref.dataset_id, instruments=instruments))
    memberships = tuple(
        DailyBarDatasetMembership(
            day,
            instruments,
            datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc)
            + timedelta(hours=8, minutes=5),
        )
        for day, instruments in ((DAYS[0], (STOCK,)), (DAYS[1], (STOCK, SECOND)))
    )
    summary = publish_verified_interval_dataset(
        root,
        DailyBarRequest((STOCK, SECOND), *DAYS),
        db=db,
        job_ids=tuple(reversed(jobs) if reverse else jobs),
        session_memberships=memberships,
        universe_policy_id="fixture.dynamic.v1",
    )
    store = ContentAddressedObjectStore(root / "objects")
    result = read_daily_bar_dataset(
        store, type(ref)(store.resolve_ref(summary["dataset_id"]))
    )
    return store, result


def test_dated_shards_replay_exact_membership_and_order(tmp_path):
    store, result = _composed(tmp_path)
    _, reversed_result = _composed(tmp_path / "reversed", reverse=True)
    assert result.ref == reversed_result.ref
    assert [(bar.session_date, bar.instrument) for bar in result.bars] == [
        (DAYS[0], STOCK),
        (DAYS[1], STOCK),
        (DAYS[1], SECOND),
    ]
    assert result.snapshot.instruments_for_session(DAYS[0]) == (STOCK,)
    assert result.snapshot.instruments_for_session(DAYS[1]) == (STOCK, SECOND)
    assert result.snapshot.membership_evidence_bound is False
    manifest = json.loads(store.read_bytes(result.ref.manifest_ref))
    assert "schema_version" not in manifest
    assert manifest["verification_required"] is True


def test_shards_reject_missing_or_duplicate_members(tmp_path):
    _, result = _composed(tmp_path)
    with pytest.raises(ValueError, match="shard_membership_incomplete"):
        replace(result.snapshot, partitions=result.snapshot.partitions[:-1])
    with pytest.raises(ValueError, match="shard_instrument_duplicate"):
        replace(
            result.snapshot,
            partitions=(*result.snapshot.partitions, result.snapshot.partitions[-1]),
        )
    with pytest.raises(ValueError, match="membership_after_cutoff"):
        replace(
            result.snapshot,
            session_memberships=(
                replace(
                    result.snapshot.session_memberships[0],
                    available_at=NOW + timedelta(days=1),
                ),
                result.snapshot.session_memberships[1],
            ),
        )


def test_membership_replays_actual_stock_master_source_and_time(tmp_path):
    store, result = _composed(tmp_path)
    master = DataStore(tmp_path / "master").save_market_universe_snapshot(
        trade_date=DAYS[1].isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([STOCK.symbol, SECOND.symbol]),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
    )
    identity = bind_stock_master_observation(store, master)
    memberships = tuple(
        replace(
            item, available_at=NOW, source_observation_ids=(identity,), decision_at=NOW
        )
        for item in result.snapshot.session_memberships
    )
    snapshot = replace(result.snapshot, cutoff=NOW, session_memberships=memberships)
    ref = publish_daily_bar_dataset_manifest(store, snapshot)
    assert read_daily_bar_dataset(store, ref).snapshot.membership_evidence_bound is True
    tampered = replace(
        snapshot,
        session_memberships=tuple(
            replace(item, available_at=NOW - timedelta(seconds=1))
            for item in memberships
        ),
    )
    with pytest.raises(
        DatasetReaderIntegrityError, match="membership_evidence_invalid"
    ):
        read_daily_bar_dataset(
            store, publish_daily_bar_dataset_manifest(store, tampered)
        )
    with pytest.raises(ValueError, match="unavailable_at_decision"):
        replace(memberships[-1], decision_at=NOW - timedelta(seconds=1))


def test_range_planner_batches_without_narrowing_declared_universe(tmp_path):
    from types import SimpleNamespace

    from data.source_policy import FREE_CN_RESEARCH_V1

    db = _db(tmp_path)
    instruments = tuple(
        InstrumentKey(str(600000 + index), InstrumentType.STOCK) for index in range(201)
    )
    jobs = enqueue_verified_daily_market_jobs_for_range(
        db,
        SimpleNamespace(
            market_data_verification_source_policy=FREE_CN_RESEARCH_V1.policy_id
        ),
        SQLiteJobStore(db.path),
        instruments=instruments,
        start_date=DAYS[0],
        end_date=DAYS[-1],
        now=NOW,
    )
    assert len(jobs) == 6
    for day in DAYS:
        groups = [
            job.payload["instruments"]
            for job in jobs
            if job.payload["trade_date"] == day.isoformat()
        ]
        assert sorted(len(group) for group in groups) == [1, 100, 100]
        assert {row["symbol"] for group in groups for row in group} == {
            key.symbol for key in instruments
        }


def test_full_scope_defaults_evaluate_every_member_and_legacy_retains_40(tmp_path):
    store = DataStore(tmp_path)
    symbols = [str(600000 + index) for index in range(50)]
    snapshot = store.save_market_universe_snapshot(
        trade_date="2026-08-21",
        provider_name="fixture",
        members=normalize_a_share_members(symbols),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
        source_metadata=[
            {"symbol": symbol, "display_name": "普通股"} for symbol in symbols
        ],
    )
    frames = {symbol: _bars() for symbol in symbols}
    arguments = dict(
        data_store=store,
        snapshot=snapshot,
        start_date="2026-04-01",
        end_date="2026-08-21",
        initial_cash=100_000,
        frames=frames,
    )
    full = build_market_universe_truth(
        **arguments, policy=MarketUniversePolicy(minimum_master_member_count=50)
    )
    legacy_policy = MarketUniversePolicy.legacy(minimum_master_member_count=50)
    legacy = build_market_universe_truth(**arguments, policy=legacy_policy)
    assert full["research_panel"]["member_count"] == 50
    assert full["coverage"]["unresolved"] == 0
    assert full["deployment_scope"]["scope_kind"] == "full_declared_market"
    assert legacy["research_panel"]["member_count"] == 40
    assert "deployment_scope" not in legacy
    assert (
        MarketUniversePolicy.from_dict(legacy_policy.to_dict()).to_dict()
        == legacy_policy.to_dict()
    )


def test_full_scope_excludes_known_special_names_and_blocks_unknown_names(tmp_path):
    from server.services.market.market_universe_truth import (
        market_master_buy_instruments,
    )

    symbols = [str(600000 + index) for index in range(5)]
    market = DataStore(tmp_path / "market")
    master = market.save_market_universe_snapshot(
        trade_date="2026-08-21",
        provider_name="fixture",
        members=normalize_a_share_members(symbols),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
        source_metadata=[
            {"symbol": symbol, "display_name": name}
            for symbol, name in zip(
                symbols, ("普通股", "*ST样本", "样本退", "N样本", None), strict=True
            )
        ],
    )
    policy = MarketUniversePolicy(minimum_master_member_count=5)
    assert market_master_buy_instruments(master, policy, require_status=False) == (
        STOCK,
    )
    with pytest.raises(ValueError, match="trading_state_unverified"):
        market_master_buy_instruments(master, policy)
    truth = build_market_universe_truth(
        data_store=market,
        snapshot=master,
        start_date="2026-04-01",
        end_date="2026-08-21",
        initial_cash=100_000,
        frames={symbol: _bars() for symbol in symbols},
        policy=policy,
    )
    assert truth["status"] == "incomplete"
    assert truth["coverage"] == {
        "expected": 5,
        "evaluated": 1,
        "excluded": 3,
        "unresolved": 1,
        "as_of": master["available_at"],
    }


def test_final_resolver_waits_then_consumes_real_dated_scope_inputs(tmp_path):
    from data.dataset.model import DatasetRef
    from server.persistence.automation_runs import AutomationRunRepository
    from server.persistence.research_observations import ResearchObservationsRepository
    from server.services.market.market_universe_truth import market_deployment_scope
    from server.services.research.datasets import resolve_deployment_evaluation_dataset

    objects, original = _composed(tmp_path)
    db = _db(tmp_path, trading_days=(*DAYS, date(2026, 9, 21)))
    scope = market_deployment_scope(
        MarketUniversePolicy(minimum_master_member_count=1, minimum_history_rows=2)
    )
    args = dict(
        source_result_id=1,
        scope=scope,
        start_date=DAYS[0].isoformat(),
        end_date=DAYS[-1].isoformat(),
        cutoff=NOW,
    )
    assert resolve_deployment_evaluation_dataset(db, **args)["status"] == "waiting"
    market = DataStore(tmp_path / "master")
    memberships = []
    for item in original.snapshot.session_memberships:
        master = market.save_market_universe_snapshot(
            trade_date=item.partition_date.isoformat(),
            provider_name="fixture",
            members=normalize_a_share_members([key.symbol for key in item.instruments]),
            capture_started_at=item.available_at - timedelta(seconds=1),
            capture_completed_at=item.available_at,
            source_metadata=[
                {"symbol": key.symbol, "display_name": "普通股"}
                for key in item.instruments
            ],
        )
        memberships.append(
            replace(
                item,
                source_observation_ids=(
                    bind_stock_master_observation(objects, master),
                ),
                decision_at=item.available_at,
            )
        )
    snapshot = replace(
        original.snapshot,
        session_memberships=tuple(memberships),
        universe_policy_id=scope["deployment_scope_fingerprint"],
    )
    ref = publish_daily_bar_dataset_manifest(objects, snapshot)
    read_daily_bar_dataset(objects, ref)
    ResearchObservationsRepository(db.path).start(
        observation_id="scope-final",
        request_id="start",
        request_fingerprint="fixture",
        source_backtest_result_id=1,
        source={"source_selection": {"deployment_scope": scope}},
        code_binding={},
        policy={},
        universe=[],
    )
    AutomationRunRepository(db.path).upsert_automation_run_sync(
        {
            "run_id": "research-observation-automation:scope-final:latest:data",
            "run_type": "research_observation_data_preparation",
            "run_date": DAYS[-1].isoformat(),
            "status": "ready",
            "execution_mode": "fixture",
            "payload": {"dataset_id": ref.dataset_id},
        }
    )
    resolved = resolve_deployment_evaluation_dataset(db, **args)
    assert resolved["status"] == "ready", resolved
    assert resolved["dataset_id"] == ref.dataset_id
    assert resolved["dataset_snapshot"]["immutable_dataset_id"] == ref.dataset_id
    assert resolved["dataset_snapshot"]["point_in_time_verified"] is False
    late = replace(
        memberships[-1], decision_at=datetime(2026, 9, 21, 1, 30, tzinfo=timezone.utc)
    )
    bad = replace(snapshot, cutoff=NOW, session_memberships=(*memberships[:-1], late))
    bad_ref = publish_daily_bar_dataset_manifest(objects, bad)
    AutomationRunRepository(db.path).upsert_automation_run_sync(
        {
            "run_id": "research-observation-automation:scope-final:latest:data",
            "run_type": "research_observation_data_preparation",
            "run_date": DAYS[-1].isoformat(),
            "status": "ready",
            "execution_mode": "fixture",
            "payload": {"dataset_id": bad_ref.dataset_id},
        }
    )
    assert resolve_deployment_evaluation_dataset(db, **args)["status"] == "waiting"


@pytest.mark.parametrize(
    "case",
    [
        "short_prefix",
        "wrong_scope",
        "future_cutoff",
        "late_start",
        "matching_corrupt_lineage",
    ],
)
def test_final_dataset_manifest_is_only_a_rejection_prefilter(
    tmp_path, monkeypatch, case
):
    from server.persistence.automation_runs import AutomationRunRepository
    from server.persistence.research_observations import ResearchObservationsRepository
    from server.services.market.market_universe_truth import market_deployment_scope
    from server.services.research.datasets import resolve_deployment_evaluation_dataset

    objects, original = _composed(tmp_path)
    db = _db(tmp_path, trading_days=(*DAYS, date(2026, 9, 21)))
    scope = market_deployment_scope(
        MarketUniversePolicy(minimum_master_member_count=1, minimum_history_rows=2)
    )
    snapshot = replace(
        original.snapshot, universe_policy_id=scope["deployment_scope_fingerprint"]
    )
    if case == "short_prefix":
        snapshot = replace(
            snapshot,
            end_date=DAYS[0],
            instruments=(STOCK,),
            partitions=snapshot.partitions[:1],
            session_memberships=snapshot.session_memberships[:1],
        )
    elif case == "wrong_scope":
        snapshot = replace(snapshot, universe_policy_id="fixture.other.scope")
    elif case == "future_cutoff":
        snapshot = replace(snapshot, cutoff=NOW + timedelta(seconds=1))
    elif case == "late_start":
        snapshot = replace(
            snapshot,
            start_date=DAYS[-1],
            partitions=snapshot.partitions[1:],
            session_memberships=snapshot.session_memberships[1:],
        )
    ref = publish_daily_bar_dataset_manifest(objects, snapshot)
    ResearchObservationsRepository(db.path).start(
        observation_id="scope-prefilter",
        request_id="start",
        request_fingerprint="fixture",
        source_backtest_result_id=1,
        source={"source_selection": {"deployment_scope": scope}},
        code_binding={},
        policy={},
        universe=[],
    )
    AutomationRunRepository(db.path).upsert_automation_run_sync(
        {
            "run_id": "research-observation-automation:scope-prefilter:latest:data",
            "run_type": "research_observation_data_preparation",
            "run_date": DAYS[-1].isoformat(),
            "status": "ready",
            "execution_mode": "fixture",
            "payload": {"dataset_id": ref.dataset_id},
        }
    )
    args = dict(
        source_result_id=1,
        scope=scope,
        start_date=DAYS[0].isoformat(),
        end_date=DAYS[-1].isoformat(),
        cutoff=NOW,
    )
    if case == "matching_corrupt_lineage":
        # A qualifying manifest cannot stand in for the original raw objects.
        path = objects._path_for(snapshot.partitions[0].revision_id)
        path.chmod(0o644)
        path.write_bytes(b"corrupt original revision")
        with pytest.raises(DatasetReaderIntegrityError, match="partition_unreadable"):
            resolve_deployment_evaluation_dataset(db, **args)
    else:

        def forbidden_cold_read(*_args, **_kwargs):
            raise AssertionError(
                "irrelevant prefixes must be rejected before full market reads"
            )

        monkeypatch.setattr(
            "server.services.research.datasets.read_daily_bar_dataset",
            forbidden_cold_read,
        )
        result = resolve_deployment_evaluation_dataset(db, **args)
        assert result == {
            "status": "waiting",
            "last_blocker": {"code": "deployment_final_inputs_pending"},
        }


def test_dated_scope_has_a_bounded_longer_range_without_changing_legacy(
    tmp_path, monkeypatch
):
    db = _db(tmp_path)
    membership = DailyBarDatasetMembership(DAYS[-1], (STOCK,), NOW)
    request = DailyBarRequest((STOCK,), DAYS[-1] - timedelta(days=700), DAYS[-1])
    monkeypatch.setattr(
        "server.services.research.datasets.verified_dataset_dates",
        lambda *_args: (DAYS[-1],),
    )
    with pytest.raises(ResearchDatasetError, match="range_exceeds_366_days"):
        publish_verified_interval_dataset(
            tmp_path / "research", request, db=db, job_ids=()
        )
    with pytest.raises(ResearchDatasetError, match="job_coverage_invalid"):
        publish_verified_interval_dataset(
            tmp_path / "research",
            request,
            db=db,
            job_ids=(),
            session_memberships=(membership,),
            universe_policy_id="fixture.scope",
        )
    too_long = DailyBarRequest((STOCK,), DAYS[-1] - timedelta(days=3653), DAYS[-1])
    with pytest.raises(ResearchDatasetError, match="range_exceeds_ten_years"):
        publish_verified_interval_dataset(
            tmp_path / "research",
            too_long,
            db=db,
            job_ids=(),
            session_memberships=(membership,),
            universe_policy_id="fixture.scope",
        )
    monkeypatch.setattr(
        "server.services.research.datasets.verified_dataset_dates",
        lambda *_args: tuple(DAYS[-1] - timedelta(days=index) for index in range(2001)),
    )
    with pytest.raises(ResearchDatasetError, match="session_budget_exceeded"):
        publish_verified_interval_dataset(
            tmp_path / "research",
            request,
            db=db,
            job_ids=(),
            session_memberships=(membership,),
            universe_policy_id="fixture.scope",
        )


def test_seed_waits_for_real_jobs_then_binds_only_current_observed_membership(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from data.source_policy import FREE_CN_RESEARCH_V1
    from domain.research_targets import FORMULA_PORTFOLIO_POLICY_ID
    from server.services.market.market_universe_truth import market_deployment_scope

    db = _db(tmp_path)
    market_store = DataStore(tmp_path / "market")
    market_store.save_market_universe_snapshot(
        trade_date=DAYS[-1].isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([STOCK.symbol, SECOND.symbol]),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
        source_metadata=[
            {"symbol": symbol, "display_name": "普通股"}
            for symbol in (STOCK.symbol, SECOND.symbol)
        ],
    )
    policy = MarketUniversePolicy(minimum_master_member_count=2, minimum_history_rows=2)
    source = {
        "instruments": [{"symbol": STOCK.symbol, "instrument_type": "stock"}],
        "minimum_bars": 2,
        "source_selection": {
            "deployment_scope": market_deployment_scope(policy),
            "portfolio_policy_id": FORMULA_PORTFOLIO_POLICY_ID,
        },
    }
    config = SimpleNamespace(
        market_data_verification_source_policy=FREE_CN_RESEARCH_V1.policy_id
    )
    pending = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market_store
    )
    assert pending["status"] == "waiting"
    assert len(pending["job_ids"]) == 1
    root = tmp_path / "research"
    from server.services.market.verified_daily_market_jobs import (
        VERIFIED_DAILY_MARKET_JOB,
    )
    from tests.server.test_verified_daily_market_range import _service

    service, _, _ = _service(tmp_path, monkeypatch)
    jobs = SQLiteJobStore(db.path)
    from server.persistence.market_daily_call_budget import BUDGET_DEFERRED_CODE

    deferred = jobs.claim(VERIFIED_DAILY_MARKET_JOB, "budget-fixture", now=NOW)
    jobs.fail(deferred.lease, now=NOW, error=BUDGET_DEFERRED_CODE, retry_seconds=0)
    waiting = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market_store
    )
    assert waiting["status"] == "waiting"
    assert waiting["last_blocker"] == {
        "code": BUDGET_DEFERRED_CODE,
        "available_at": jobs.get(pending["job_ids"][0]).available_at,
    }
    claimed = jobs.claim(VERIFIED_DAILY_MARKET_JOB, "range-fixture", now=NOW)
    publication = service.run(claimed.payload, checked_at=NOW)
    jobs.finish(claimed.lease, now=NOW, result_ref=publication.result_ref)
    ready = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market_store
    )
    assert ready["status"] == "ready", ready
    store = ContentAddressedObjectStore(root / "objects")
    from data.dataset.model import DatasetRef

    result = read_daily_bar_dataset(
        store, DatasetRef(store.resolve_ref(ready["dataset_id"]))
    )
    assert result.snapshot.session_memberships[0].decision_at is None
    assert result.snapshot.session_memberships[-1].decision_at == NOW
    assert result.snapshot.session_memberships[-1].source_observation_ids
    assert result.snapshot.instruments_for_session(DAYS[-1]) == (STOCK, SECOND)
    assert (
        ensure_forward_seed_for_source(
            db, config, source=source, now=NOW, data_store=market_store
        )["dataset_id"]
        == ready["dataset_id"]
    )


def _source_prefix_seed(tmp_path, *, suffix_receipts=True, current_day=None):
    from types import SimpleNamespace

    import pandas as pd

    from data.source_policy import FREE_CN_RESEARCH_V1
    from server.services.market.market_universe_truth import market_deployment_scope
    from tests.server.test_verified_daily_market_range import DAYS as THREE_DAYS

    objects, original = _composed(tmp_path)
    current_day = current_day or THREE_DAYS[-1]
    days = tuple(day for day in THREE_DAYS if day <= current_day)
    db = _db(tmp_path, trading_days=days)
    market = DataStore(tmp_path / "market")
    third = InstrumentKey("600002", InstrumentType.STOCK)
    current = (STOCK, SECOND, third) if current_day > DAYS[-1] else (STOCK, SECOND)
    market.save_market_universe_snapshot(
        trade_date=current_day.isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([key.symbol for key in current]),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
        source_metadata=[
            {"symbol": key.symbol, "display_name": "普通股"} for key in current
        ],
    )
    if suffix_receipts:
        market.ingest_market_daily_batch(
            trade_date=current_day.isoformat(),
            provider_name="fixture",
            bars=pd.DataFrame(
                [
                    {
                        "symbol": key.symbol,
                        "timestamp": pd.Timestamp(current_day),
                        "open": 10.0,
                        "high": 10.1,
                        "low": 9.9,
                        "close": 10.0,
                        "volume": 1_000_000,
                        "amount": 10_000_000,
                    }
                    for key in current
                ]
            ),
        )
    scope = market_deployment_scope(
        MarketUniversePolicy(minimum_master_member_count=2, minimum_history_rows=2)
    )
    snapshot = replace(
        original.snapshot, universe_policy_id=scope["deployment_scope_fingerprint"]
    )
    ref = publish_daily_bar_dataset_manifest(objects, snapshot)
    source = {
        "immutable_dataset_id": ref.dataset_id,
        "start_date": DAYS[0].isoformat(),
        "minimum_bars": 2,
        "instruments": [
            {"symbol": key.symbol, "instrument_type": key.instrument_type.value}
            for key in snapshot.instruments
        ],
        "source_selection": {"deployment_scope": scope},
    }
    config = SimpleNamespace(
        market_data_verification_source_policy=FREE_CN_RESEARCH_V1.policy_id
    )
    return db, market, config, source, objects, snapshot, current


def test_source_prefix_reuses_cas_without_historical_receipts_and_preserves_new_ipo(
    tmp_path,
):
    from data.dataset.model import DatasetRef
    from server.persistence.automation_runs import AutomationRunRepository
    from server.services.market.verified_daily_market_data import (
        VerifiedDailyMarketJobRequest,
    )
    from server.services.market.verified_daily_market_jobs import (
        VERIFIED_DAILY_MARKET_JOB,
    )

    db, market, config, source, objects, prefix, current = _source_prefix_seed(tmp_path)
    assert (
        market.list_market_daily_ingestion_receipts(
            start_date=DAYS[0].isoformat(), end_date=DAYS[-1].isoformat()
        )
        == []
    )
    assert market.get_market_universe_snapshot(trade_date=DAYS[0].isoformat()) is None
    jobs = SQLiteJobStore(db.path)
    original_jobs = jobs.list_recent(VERIFIED_DAILY_MARKET_JOB)
    pending = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market
    )
    assert pending["status"] == "waiting", pending
    assert len(pending["job_ids"]) == 1
    job = jobs.get(pending["job_ids"][0])
    request = VerifiedDailyMarketJobRequest.from_payload(job.payload)
    assert request.expected_sessions() == (date(2026, 9, 21),)
    assert request.instruments == current
    assert len(jobs.list_recent(VERIFIED_DAILY_MARKET_JOB)) == len(original_jobs) + 1
    repository = AutomationRunRepository(db.path)
    origin = repository.list_automation_runs_sync(run_type="forward_seed_preparation")[
        0
    ]
    assert origin["status"] == "claimed" and origin["source_ref"] is None
    assert (
        json.loads(origin["payload_json"])["planning_prefix_dataset_id"]
        == source["immutable_dataset_id"]
    )
    suffix_ref = _verified_day(
        tmp_path / "research", date(2026, 9, 21), instruments=current
    )
    claimed = jobs.claim(
        VERIFIED_DAILY_MARKET_JOB, "fixture", now=NOW, job_id=job.job_id
    )
    jobs.finish(claimed.lease, now=NOW, result_ref=f"dataset:{suffix_ref.dataset_id}")
    ready = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market
    )
    assert ready["status"] == "ready", ready
    result = read_daily_bar_dataset(
        objects, DatasetRef(objects.resolve_ref(ready["dataset_id"]))
    ).snapshot
    assert result.partitions[: len(prefix.partitions)] == prefix.partitions
    assert result.session_memberships[: len(prefix.session_memberships)] == (
        prefix.session_memberships
    )
    assert result.instruments == current
    assert result.session_memberships[-1].instruments == current
    assert result.session_memberships[-1].decision_at == NOW
    # Completed origins use their independently verified published prefix.
    again = ensure_forward_seed_for_source(
        db,
        config,
        source={**source, "immutable_dataset_id": "sha256:" + "f" * 64},
        now=NOW,
        data_store=market,
    )
    assert again["status"] == "ready" and again["dataset_id"] == ready["dataset_id"]
    # A separate, strictly verified exact-through seed remains the first choice.
    custom_ref = publish_daily_bar_dataset_manifest(
        objects,
        replace(
            prefix,
            resolver_policy_id="karkinos.dataset.gen7.explicit_history_recovery.v2:"
            + "a" * 64,
        ),
    )
    discovered = ensure_forward_seed_for_source(
        db,
        config,
        source={
            **source,
            "minimum_bars": 3,
            "immutable_dataset_id": custom_ref.dataset_id,
        },
        now=NOW,
        data_store=market,
    )
    assert discovered == {
        "status": "ready",
        "dataset_id": ready["dataset_id"],
        "job_ids": [],
        "last_blocker": None,
    }


@pytest.mark.parametrize(
    "failure", ["custom", "policy", "scope", "cutoff", "unreadable", "proof"]
)
def test_source_prefix_failure_never_enqueues_or_completes_origin(tmp_path, failure):
    from server.persistence.automation_runs import AutomationRunRepository
    from server.services.market.verified_daily_market_jobs import (
        VERIFIED_DAILY_MARKET_JOB,
    )

    db, market, config, source, objects, snapshot, _ = _source_prefix_seed(tmp_path)
    if failure in {"custom", "policy"}:
        snapshot = replace(
            snapshot,
            resolver_policy_id=(
                "karkinos.dataset.gen7.explicit_history_recovery.v2:" + "a" * 64
                if failure == "custom"
                else "karkinos.dataset.pit.verified.daily.v1:other_policy"
            ),
        )
        code = "forward_seed_source_prefix_policy_unsupported"
    elif failure == "scope":
        snapshot = replace(snapshot, universe_policy_id="other_scope")
        code = "forward_seed_source_prefix_mismatch"
    elif failure == "cutoff":
        snapshot = replace(snapshot, cutoff=NOW + timedelta(days=1))
        code = "forward_seed_source_prefix_mismatch"
    else:
        code = "forward_seed_source_prefix_unreadable"
    source["immutable_dataset_id"] = (
        "sha256:" + "f" * 64
        if failure == "unreadable"
        else publish_daily_bar_dataset_manifest(objects, snapshot).dataset_id
    )
    if failure == "proof":
        path = objects._path_for(snapshot.partitions[0].materialization_id)
        path.chmod(0o644)
        path.write_bytes(b"corrupt fixture")
    jobs = SQLiteJobStore(db.path)
    before = jobs.list_recent(VERIFIED_DAILY_MARKET_JOB)
    result = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market
    )
    assert result == {
        "status": "blocked",
        "job_ids": [],
        "last_blocker": {"code": code},
    }
    assert jobs.list_recent(VERIFIED_DAILY_MARKET_JOB) == before
    assert all(
        row["source_ref"] is None and row["status"] == "claimed"
        for row in AutomationRunRepository(db.path).list_automation_runs_sync(
            run_type="forward_seed_preparation"
        )
    )


@pytest.mark.parametrize("legacy", [False, True])
def test_source_without_verified_dated_prefix_keeps_existing_warmup(tmp_path, legacy):
    from server.persistence.automation_runs import AutomationRunRepository
    from server.services.market.verified_daily_market_data import (
        VerifiedDailyMarketJobRequest,
    )

    db, market, config, source, objects, snapshot, _ = _source_prefix_seed(
        tmp_path, suffix_receipts=False
    )
    if legacy:
        snapshot = replace(
            snapshot,
            resolver_policy_id="karkinos.dataset.pit.strict.v1",
            partitions=tuple(
                replace(part, verification_id=None) for part in snapshot.partitions
            ),
        )
        source["immutable_dataset_id"] = publish_daily_bar_dataset_manifest(
            objects, snapshot
        ).dataset_id
    else:
        source.pop("immutable_dataset_id")
    result = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market
    )
    assert result["status"] == "waiting", result
    assert len(result["job_ids"]) == 1
    request = VerifiedDailyMarketJobRequest.from_payload(
        SQLiteJobStore(db.path).get(result["job_ids"][0]).payload
    )
    assert request.is_range and request.expected_sessions() == (
        *DAYS,
        date(2026, 9, 21),
    )
    origin = AutomationRunRepository(db.path).list_automation_runs_sync(
        run_type="forward_seed_preparation"
    )[0]
    assert "planning_prefix_dataset_id" not in json.loads(origin["payload_json"])


@pytest.mark.parametrize("old_pending", [False, True])
def test_pending_source_prefix_cannot_change_cas_or_rewrite_older_recipe(
    tmp_path, old_pending
):
    from server.persistence.automation_runs import AutomationRunRepository
    from server.services.market.verified_daily_market_jobs import (
        VERIFIED_DAILY_MARKET_JOB,
    )

    db, market, config, source, objects, snapshot, _ = _source_prefix_seed(
        tmp_path, suffix_receipts=not old_pending
    )
    first_source = dict(source)
    if old_pending:
        first_source.pop("immutable_dataset_id")
    pending = ensure_forward_seed_for_source(
        db, config, source=first_source, now=NOW, data_store=market
    )
    assert pending["status"] == "waiting", pending
    repository = AutomationRunRepository(db.path)
    before = repository.list_automation_runs_sync(run_type="forward_seed_preparation")
    jobs = SQLiteJobStore(db.path)
    before_jobs = jobs.list_recent(VERIFIED_DAILY_MARKET_JOB)
    if not old_pending:
        source["immutable_dataset_id"] = publish_daily_bar_dataset_manifest(
            objects, replace(snapshot, cutoff=snapshot.cutoff + timedelta(seconds=1))
        ).dataset_id
    result = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market
    )
    assert result == {
        "status": "blocked",
        "job_ids": [],
        "last_blocker": {"code": "forward_seed_pending_prefix_mismatch"},
    }
    assert (
        repository.list_automation_runs_sync(run_type="forward_seed_preparation")
        == before
    )
    assert jobs.list_recent(VERIFIED_DAILY_MARKET_JOB) == before_jobs


def test_pending_source_prefix_keeps_fixed_window_and_master_when_latest_advances(
    tmp_path,
):
    from server.persistence.automation_runs import AutomationRunRepository

    db, market, config, source, _, _, _ = _source_prefix_seed(tmp_path)
    pending = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market
    )
    assert pending["status"] == "waiting", pending
    repository = AutomationRunRepository(db.path)
    before = repository.list_automation_runs_sync(run_type="forward_seed_preparation")
    next_day = date(2026, 9, 22)
    db = _db(tmp_path, trading_days=(*DAYS, date(2026, 9, 21), next_day))
    current = (*source["instruments"], {"symbol": "600003", "instrument_type": "stock"})
    market.save_market_universe_snapshot(
        trade_date=next_day.isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([item["symbol"] for item in current]),
        capture_started_at=NOW + timedelta(days=1, seconds=-1),
        capture_completed_at=NOW + timedelta(days=1),
        source_metadata=[
            {"symbol": item["symbol"], "display_name": "普通股"} for item in current
        ],
    )
    resumed = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW + timedelta(days=1), data_store=market
    )
    assert resumed["job_ids"] == pending["job_ids"]
    assert resumed["status"] == "waiting", resumed
    assert (
        repository.list_automation_runs_sync(run_type="forward_seed_preparation")
        == before
    )


@pytest.mark.parametrize("mode", ["missing", "master_only", "custom"])
def test_current_source_prefix_requires_supported_policy_and_complete_decision_proof(
    tmp_path, mode
):
    from data.dataset.catalog import DatasetCatalog
    from server.persistence.automation_runs import AutomationRunRepository
    from server.services.market.market_universe_truth import (
        require_complete_market_universe_snapshot,
    )
    from server.services.market.verified_daily_market_jobs import (
        VERIFIED_DAILY_MARKET_JOB,
    )

    db, market, config, source, objects, snapshot, _ = _source_prefix_seed(
        tmp_path, current_day=DAYS[-1]
    )
    if mode != "missing":
        master = require_complete_market_universe_snapshot(
            market.get_market_universe_snapshot(
                trade_date=DAYS[-1].isoformat(), as_of=NOW
            ),
            policy=MarketUniversePolicy.from_dict(
                source["source_selection"]["deployment_scope"]["universe_policy"]
            ),
            expected_trade_date=DAYS[-1].isoformat(),
            available_as_of=NOW,
        )
        identity = bind_stock_master_observation(objects, master)
        snapshot = replace(
            snapshot,
            cutoff=NOW,
            resolver_policy_id=(
                "karkinos.dataset.gen7.explicit_history_recovery.v2:" + "a" * 64
                if mode == "custom"
                else snapshot.resolver_policy_id
            ),
            session_memberships=(
                snapshot.session_memberships[0],
                replace(
                    snapshot.session_memberships[-1],
                    available_at=NOW,
                    source_observation_ids=(identity,),
                    decision_at=NOW if mode == "custom" else None,
                ),
            ),
        )
        ref = publish_daily_bar_dataset_manifest(objects, snapshot)
        source["immutable_dataset_id"] = ref.dataset_id
        DatasetCatalog(tmp_path / "research").register(objects, ref)
    jobs = SQLiteJobStore(db.path)
    before = jobs.list_recent(VERIFIED_DAILY_MARKET_JOB)
    result = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market
    )
    assert result == {
        "status": "blocked",
        "job_ids": [],
        "last_blocker": {
            "code": "forward_seed_source_prefix_policy_unsupported"
            if mode == "custom"
            else "forward_seed_source_prefix_current_membership_unverified"
        },
    }
    assert jobs.list_recent(VERIFIED_DAILY_MARKET_JOB) == before
    assert (
        AutomationRunRepository(db.path).list_automation_runs_sync(
            run_type="forward_seed_preparation"
        )[0]["source_ref"]
        is None
    )


@pytest.mark.parametrize("declared_window", [False, True])
def test_pending_seed_keeps_fixed_range_across_latest_session_then_appends_only_new_day(
    tmp_path, monkeypatch, declared_window
):
    from types import SimpleNamespace

    from data.dataset.model import DatasetRef
    from data.source_policy import FREE_CN_RESEARCH_V1
    from domain.research_targets import FORMULA_PORTFOLIO_POLICY_ID
    from server.services.market.market_universe_truth import market_deployment_scope
    from server.services.market.verified_daily_market_data import (
        VerifiedDailyMarketJobRequest,
    )
    from server.services.market.verified_daily_market_jobs import (
        VERIFIED_DAILY_MARKET_JOB,
    )
    from tests.server.test_verified_daily_market_range import DAYS as THREE_DAYS
    from tests.server.test_verified_daily_market_range import _service

    db = _db(tmp_path, trading_days=THREE_DAYS)
    market = DataStore(tmp_path / "market")
    members = tuple(
        InstrumentKey(str(600000 + index), InstrumentType.STOCK) for index in range(41)
    )
    current = [datetime(2026, 9, 18, 8, 5, tzinfo=timezone.utc)]

    def master(day):
        market.save_market_universe_snapshot(
            trade_date=day.isoformat(),
            provider_name="fixture",
            members=normalize_a_share_members([key.symbol for key in members]),
            capture_started_at=current[0] - timedelta(seconds=1),
            capture_completed_at=current[0],
            source_metadata=[
                {"symbol": key.symbol, "display_name": "普通股"} for key in members
            ],
        )

    master(THREE_DAYS[1])
    source = {
        "instruments": [
            {"symbol": key.symbol, "instrument_type": "stock"} for key in members
        ],
        "minimum_bars": 2,
        **({"start_date": "2026-01-01"} if declared_window else {}),
        "source_selection": {
            "deployment_scope": market_deployment_scope(
                MarketUniversePolicy(
                    minimum_master_member_count=41,
                    minimum_history_rows=2,
                )
            ),
            "portfolio_policy_id": FORMULA_PORTFOLIO_POLICY_ID,
        },
    }
    config = SimpleNamespace(
        market_data_verification_source_policy=FREE_CN_RESEARCH_V1.policy_id
    )
    service, primary, comparison = _service(tmp_path, monkeypatch)
    for provider in (primary, comparison):
        fetch = provider.fetch_daily_bars
        monkeypatch.setattr(
            provider,
            "fetch_daily_bars",
            lambda request, fetch=fetch: replace(
                fetch(request),
                started_at=current[0] - timedelta(seconds=1),
                completed_at=current[0],
            ),
        )
    jobs = SQLiteJobStore(db.path)

    def finish(job_id):
        claim = jobs.claim(
            VERIFIED_DAILY_MARKET_JOB, "resume-fixture", now=current[0], job_id=job_id
        )
        publication = service.run(claim.payload, checked_at=current[0])
        jobs.finish(claim.lease, now=current[0], result_ref=publication.result_ref)

    first = ensure_forward_seed_for_source(
        db, config, source=source, now=current[0], data_store=market
    )
    assert first["status"] == "waiting" and len(first["job_ids"]) == 2
    finish(first["job_ids"][0])
    first_ref = jobs.get(first["job_ids"][0]).result_ref
    current[0] = datetime(2026, 9, 21, 8, 5, tzinfo=timezone.utc)
    master(THREE_DAYS[-1])
    resumed = ensure_forward_seed_for_source(
        db, config, source=source, now=current[0], data_store=market
    )
    assert resumed["job_ids"] == first["job_ids"]
    assert jobs.get(first["job_ids"][0]).result_ref == first_ref
    finish(first["job_ids"][1])
    append = ensure_forward_seed_for_source(
        db, config, source=source, now=current[0], data_store=market
    )
    assert append["status"] == "waiting", append
    assert len(append["job_ids"]) == 1, append
    planned = VerifiedDailyMarketJobRequest.from_payload(
        jobs.get(append["job_ids"][0]).payload
    )
    assert not planned.is_range and planned.trade_date == THREE_DAYS[-1]
    assert planned.instruments == members
    finish(append["job_ids"][0])
    ready = ensure_forward_seed_for_source(
        db, config, source=source, now=current[0], data_store=market
    )
    assert ready["status"] == "ready", ready
    objects = ContentAddressedObjectStore(tmp_path / "research" / "objects")
    snapshot = read_daily_bar_dataset(
        objects, DatasetRef(objects.resolve_ref(ready["dataset_id"]))
    ).snapshot
    assert snapshot.start_date == THREE_DAYS[0] and snapshot.end_date == THREE_DAYS[-1]
    assert [row.decision_at for row in snapshot.session_memberships] == [
        None,
        None,
        current[0],
    ]
    assert snapshot.session_memberships[-1].source_observation_ids
    assert len(primary.calls) == len(comparison.calls) == 3
    assert (
        ensure_forward_seed_for_source(
            db,
            config,
            source={**source, "source_result_id": 999},
            now=current[0],
            data_store=market,
        )["dataset_id"]
        == ready["dataset_id"]
    )


def test_explicit_pending_origin_inherits_stable_start_without_rewriting_old_recipe(
    tmp_path,
):
    from types import SimpleNamespace

    import pandas as pd

    from data.research_market_data import research_market_binding
    from data.source_policy import FREE_CN_RESEARCH_V1
    from domain.research_targets import FORMULA_PORTFOLIO_POLICY_ID
    from server.persistence.automation_runs import AutomationRunRepository
    from server.services.market.market_universe_truth import market_deployment_scope
    from server.services.research.datasets import (
        forward_seed_origin_id,
        read_forward_seed_origin,
        revise_pending_forward_seed_origin,
    )
    from tests.data.test_research_market_data import _batch

    objects, _ = _composed(tmp_path)
    db = _db(tmp_path)
    market = DataStore(tmp_path)
    receipts = []
    for day, members in ((DAYS[0], (SECOND,)), (DAYS[1], (STOCK, SECOND))):
        frame = pd.concat(
            [_batch(day).assign(symbol=key.symbol) for key in members],
            ignore_index=True,
        )
        # This fixture exercises a missing earlier bar, not a price revision.
        if STOCK in members:
            frame.loc[
                frame["symbol"] == STOCK.symbol, ["open", "high", "low", "close"]
            ] = [10.48, 10.58, 10.38, 10.48]
        receipts.append(
            market.ingest_market_daily_batch(
                trade_date=day.isoformat(), provider_name="fixture", bars=frame
            )
        )
    master = market.save_market_universe_snapshot(
        trade_date=DAYS[-1].isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([STOCK.symbol, SECOND.symbol]),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
        source_metadata=[
            {"symbol": key.symbol, "display_name": "普通股"} for key in (STOCK, SECOND)
        ],
    )
    scope = market_deployment_scope(
        MarketUniversePolicy(minimum_master_member_count=2, minimum_history_rows=2)
    )
    config = SimpleNamespace(
        market_data_verification_source_policy=FREE_CN_RESEARCH_V1.policy_id
    )
    old_id = forward_seed_origin_id(scope, 2, FREE_CN_RESEARCH_V1.policy_id)
    recipe = {
        "schema_version": "karkinos.forward_seed_origin.v1",
        "deployment_scope_fingerprint": scope["deployment_scope_fingerprint"],
        "minimum_bars": 2,
        "verification_source_policy_id": FREE_CN_RESEARCH_V1.policy_id,
        "start_date": DAYS[0].isoformat(),
        "end_date": DAYS[-1].isoformat(),
        "master_observation_id": bind_stock_master_observation(objects, master),
        "warmup_instruments": [
            {"symbol": key.symbol, "instrument_type": "stock"}
            for key in (STOCK, SECOND)
        ],
        "market_data_binding": research_market_binding(receipts),
    }
    repository = AutomationRunRepository(db.path)
    prior = repository.claim_automation_run_once_sync(
        run_id=old_id,
        run_type="forward_seed_preparation",
        run_date=NOW.date().isoformat(),
        claimed_at=NOW.isoformat(),
        execution_mode="paper_shadow",
        payload=recipe,
    )["run"]
    source = {
        "instruments": recipe["warmup_instruments"],
        "minimum_bars": 2,
        "source_selection": {
            "deployment_scope": scope,
            "portfolio_policy_id": FORMULA_PORTFOLIO_POLICY_ID,
        },
    }
    pending = ensure_forward_seed_for_source(
        db, config, source=source, now=NOW, data_store=market
    )
    assert pending["status"] == "waiting", pending
    old_job = SQLiteJobStore(db.path).get(pending["job_ids"][0])
    revised = revise_pending_forward_seed_origin(
        db,
        config,
        origin_id=old_id,
        scope=scope,
        now=NOW,
        data_store=market,
        declared_start_date="2026-01-01",
    )
    canonical_id = forward_seed_origin_id(
        scope, 2, FREE_CN_RESEARCH_V1.policy_id, start_date="2026-01-01"
    )
    assert read_forward_seed_origin(db, canonical_id)["run_id"] == revised["run_id"]
    assert read_forward_seed_origin(db, old_id)["run_id"] == revised["run_id"]
    assert (
        repository.get_automation_run_sync(old_id)["payload_json"]
        == prior["payload_json"]
    )
    new_recipe = json.loads(revised["payload_json"])
    for key in ("start_date", "end_date", "master_observation_id", "minimum_bars"):
        assert new_recipe[key] == recipe[key]
    assert new_recipe["market_data_binding"]["verified_dataset_supplements"][0][
        "session_memberships"
    ] == [{"trade_date": DAYS[0].isoformat(), "symbols": [STOCK.symbol]}]
    inherited_source = {**source, "start_date": "2026-01-01"}
    inherited = ensure_forward_seed_for_source(
        db, config, source=inherited_source, now=NOW, data_store=market
    )
    assert inherited["status"] == "waiting", inherited
    assert len(inherited["job_ids"]) == 1
    assert SQLiteJobStore(db.path).get(old_job.job_id) == old_job
    assert (
        inherited["job_ids"] != pending["job_ids"]
    )  # Only the repaired shard changes.
    assert (
        ensure_forward_seed_for_source(
            db, config, source=inherited_source, now=NOW, data_store=market
        )["job_ids"]
        == inherited["job_ids"]
    )
    assert (
        revise_pending_forward_seed_origin(
            db,
            config,
            origin_id=old_id,
            scope=scope,
            now=NOW,
            data_store=market,
            declared_start_date="2026-01-01",
        )["run_id"]
        == revised["run_id"]
    )


@pytest.mark.parametrize("warmup,forward", [(2001, 0), (2000, 1), (1941, 60)])
def test_seed_blocks_session_budget_before_any_job_is_queued(
    tmp_path, monkeypatch, warmup, forward
):
    from types import SimpleNamespace

    from server.services.market.market_universe_truth import market_deployment_scope

    def forbidden_queue(*_args, **_kwargs):
        raise AssertionError("resource rejection must precede queueing")

    monkeypatch.setattr(
        "server.services.market.verified_daily_market_jobs.enqueue_verified_daily_market_jobs_for_range",
        forbidden_queue,
    )
    source = {
        "minimum_bars": warmup,
        "forward_minimum_observations": forward,
        "source_selection": {
            "deployment_scope": market_deployment_scope(
                MarketUniversePolicy(minimum_master_member_count=1)
            )
        },
    }
    result = ensure_forward_seed_for_source(
        _db(tmp_path), SimpleNamespace(), source=source, now=NOW
    )
    assert result == {
        "status": "blocked",
        "job_ids": [],
        "last_blocker": {
            "code": "forward_seed_session_budget_exceeded",
            "warmup_sessions": warmup,
            "minimum_forward_sessions": forward,
            "limit": 2000,
        },
    }


def test_seed_blocks_instrument_budget_before_any_job_is_queued(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from server.services.market.market_universe_truth import market_deployment_scope

    market = DataStore(tmp_path / "market")
    market.save_market_universe_snapshot(
        trade_date=DAYS[-1].isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([STOCK.symbol]),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
        source_metadata=[{"symbol": STOCK.symbol, "display_name": "普通股"}],
    )

    def forbidden_queue(*_args, **_kwargs):
        raise AssertionError("resource rejection must precede queueing")

    monkeypatch.setattr(
        "server.services.market.verified_daily_market_jobs.enqueue_verified_daily_market_jobs_for_range",
        forbidden_queue,
    )
    source = {
        "minimum_bars": 2,
        "instruments": [
            {"symbol": str(600000 + index), "instrument_type": "stock"}
            for index in range(10_001)
        ],
        "source_selection": {
            "deployment_scope": market_deployment_scope(
                MarketUniversePolicy(
                    minimum_master_member_count=1, minimum_history_rows=2
                )
            )
        },
    }
    result = ensure_forward_seed_for_source(
        _db(tmp_path), SimpleNamespace(), source=source, now=NOW, data_store=market
    )
    assert result["status"] == "blocked"
    assert result["job_ids"] == []
    assert result["last_blocker"] == {
        "code": "forward_seed_instrument_budget_exceeded",
        "instruments": 10_001,
        "limit": 10_000,
    }


def test_seed_warmup_uses_actual_receipt_rows_without_inventing_ipo_history(tmp_path):
    from types import SimpleNamespace

    import pandas as pd

    from data.source_policy import FREE_CN_RESEARCH_V1
    from domain.research_targets import FORMULA_PORTFOLIO_POLICY_ID
    from server.services.market.market_universe_truth import market_deployment_scope

    db = _db(tmp_path)
    market = DataStore(tmp_path / "market")
    market.save_market_universe_snapshot(
        trade_date=DAYS[-1].isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([STOCK.symbol, SECOND.symbol]),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
        source_metadata=[
            {"symbol": key.symbol, "display_name": "普通股"} for key in (STOCK, SECOND)
        ],
    )
    for day, instruments in ((DAYS[0], (STOCK,)), (DAYS[-1], (STOCK, SECOND))):
        market.ingest_market_daily_batch(
            trade_date=day.isoformat(),
            provider_name="fixture",
            bars=pd.DataFrame(
                [
                    {
                        "symbol": key.symbol,
                        "timestamp": pd.Timestamp(day),
                        "open": 10.0,
                        "high": 10.1,
                        "low": 9.9,
                        "close": 10.0,
                        "volume": 1000000,
                        "amount": 10000000,
                    }
                    for key in instruments
                ]
            ),
        )
    policy = MarketUniversePolicy(minimum_master_member_count=2, minimum_history_rows=2)
    result = ensure_forward_seed_for_source(
        db,
        SimpleNamespace(
            market_data_verification_source_policy=FREE_CN_RESEARCH_V1.policy_id
        ),
        source={
            "instruments": [{"symbol": STOCK.symbol, "instrument_type": "stock"}],
            "minimum_bars": 2,
            "source_selection": {
                "deployment_scope": market_deployment_scope(policy),
                "portfolio_policy_id": FORMULA_PORTFOLIO_POLICY_ID,
            },
        },
        now=NOW,
        data_store=market,
    )
    assert result["status"] == "waiting", result
    jobs = [SQLiteJobStore(db.path).get(job_id) for job_id in result["job_ids"]]
    from server.services.market.verified_daily_market_data import (
        VerifiedDailyMarketJobRequest,
    )

    assert len(jobs) == 1
    request = VerifiedDailyMarketJobRequest.from_payload(jobs[0].payload)
    assert [
        (
            day.isoformat(),
            [key.symbol for key in request.instruments_for_session(day)],
        )
        for day in request.expected_sessions()
    ] == [
        (DAYS[0].isoformat(), [STOCK.symbol]),
        (DAYS[-1].isoformat(), [STOCK.symbol, SECOND.symbol]),
    ]


def test_seed_warmup_preserves_a_real_nontrading_gap_and_symbol_order(tmp_path):
    from types import SimpleNamespace

    import pandas as pd

    from data.source_policy import FREE_CN_RESEARCH_V1
    from server.services.market.market_universe_truth import market_deployment_scope
    from server.services.market.verified_daily_market_data import (
        VerifiedDailyMarketJobRequest,
    )

    days = (DAYS[0] - timedelta(days=1), *DAYS)
    db = _db(tmp_path, trading_days=days)
    market = DataStore(tmp_path / "market")
    market.save_market_universe_snapshot(
        trade_date=days[-1].isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([SECOND.symbol, STOCK.symbol]),
        capture_started_at=NOW - timedelta(seconds=1),
        capture_completed_at=NOW,
        source_metadata=[
            {"symbol": key.symbol, "display_name": "普通股"} for key in (SECOND, STOCK)
        ],
    )
    expected = ((STOCK,), (SECOND,), (STOCK, SECOND))
    for day, instruments in zip(days, expected, strict=True):
        market.ingest_market_daily_batch(
            trade_date=day.isoformat(),
            provider_name="fixture",
            bars=pd.DataFrame(
                [
                    {
                        "symbol": key.symbol,
                        "timestamp": pd.Timestamp(day),
                        "open": 10.0,
                        "high": 10.1,
                        "low": 9.9,
                        "close": 10.0,
                        "volume": 1_000_000,
                        "amount": 10_000_000,
                    }
                    for key in reversed(instruments)
                ]
            ),
        )
    policy = MarketUniversePolicy(minimum_master_member_count=2, minimum_history_rows=3)
    result = ensure_forward_seed_for_source(
        db,
        SimpleNamespace(
            market_data_verification_source_policy=FREE_CN_RESEARCH_V1.policy_id
        ),
        source={
            "instruments": [
                {"symbol": key.symbol, "instrument_type": "stock"}
                for key in (SECOND, STOCK)
            ],
            "minimum_bars": 3,
            "source_selection": {"deployment_scope": market_deployment_scope(policy)},
        },
        now=NOW,
        data_store=market,
    )
    assert result["status"] == "waiting", result
    jobs = SQLiteJobStore(db.path)
    requests = [
        VerifiedDailyMarketJobRequest.from_payload(jobs.get(job_id).payload)
        for job_id in result["job_ids"]
    ]
    assert len(requests) == 1
    assert tuple(requests[0].instruments_for_session(day) for day in days) == expected


def test_dynamic_membership_adds_current_master_and_keeps_only_held_exits(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from data.dataset.model import DatasetRef
    from domain.research_targets import FORMULA_PORTFOLIO_POLICY_ID
    from server.services.market.market_universe_truth import market_deployment_scope
    from server.services.research import (
        research_observation_data_preparation as preparation,
    )
    from tests.server.test_verified_interval_dataset import _calendar

    objects, result = _composed(tmp_path)
    day = DAYS[-1] + timedelta(days=3)
    now = datetime.combine(day, datetime.min.time(), tzinfo=timezone.utc) + timedelta(
        hours=8, minutes=10
    )
    third = InstrumentKey("600002", InstrumentType.STOCK)
    market_store = DataStore(tmp_path / "market")
    market_store.save_market_universe_snapshot(
        trade_date=day.isoformat(),
        provider_name="fixture",
        members=normalize_a_share_members([SECOND.symbol, third.symbol]),
        capture_started_at=now - timedelta(minutes=2),
        capture_completed_at=now - timedelta(minutes=1),
        source_metadata=[
            {"symbol": symbol, "display_name": "普通股"}
            for symbol in (SECOND.symbol, third.symbol)
        ],
    )
    policy = MarketUniversePolicy(minimum_master_member_count=2, minimum_history_rows=2)
    source = {
        "source_selection": {
            "deployment_scope": market_deployment_scope(policy),
            "portfolio_policy_id": FORMULA_PORTFOLIO_POLICY_ID,
        }
    }
    service = SimpleNamespace(
        db=_db(tmp_path),
        objects=objects,
        clock=lambda: now,
        _calendar=lambda *_: [
            _calendar(
                trading_days=(
                    *DAYS,
                    day,
                    day + timedelta(days=1),
                    day + timedelta(days=2),
                )
            )
        ],
    )
    monkeypatch.setattr(
        preparation,
        "ResearchPaperBooksRepository",
        lambda *_args, **_kwargs: SimpleNamespace(
            get=lambda _: {"state": {"positions": {STOCK.symbol: {"quantity": "100"}}}}
        ),
    )
    memberships = preparation._dynamic_memberships(
        service,
        {"id": "fixture", "source": source},
        result.snapshot,
        (SimpleNamespace(trade_date=day.isoformat()),),
        now,
        market_store,
    )
    assert memberships[0].instruments == (SECOND, third)
    assert memberships[0].maintenance_instruments == (STOCK,)
    assert memberships[0].available_at == now - timedelta(minutes=1)
    assert memberships[0].decision_at == now
    assert objects.resolve_ref(memberships[0].source_observation_ids[0])
    with pytest.raises(ValueError, match="membership_observation_unavailable"):
        preparation._dynamic_memberships(
            service,
            {"id": "fixture", "source": source},
            result.snapshot,
            (SimpleNamespace(trade_date=(day + timedelta(days=1)).isoformat()),),
            now + timedelta(days=1),
            market_store,
        )
