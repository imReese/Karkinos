"""供项目运行时使用的持久研究数据：准备、发现及离线读取。

复用已有的对象存储、Dataset Catalog 和行情投影；不再创建另一套行情库。
每个成功交易日先发布检查点，中途失败不会丢掉已完成的采集。研究只绑定
最终发布的数据集，检查点不是隐式的回测输入。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
import tempfile
from dataclasses import replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from threading import Lock
from typing import Any
from zoneinfo import ZoneInfo

from core.types import InstrumentKey, InstrumentType
from data.dataset.catalog import DatasetCatalog, DatasetCatalogError
from data.dataset.manifest import (
    DatasetManifestError,
    DatasetManifestIntegrityError,
    publish_daily_bar_dataset_manifest,
    read_daily_bar_dataset_manifest,
)
from data.dataset.model import (
    DailyBarDatasetMembership,
    DailyBarDatasetSnapshot,
    DatasetRef,
)
from data.dataset.reader import (
    DatasetReaderError,
    DatasetReaderIntegrityError,
    read_daily_bar_dataset,
    read_dataset_corporate_action_evidence,
)
from data.dataset.resolver import (
    DailyBarResolutionCandidate,
    resolve_daily_bar_dataset,
)
from data.market.capture import ProviderCaptureIntegrityError, read_provider_capture
from data.market.contracts import DailyBarProvider, DailyBarRequest
from data.market.ingestion import ingest_daily_bars
from data.market.quality import (
    RESEARCH_STRICT_DAILY,
    MarketQualityStatus,
    evaluate_daily_bar_revision,
)
from data.market.reported_activity import TushareEastmoneyActivity
from data.market.revision import (
    MarketRevisionIntegrityError,
    MarketRevisionRef,
    read_market_revision,
    read_market_revision_materialization,
)
from data.market.serving import MarketServingStore
from data.market.verification_evidence import (
    MarketVerificationStatus,
    market_verification_read_scope,
    read_market_verification_evidence,
)
from data.providers.tdx import TdxRuntimeSettings, prepare_tdx_runtime
from data.storage.objects import (
    ContentAddressedObjectStore,
    ObjectIntegrityError,
    ObjectNotFoundError,
    ObjectStoreError,
)
from server.persistence.jobs import SQLiteJobStore
from server.services.market.calendar import validate_verified_market_calendar
from server.services.market.verified_daily_market_data import (
    VerifiedDailyMarketDataRequestError,
    VerifiedDailyMarketJobRequest,
    is_verified_daily_resolver_policy,
    verified_daily_resolver_policy_id,
)
from server.services.market.verified_daily_market_jobs import (
    MAX_VERIFIED_DAILY_JOB_INSTRUMENTS,
    VERIFIED_DAILY_MARKET_JOB,
)
from server.services.research.dataset_policy import (
    EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID as _EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID,
)
from server.services.research.dataset_policy import (
    LEGACY_TDX_RESOLVER_POLICY as _POLICY,
)
from server.services.research.dataset_policy import (
    ResearchDatasetError,
    require_supported_snapshot,
)

logger = logging.getLogger(__name__)

_CACHE_INTEGRITY_ERRORS = (
    DatasetManifestIntegrityError,
    DatasetReaderIntegrityError,
    MarketRevisionIntegrityError,
    ProviderCaptureIntegrityError,
    ObjectIntegrityError,
    ObjectNotFoundError,
)


def dataset_summary(root: Path, ref: DatasetRef) -> dict[str, Any]:
    store = ContentAddressedObjectStore(root / "objects")
    snapshot = read_daily_bar_dataset_manifest(store, ref)
    require_supported_snapshot(snapshot)
    corporate_actions = read_dataset_corporate_action_evidence(
        store, snapshot, include_capture_freshness=True
    )
    return {
        "dataset_id": ref.dataset_id,
        "start_date": snapshot.start_date.isoformat(),
        "end_date": snapshot.end_date.isoformat(),
        "cutoff": snapshot.cutoff.isoformat(),
        "instruments": [
            {"symbol": item.symbol, "instrument_type": item.instrument_type.value}
            for item in snapshot.instruments
        ],
        "partition_count": snapshot.partition_count,
        "session_count": len({part.partition_date for part in snapshot.partitions}),
        "price_basis": "unadjusted",
        "point_in_time_verified": False,
        "cross_source_verified": snapshot.verification_bound,
        **(
            {"corporate_action_evidence": corporate_actions}
            if corporate_actions
            else {}
        ),
    }


def _candidate_from_checkpoint(
    store: ContentAddressedObjectStore,
    ref: DatasetRef,
    instruments: tuple[InstrumentKey, ...],
) -> DailyBarResolutionCandidate | None:
    snapshot = read_daily_bar_dataset_manifest(store, ref)
    if snapshot.instruments != instruments or len(snapshot.partitions) != 1:
        return None
    require_supported_snapshot(snapshot)
    read_daily_bar_dataset(store, ref)
    partition = snapshot.partitions[0]
    revision = read_market_revision(
        store, MarketRevisionRef(store.resolve_ref(partition.revision_id))
    )
    materialization = read_market_revision_materialization(
        store, store.resolve_ref(partition.materialization_id)
    )
    quality = evaluate_daily_bar_revision(
        store,
        revision=revision,
        materialization=materialization,
        policy=RESEARCH_STRICT_DAILY,
        expected_instruments=instruments,
    )
    if quality.status is not MarketQualityStatus.PASS:
        raise DatasetReaderIntegrityError("dataset_checkpoint_invalid")
    return DailyBarResolutionCandidate(revision, materialization, quality)


def prepare_daily_dataset(
    root: Path,
    *,
    request: DailyBarRequest,
    dates: tuple[date, ...],
    provider: DailyBarProvider,
    refresh: bool = False,
) -> DatasetRef:
    """逐日保存，再固定整个区间；缺失交易日不能悄悄当作休市。"""
    if not dates or dates != tuple(sorted(set(dates))):
        raise ResearchDatasetError("dataset_calendar_invalid")
    if any(day < request.start_date or day > request.end_date for day in dates):
        raise ResearchDatasetError("dataset_calendar_out_of_range")
    root = root.resolve()
    store = ContentAddressedObjectStore(root / "objects")
    checkpoints = DatasetCatalog(root / "checkpoints")
    serving = MarketServingStore(root)
    candidates = []
    for day in dates:
        cached = []
        if not refresh and checkpoints.path.exists():
            for entry in checkpoints.list_daily_bar_datasets(
                start_date=day, end_date=day, resolver_policy_id=_POLICY.policy_id
            ):
                try:
                    candidate = _candidate_from_checkpoint(
                        store, entry.ref, request.instruments
                    )
                except _CACHE_INTEGRITY_ERRORS as exc:
                    logger.warning(
                        "Skipping unreadable dataset checkpoint dataset=%s error=%s",
                        entry.ref.dataset_id,
                        type(exc).__name__,
                    )
                    continue
                if candidate is not None:
                    cached.append(candidate)
        if cached:
            for candidate in cached:
                serving.apply_daily_bar_revision(
                    store,
                    revision=candidate.revision,
                    materialization=candidate.materialization,
                )
            candidates.extend(cached)
            continue
        result = ingest_daily_bars(
            provider,
            store,
            request=DailyBarRequest(request.instruments, day, day),
            quality_policy=RESEARCH_STRICT_DAILY,
            normalizer_version="karkinos.market.normalize.v1",
        )
        if result.quality.status is not MarketQualityStatus.PASS:
            raise ResearchDatasetError(f"dataset_quality_blocked:{day.isoformat()}")
        candidate = DailyBarResolutionCandidate(
            result.revision, result.materialization, result.quality
        )
        daily = resolve_daily_bar_dataset(
            store,
            candidates=(candidate,),
            start_date=day,
            end_date=day,
            cutoff=result.capture.completed_at,
            instruments=request.instruments,
            expected_partition_dates=(day,),
            policy=_POLICY,
        )
        checkpoints.register(store, publish_daily_bar_dataset_manifest(store, daily))
        serving.apply_daily_bar_revision(
            store, revision=result.revision, materialization=result.materialization
        )
        candidates.append(candidate)

    # 使用已选采集的时间边界，不用每次运行的墙上时间制造新的 Dataset ID。
    cutoff = max(
        read_provider_capture(store, item.materialization.capture_ref).completed_at
        for item in candidates
    )
    snapshot = resolve_daily_bar_dataset(
        store,
        candidates=tuple(candidates),
        start_date=request.start_date,
        end_date=request.end_date,
        cutoff=cutoff,
        instruments=request.instruments,
        expected_partition_dates=dates,
        policy=_POLICY,
    )
    ref = publish_daily_bar_dataset_manifest(store, snapshot)
    read_daily_bar_dataset(store, ref)
    DatasetCatalog(root).register(store, ref)
    return ref


class ResearchDatasetService:
    """一个应用实例持有的服务；TDX SDK 的全局单例只进入子进程。"""

    def __init__(self, root: Path, settings: TdxRuntimeSettings) -> None:
        self.root = root.resolve()
        self._settings = settings
        self._lock = Lock()

    def status(self) -> dict[str, Any]:
        catalog = DatasetCatalog(self.root)
        entries = (
            catalog.list_daily_bar_datasets(limit=100) if catalog.path.exists() else ()
        )
        datasets = []
        unreadable_dataset_count = 0
        for entry in entries:
            try:
                datasets.append(dataset_summary(self.root, entry.ref))
            except (
                DatasetManifestError,
                DatasetReaderError,
                ResearchDatasetError,
                OSError,
            ):
                unreadable_dataset_count += 1
        return {
            "tdx_configured": self._settings.configured,
            "storage_path": str(self.root),
            "busy": self._lock.locked(),
            "datasets": datasets,
            "unreadable_dataset_count": unreadable_dataset_count,
        }

    def collect_corporate_actions(
        self, dataset_id: str, *, config: Any = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Explicitly observe corporate actions and publish a new immutable binding."""
        from data.market.corporate_actions import read_corporate_action_observation
        from data.providers.tushare_corporate_actions import (
            collect_tushare_dividend_observation,
        )

        if not self._lock.acquire(blocking=False):
            raise ResearchDatasetError("dataset_preparation_busy")
        try:
            store = ContentAddressedObjectStore(self.root / "objects")
            try:
                original_ref = DatasetRef(store.resolve_ref(dataset_id))
                original = read_daily_bar_dataset(store, original_ref).snapshot
                require_supported_snapshot(original)
            except Exception:
                raise ResearchDatasetError(
                    "dataset_corporate_actions_dataset_unreadable"
                ) from None
            if any(
                item.instrument_type is not InstrumentType.STOCK
                for item in original.instruments
            ):
                raise ResearchDatasetError("dataset_corporate_actions_stock_only")
            if original.corporate_action_observation_ids and not refresh:
                return {**dataset_summary(self.root, original_ref), "reused": True}
            token = str(getattr(config, "tushare_token", "") or "").strip()
            if not token:
                raise ResearchDatasetError("tushare_token_missing")
            observation_ids, cutoff = [], original.cutoff
            try:
                for instrument in original.instruments:
                    ref = collect_tushare_dividend_observation(
                        store, instrument=instrument, token=token
                    )
                    observation = read_corporate_action_observation(store, ref)
                    cutoff = max(
                        cutoff, datetime.fromisoformat(observation["available_at"])
                    )
                    observation_ids.append(ref.object_id)
                snapshot = replace(
                    original,
                    cutoff=cutoff,
                    corporate_action_observation_ids=tuple(observation_ids),
                )
                dataset_ref = publish_daily_bar_dataset_manifest(store, snapshot)
                read_daily_bar_dataset(store, dataset_ref)
                DatasetCatalog(self.root).register(store, dataset_ref)
                return {**dataset_summary(self.root, dataset_ref), "reused": False}
            except Exception:
                # Never expose arbitrary SDK/credential-bearing exception messages.
                raise ResearchDatasetError(
                    "dataset_corporate_actions_collection_failed"
                ) from None
        finally:
            self._lock.release()

    def prepare(
        self,
        request: DailyBarRequest,
        *,
        db: Any,
        config: Any = None,
        refresh: bool = False,
    ) -> dict[str, Any]:
        if (
            not request.instruments
            or any(
                item.instrument_type not in {InstrumentType.STOCK, InstrumentType.ETF}
                for item in request.instruments
            )
            or len({item.symbol for item in request.instruments})
            != len(request.instruments)
        ):
            raise ResearchDatasetError("dataset_stock_or_etf_universe_required")
        if (request.end_date - request.start_date).days > 730:
            raise ResearchDatasetError("dataset_range_exceeds_two_years")
        close = datetime.combine(request.end_date, time(15), ZoneInfo("Asia/Shanghai"))
        if close > datetime.now(timezone.utc):
            raise ResearchDatasetError("dataset_session_not_closed")
        if not self._lock.acquire(blocking=False):
            raise ResearchDatasetError("dataset_preparation_busy")
        try:
            # 明确的“准备”动作默认复用已经发布的完整区间；刷新必须另行指定。
            catalog = DatasetCatalog(self.root)
            store = ContentAddressedObjectStore(self.root / "objects")
            if not refresh and catalog.path.exists():
                for entry in catalog.list_daily_bar_datasets(
                    start_date=request.start_date,
                    end_date=request.end_date,
                    resolver_policy_id=_POLICY.policy_id,
                ):
                    if (
                        entry.start_date != request.start_date
                        or entry.end_date != request.end_date
                    ):
                        continue
                    try:
                        snapshot = read_daily_bar_dataset_manifest(store, entry.ref)
                        if snapshot.instruments == request.instruments:
                            read_daily_bar_dataset(store, entry.ref)
                            return {
                                **dataset_summary(self.root, entry.ref),
                                "reused": True,
                            }
                    except _CACHE_INTEGRITY_ERRORS as exc:
                        logger.warning(
                            "Skipping unreadable cached dataset dataset=%s error=%s",
                            entry.ref.dataset_id,
                            type(exc).__name__,
                        )
            self._settings.require_credentials()
            dates = verified_dataset_dates(
                db, request.start_date, request.end_date, config
            )
            return self._prepare_in_child(request, dates, refresh)
        finally:
            self._lock.release()

    def _prepare_in_child(
        self,
        request: DailyBarRequest,
        dates: tuple[date, ...],
        refresh: bool,
    ) -> dict[str, Any]:
        with prepare_tdx_runtime(self._settings) as library:
            environment = {
                key: value
                for key, value in os.environ.items()
                if not key.startswith("KARKINOS_")
            }
            environment["TDX_AI_DATA_LIB"] = str(library)
            with tempfile.TemporaryDirectory(
                prefix="karkinos-dataset-call-"
            ) as temporary:
                report = Path(temporary) / "result.json"
                message = {
                    "root": str(self.root),
                    "report": str(report),
                    "request": request.to_capture_request(),
                    "dates": [day.isoformat() for day in dates],
                    "refresh": refresh,
                }
                try:
                    completed = subprocess.run(
                        [sys.executable, "-m", "server.workers.dataset_ingestion"],
                        input=json.dumps(message),
                        text=True,
                        env=environment,
                        cwd=Path(__file__).resolve().parents[3],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=900,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    raise ResearchDatasetError("dataset_preparation_timeout") from None
                try:
                    payload = json.loads(report.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    raise ResearchDatasetError("dataset_worker_failed") from None
                if not isinstance(payload, dict):
                    raise ResearchDatasetError("dataset_worker_failed")
                if completed.returncode or payload.get("status") != "ok":
                    # 不回显供应商异常或子进程传回的任意自由文本。
                    code = payload.get("error_code")
                    if code not in {
                        "dataset_provider_no_data",
                        "dataset_quality_or_checkpoint_invalid",
                    }:
                        code = "dataset_preparation_failed"
                    raise ResearchDatasetError(code)
                store = ContentAddressedObjectStore(self.root / "objects")
                ref = DatasetRef(store.resolve_ref(payload["dataset_id"]))
                read_daily_bar_dataset(
                    ContentAddressedObjectStore(self.root / "objects"), ref
                )
                return {**dataset_summary(self.root, ref), "reused": False}


def publish_verified_interval_dataset(
    root: Path,
    request: DailyBarRequest,
    *,
    db: Any,
    job_ids: tuple[str, ...],
    prefix_dataset_id: str | None = None,
    session_memberships: tuple[DailyBarDatasetMembership, ...] = (),
    universe_policy_id: str | None = None,
) -> dict[str, Any]:
    """Freeze verified-day jobs, optionally preserving an exact original prefix."""
    if (
        not request.instruments
        or any(
            item.instrument_type not in {InstrumentType.STOCK, InstrumentType.ETF}
            for item in request.instruments
        )
        or len({item.symbol for item in request.instruments})
        != len(request.instruments)
    ):
        raise ResearchDatasetError("verified_interval_stock_or_etf_universe_required")
    dated_scope = bool(session_memberships and universe_policy_id)
    if (request.end_date - request.start_date).days >= (3653 if dated_scope else 366):
        raise ResearchDatasetError(
            "verified_interval_range_exceeds_ten_years"
            if dated_scope
            else "verified_interval_range_exceeds_366_days"
        )
    close = datetime.combine(request.end_date, time(16), ZoneInfo("Asia/Shanghai"))
    if close > datetime.now(timezone.utc):
        raise ResearchDatasetError("verified_interval_session_not_closed")

    expected_dates = verified_dataset_dates(db, request.start_date, request.end_date)
    if dated_scope and len(expected_dates) > 2000:
        raise ResearchDatasetError("verified_interval_session_budget_exceeded")
    root = root.resolve()
    store = ContentAddressedObjectStore(root / "objects")
    prefix = None
    if prefix_dataset_id is not None:
        try:
            prefix = read_daily_bar_dataset(
                store, DatasetRef(store.resolve_ref(prefix_dataset_id))
            ).snapshot
        except (
            DatasetReaderError,
            DatasetManifestError,
            ObjectIntegrityError,
            ObjectNotFoundError,
            OSError,
            ValueError,
        ):
            raise ResearchDatasetError("verified_interval_prefix_unreadable") from None
        if (
            not prefix.verification_bound
            or not is_verified_daily_resolver_policy(prefix.resolver_policy_id)
            or (
                not prefix.session_memberships
                and prefix.instruments != request.instruments
            )
            or (
                prefix.session_memberships
                and not set(prefix.instruments) <= set(request.instruments)
            )
            or prefix.start_date != request.start_date
            or prefix.end_date > request.end_date
            or prefix.cutoff > datetime.now(timezone.utc)
        ):
            raise ResearchDatasetError("verified_interval_prefix_mismatch")
        prefix_dates = tuple(day for day in expected_dates if day <= prefix.end_date)
        if (
            tuple(sorted({part.partition_date for part in prefix.partitions}))
            != prefix_dates
        ):
            raise ResearchDatasetError("verified_interval_prefix_calendar_mismatch")
    job_dates = tuple(
        day for day in expected_dates if prefix is None or day > prefix.end_date
    )
    if (
        not isinstance(job_ids, tuple)
        or (bool(job_dates) and not job_ids)
        or any(not isinstance(job_id, str) for job_id in job_ids)
        or len(set(job_ids)) != len(job_ids)
    ):
        raise ResearchDatasetError("verified_interval_job_coverage_invalid")

    jobs = SQLiteJobStore(db.path)
    calendar_refs: dict[int, str] = {}
    selected: dict[date, list[DailyBarDatasetSnapshot]] = {}
    membership_by_date = {item.partition_date: item for item in session_memberships}
    if session_memberships and (
        len(membership_by_date) != len(session_memberships)
        or set(membership_by_date) != set(expected_dates)
        or not universe_policy_id
        or {
            key
            for item in session_memberships
            for key in (*item.instruments, *item.maintenance_instruments)
        }
        != set(request.instruments)
    ):
        raise ResearchDatasetError("verified_interval_membership_coverage_invalid")
    if prefix is not None and prefix.session_memberships:
        if (
            universe_policy_id is not None
            and universe_policy_id != prefix.universe_policy_id
        ):
            raise ResearchDatasetError("verified_interval_prefix_policy_mismatch")
        if (
            session_memberships
            and tuple(
                membership_by_date[item.partition_date]
                for item in prefix.session_memberships
            )
            != prefix.session_memberships
        ):
            raise ResearchDatasetError("verified_interval_prefix_membership_changed")
    policy_id: str | None = prefix.resolver_policy_id if prefix is not None else None
    schema_version: str | None = (
        prefix.market_schema_version if prefix is not None else None
    )

    for job_id in job_ids:
        try:
            job = jobs.get(job_id)
        except (OSError, TypeError, ValueError) as exc:
            raise ResearchDatasetError("verified_interval_job_unreadable") from exc
        if job is None or job.kind != VERIFIED_DAILY_MARKET_JOB:
            raise ResearchDatasetError("verified_interval_job_missing")
        if job.status != "succeeded":
            raise ResearchDatasetError("verified_interval_job_incomplete")
        try:
            planned = VerifiedDailyMarketJobRequest.from_payload(job.payload)
        except (TypeError, ValueError, VerifiedDailyMarketDataRequestError) as exc:
            raise ResearchDatasetError("verified_interval_job_payload_invalid") from exc
        if planned.is_range and planned.expected_sessions() != verified_dataset_dates(
            db, planned.range_start_date, planned.range_end_date
        ):
            raise ResearchDatasetError("verified_interval_job_calendar_mismatch")
        for planned_day in planned.expected_sessions():
            if planned_day.year not in calendar_refs:
                validation = validate_verified_market_calendar(
                    db.get_market_calendar_snapshot_sync(
                        exchange="SSE", year=planned_day.year
                    )
                )
                if not validation.verified or validation.evidence_ref is None:
                    raise ResearchDatasetError(
                        f"dataset_calendar_unavailable:{planned_day.year}"
                    )
                calendar_refs[planned_day.year] = validation.evidence_ref
            if calendar_refs[planned_day.year] not in planned.calendar_refs_for_session(
                planned_day
            ):
                raise ResearchDatasetError(
                    "verified_interval_calendar_evidence_mismatch"
                )
        daily_snapshots = _verified_job_daily_snapshots(store, job, planned)
        if not set(planned.expected_sessions()) <= set(job_dates):
            raise ResearchDatasetError("verified_interval_job_coverage_invalid")
        for day, daily in daily_snapshots.items():
            members = planned.instruments_for_session(day)
            expected_instruments = (
                (
                    *membership_by_date[day].instruments,
                    *membership_by_date[day].maintenance_instruments,
                )
                if session_memberships
                else request.instruments
            )
            already_supplied = {
                key
                for previous in selected.get(day, [])
                for key in previous.instruments
            }
            if not set(members) <= set(
                expected_instruments
            ) or already_supplied.intersection(members):
                raise ResearchDatasetError("verified_interval_instrument_mismatch")
            if day.year not in calendar_refs:
                validation = validate_verified_market_calendar(
                    db.get_market_calendar_snapshot_sync(exchange="SSE", year=day.year)
                )
                if not validation.verified or validation.evidence_ref is None:
                    raise ResearchDatasetError(
                        f"dataset_calendar_unavailable:{day.year}"
                    )
                calendar_refs[day.year] = validation.evidence_ref
            if calendar_refs[day.year] not in planned.calendar_refs_for_session(day):
                raise ResearchDatasetError(
                    "verified_interval_calendar_evidence_mismatch"
                )
            if policy_id is not None and policy_id != daily.resolver_policy_id:
                raise ResearchDatasetError("verified_interval_policy_mismatch")
            if (
                schema_version is not None
                and schema_version != daily.market_schema_version
            ):
                raise ResearchDatasetError("verified_interval_schema_mismatch")
            policy_id = daily.resolver_policy_id
            schema_version = daily.market_schema_version
            selected.setdefault(day, []).append(daily)

    if set(selected) != set(job_dates):
        raise ResearchDatasetError("verified_interval_job_coverage_invalid")
    for day in job_dates:
        expected_instruments = (
            (
                *membership_by_date[day].instruments,
                *membership_by_date[day].maintenance_instruments,
            )
            if session_memberships
            else request.instruments
        )
        if {key for daily in selected[day] for key in daily.instruments} != set(
            expected_instruments
        ):
            raise ResearchDatasetError(
                "verified_interval_instrument_coverage_incomplete"
            )
    ordered = tuple(daily for day in job_dates for daily in selected[day])
    assert policy_id is not None and schema_version is not None
    sharded = bool(
        session_memberships
        or (prefix is not None and prefix.session_memberships)
        or any(len(rows) > 1 for rows in selected.values())
    )
    memberships = session_memberships
    if sharded and not memberships:
        previous_memberships = ()
        if prefix is not None:
            previous_memberships = prefix.session_memberships or tuple(
                DailyBarDatasetMembership(day, prefix.instruments, prefix.cutoff)
                for day in sorted({part.partition_date for part in prefix.partitions})
            )
        memberships = previous_memberships + tuple(
            DailyBarDatasetMembership(
                day, request.instruments, max(item.cutoff for item in selected[day])
            )
            for day in job_dates
        )
    prefix_instruments = prefix.instruments if prefix is not None else ()
    prefix_partitions = tuple(
        replace(part, instruments=part.instruments or prefix_instruments)
        if sharded
        else part
        for part in (prefix.partitions if prefix else ())
    )
    snapshot = DailyBarDatasetSnapshot(
        start_date=request.start_date,
        end_date=request.end_date,
        cutoff=max(
            [item.cutoff for item in ordered]
            + ([prefix.cutoff] if prefix else [])
            + [item.decision_at or item.available_at for item in memberships]
        ),
        instruments=request.instruments,
        resolver_policy_id=policy_id,
        market_schema_version=schema_version,
        partitions=prefix_partitions
        + tuple(
            replace(item.partitions[0], instruments=item.instruments)
            if sharded
            else item.partitions[0]
            for item in ordered
        ),
        corporate_action_observation_ids=(
            prefix.corporate_action_observation_ids if prefix else ()
        ),
        session_memberships=memberships,
        universe_policy_id=(
            universe_policy_id
            or (prefix.universe_policy_id if prefix else None)
            or "karkinos.dataset.explicit_fixed_membership.v1"
        )
        if sharded
        else None,
    )
    ref = publish_daily_bar_dataset_manifest(store, snapshot)
    try:
        replayed = read_daily_bar_dataset(store, ref)
    except Exception:
        raise ResearchDatasetError("verified_interval_replay_failed") from None
    if replayed.snapshot != snapshot:
        raise ResearchDatasetError("verified_interval_replay_mismatch")
    DatasetCatalog(root).register(store, ref)
    return dataset_summary(root, ref)


def _verified_job_daily_snapshots(store, job, planned):
    result_ref = job.result_ref or ""
    if not result_ref.startswith("dataset:sha256:"):
        raise ResearchDatasetError("verified_interval_job_result_invalid")
    try:
        snapshot = read_daily_bar_dataset(
            store, DatasetRef(store.resolve_ref(result_ref.removeprefix("dataset:")))
        ).snapshot
        expected = {
            day: planned.instruments_for_session(day)
            for day in planned.expected_sessions()
            if planned.instruments_for_session(day)
        }
        partitions = {part.partition_date: part for part in snapshot.partitions}
        if (
            not snapshot.verification_bound
            or snapshot.resolver_policy_id
            != verified_daily_resolver_policy_id(planned.source_policy_id)
            or snapshot.instruments != planned.instruments
            or snapshot.start_date != min(expected)
            or snapshot.end_date != max(expected)
            or len(partitions) != len(snapshot.partitions)
            or set(partitions) != set(expected)
        ):
            raise ResearchDatasetError("verified_interval_daily_dataset_mismatch")
        rows = {}
        for day, members in expected.items():
            part = partitions[day]
            actual = snapshot.instruments_for_session(day)
            if actual != members or (part.instruments and part.instruments != members):
                raise ResearchDatasetError("verified_interval_daily_dataset_mismatch")
            verification = read_market_verification_evidence(
                store, store.resolve_ref(part.verification_id)
            )
            if verification.status is not MarketVerificationStatus.MATCHED:
                raise ResearchDatasetError("verified_interval_sources_not_matched")
            if verification.checked_at > snapshot.cutoff:
                raise ResearchDatasetError("verified_interval_daily_dataset_mismatch")
            rows[day] = replace(
                snapshot,
                start_date=day,
                end_date=day,
                instruments=members,
                partitions=(replace(part, instruments=()),),
                session_memberships=(),
                universe_policy_id=None,
            )
        return rows
    except ResearchDatasetError:
        raise
    except Exception:
        raise ResearchDatasetError(
            "verified_interval_daily_dataset_unreadable"
        ) from None


def _forward_seed_expected(
    market_store,
    config,
    *,
    dates,
    through,
    current,
    warmup_universe,
    now,
    pinned_binding=None,
    prefix=None,
    extension_masters=None,
):
    # Membership in the old warmup is explicit and exploratory. Only the
    # current session binds the actual observed master for a new decision.
    expected = {
        date.fromisoformat(item.trade_date): current
        if item.trade_date == through.isoformat()
        else warmup_universe
        for item in dates
    }
    if prefix is not None:
        for membership in prefix.session_memberships:
            expected[membership.partition_date] = membership.instruments
    extension_masters = extension_masters or {}
    for day, membership in extension_masters.items():
        expected[day] = membership.instruments
    uncovered = tuple(
        day
        for day in expected
        if (prefix is None or day > prefix.end_date) and day not in extension_masters
    )
    if not uncovered or (extension_masters and uncovered == (through,)):
        return expected, pinned_binding
    # Historical warmup is an explicit composition of rows that actually
    # exist in frozen receipts, not a claim that today's IPOs existed then.
    # The separate verified jobs still capture/reconcile the requested bars.
    market_binding = pinned_binding
    receipts = (
        []
        if market_binding
        else market_store.list_market_daily_ingestion_receipts(
            start_date=min(uncovered).isoformat(), end_date=through.isoformat()
        )
    )
    if market_binding or receipts:
        from data.research_market_data import (
            complete_research_market_binding,
            load_research_market_frames,
            research_market_binding,
            resolve_daily_bar_receipts,
        )

        if market_binding is None:
            receipts = resolve_daily_bar_receipts(
                data_store=market_store,
                start_date=min(uncovered).isoformat(),
                end_date=through.isoformat(),
                config=config,
            )
            market_binding, frames = complete_research_market_binding(
                market_store._root,
                binding=research_market_binding(receipts),
                symbols=[key.symbol for key in warmup_universe],
                start_date=min(uncovered).isoformat(),
                end_date=through.isoformat(),
                as_of=now,
            )
        else:
            frames = load_research_market_frames(
                market_store._root,
                binding=market_binding,
                symbols=[key.symbol for key in warmup_universe],
                start_date=min(uncovered).isoformat(),
                end_date=through.isoformat(),
            )
        observed_dates = {
            symbol: {value.date() for value in frame["timestamp"]}
            for symbol, frame in frames.items()
        }
        for day in uncovered:
            if day == through:
                continue
            observed = tuple(
                key
                for key in warmup_universe
                if day in observed_dates.get(key.symbol, ())
            )
            if not observed:
                raise ValueError("forward_seed_warmup_session_unavailable")
            expected[day] = observed
    return expected, market_binding


def _source_forward_seed_planning_prefix(
    objects, *, source, scope, dates, through, now
):
    """Read a declared dated recipe; this alone never verifies its source proof."""
    identity = source.get("immutable_dataset_id")
    if identity is None:
        return None, None
    try:
        if not isinstance(identity, str) or not identity:
            raise ValueError
        ref = DatasetRef(objects.resolve_ref(identity))
        snapshot = read_daily_bar_dataset_manifest(objects, ref)
    except (
        DatasetManifestError,
        ObjectIntegrityError,
        ObjectNotFoundError,
        OSError,
        TypeError,
        ValueError,
    ):
        raise ResearchDatasetError("forward_seed_source_prefix_unreadable") from None
    # A legacy research source still needs the existing verified warmup path.
    if not snapshot.verification_bound or not snapshot.session_memberships:
        return None, None
    original = tuple(
        sorted(
            (
                InstrumentKey.from_values(row["symbol"], row["instrument_type"])
                for row in source["instruments"]
            ),
            key=lambda key: (key.instrument_type.value, key.symbol),
        )
    )
    verified_union = (
        snapshot.resolver_policy_id == _EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID
    )
    if verified_union:
        require_supported_snapshot(snapshot)
    if (
        (
            snapshot.universe_policy_id != scope["deployment_scope_fingerprint"]
            and not verified_union
        )
        or (
            verified_union
            and (
                snapshot.start_date.isoformat() != source.get("start_date")
                or snapshot.end_date.isoformat() != source.get("end_date")
            )
        )
        or snapshot.instruments != original
        or snapshot.start_date != date.fromisoformat(dates[0].trade_date)
        or snapshot.end_date > through
        or snapshot.cutoff > now
    ):
        raise ResearchDatasetError("forward_seed_source_prefix_mismatch")
    prefix_dates = tuple(
        date.fromisoformat(item.trade_date)
        for item in dates
        if date.fromisoformat(item.trade_date) <= snapshot.end_date
    )
    if (
        tuple(item.partition_date for item in snapshot.session_memberships)
        != prefix_dates
        or tuple(sorted({item.partition_date for item in snapshot.partitions}))
        != prefix_dates
    ):
        raise ResearchDatasetError("forward_seed_source_prefix_calendar_mismatch")
    return snapshot, ref.dataset_id


def _historical_seed_halts(objects, job, *, latest, now):
    """Recover dated nontrading facts from the exact failed price request."""
    from data.market.quality import MarketQualityDiagnosticKind
    from data.market.quality_evidence import read_market_quality_evidence
    from data.providers.baostock import read_baostock_historical_status

    if (
        job is None
        or job.kind != VERIFIED_DAILY_MARKET_JOB
        or job.status != "failed"
        or job.error != "verified_daily_market_quality_blocked"
        or not (job.failure_evidence_ref or "").startswith("quality:sha256:")
    ):
        return None
    report = read_market_quality_evidence(
        objects, objects.resolve_ref(job.failure_evidence_ref.removeprefix("quality:"))
    ).report
    if (
        report.policy_id != RESEARCH_STRICT_DAILY.policy_id
        or report.status is not MarketQualityStatus.BLOCKED
        or not report.diagnostics
        or any(
            item.kind is not MarketQualityDiagnosticKind.MISSING_INSTRUMENT
            for item in report.diagnostics
        )
    ):
        return None
    materialization = read_market_revision_materialization(
        objects, objects.resolve_ref(report.materialization_id)
    )
    revision = read_market_revision(objects, materialization.revision_ref)
    day = revision.partition_date
    if revision.provider != "baostock" or day >= latest:
        return None
    planned = VerifiedDailyMarketJobRequest.from_payload(job.payload)
    capture, request, states = read_baostock_historical_status(
        objects, materialization.capture_ref
    )
    members = set(planned.instruments_for_session(day))
    missing = {item.instrument for item in report.diagnostics}
    if (
        report.revision_id != revision.ref.revision_id
        or not capture.completed_at <= report.checked_at <= now
        or request
        != DailyBarRequest(
            planned.instruments,
            planned.range_start_date or planned.trade_date,
            planned.range_end_date or planned.trade_date,
        )
        or not missing <= members
        or report.expected_instrument_count != len(members)
        or report.observed_instrument_count != len(members - missing)
        or any(states.get(day, {}).get(key) != "0" for key in missing)
    ):
        return None
    halted = {
        observed_day: {key for key, state in daily.items() if state == "0"}
        for observed_day, daily in states.items()
        if observed_day < latest and observed_day in planned.expected_sessions()
    }
    return capture, halted


def _historical_seed_memberships(
    db,
    objects,
    job_ids,
    expected,
    master,
    identity,
    latest,
    now,
    *,
    prefix=None,
    market_store=None,
    market_binding=None,
    extension_masters=None,
):
    """Keep the master universe and bind exact status captures to historical days."""
    from data.market.quality_evidence import MarketQualityEvidenceError
    from data.providers.baostock import BaoStockDailyBarError
    from data.providers.eastmoney import read_official_stock_master_captures
    from data.research_market_data import load_research_market_frames

    halted = {}
    captures = {}
    store = SQLiteJobStore(db.path)
    for job_id in job_ids:
        try:
            evidence = _historical_seed_halts(
                objects, store.get(job_id), latest=latest, now=now
            )
        except (
            BaoStockDailyBarError,
            MarketQualityEvidenceError,
            MarketRevisionIntegrityError,
            ProviderCaptureIntegrityError,
            ObjectStoreError,
            OSError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            raise ResearchDatasetError("forward_seed_status_evidence_invalid") from exc
        if evidence is None:
            continue
        capture, dated_halts = evidence
        for day, keys in dated_halts.items():
            if not keys:
                continue
            if day not in expected or (prefix is not None and day <= prefix.end_date):
                raise ResearchDatasetError("forward_seed_halt_scope_mismatch")
            halted.setdefault(day, set()).update(keys)
            captures.setdefault(day, {})[capture.capture_id] = capture.completed_at
    if not halted:
        return {}
    activities = {}
    traded = set()
    if market_binding:
        frames = load_research_market_frames(
            market_store._root,
            binding=market_binding,
            symbols=sorted({key.symbol for keys in halted.values() for key in keys}),
            start_date=min(expected).isoformat(),
            end_date=max(expected).isoformat(),
        )
        traded = {
            (row.timestamp.date(), symbol)
            for symbol, frame in frames.items()
            for row in frame.itertuples()
            if row.volume > 0 or row.amount > 0
        }
    memberships = {}
    for day, keys in halted.items():
        prior = (extension_masters or {}).get(day)
        master_id = prior.source_observation_ids[0] if prior else identity
        dated_master = (
            json.loads(objects.read_bytes_by_id(master_id)) if prior else master
        )
        if master_id not in activities:
            activity = {}
            if dated_master.get("source_capture_ids"):
                read_official_stock_master_captures(
                    objects,
                    dated_master["source_capture_ids"],
                    trade_date=dated_master["trade_date"],
                    dated_activity=activity,
                )
            activities[master_id] = activity
        activity = activities[master_id]
        if any(
            activity.get(day, {}).get(key) == "1" or (day, key.symbol) in traded
            for key in keys
        ):
            raise ResearchDatasetError("forward_seed_halt_status_conflict")
        members = tuple(key for key in expected[day] if key not in keys)
        if not members:
            raise ResearchDatasetError("forward_seed_no_traded_members")
        refs = captures[day]
        memberships[day] = DailyBarDatasetMembership(
            day,
            members,
            max(datetime.fromisoformat(dated_master["available_at"]), *refs.values()),
            tuple(sorted((master_id, *refs))),
        )
    declared = {key for members in expected.values() for key in members}
    covered = set(prefix.instruments) if prefix is not None else set()
    for day, members in expected.items():
        covered.update(memberships[day].instruments if day in memberships else members)
    if not declared <= covered:
        raise ResearchDatasetError("forward_seed_halt_declared_universe_incomplete")
    return memberships


def _publish_forward_seed(
    db,
    root,
    objects,
    *,
    jobs,
    expected,
    master,
    identity,
    prefix,
    through,
    latest_through,
    now,
    scope,
    prefix_dataset_id=None,
    historical_memberships=None,
):
    job_snapshots = []
    for job in jobs:
        if not job.result_ref or not job.result_ref.startswith("dataset:sha256:"):
            raise ResearchDatasetError("verified_interval_job_result_invalid")
        job_snapshots.append(
            (
                VerifiedDailyMarketJobRequest.from_payload(job.payload),
                read_daily_bar_dataset(
                    objects,
                    DatasetRef(
                        objects.resolve_ref(job.result_ref.removeprefix("dataset:"))
                    ),
                ).snapshot,
            )
        )
    memberships = list(prefix.session_memberships) if prefix is not None else []
    for day, members in expected.items():
        if prefix is not None and day <= prefix.end_date:
            continue
        if historical_memberships and day in historical_memberships:
            memberships.append(historical_memberships[day])
            continue
        available = max(
            snapshot.cutoff
            for planned, snapshot in job_snapshots
            if planned.instruments_for_session(day)
        )
        memberships.append(
            DailyBarDatasetMembership(
                day,
                members,
                datetime.fromisoformat(master["available_at"])
                if day == through
                else available,
                (identity,) if day == through else (),
                now if day == through and through == latest_through else None,
            )
        )
    all_instruments = tuple(
        sorted(
            {key for members in expected.values() for key in members}
            | (set(prefix.instruments) if prefix is not None else set()),
            key=lambda key: (key.instrument_type.value, key.symbol),
        )
    )
    if (
        prefix is not None
        and prefix.resolver_policy_id == _EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID
    ):
        suffix_memberships = tuple(
            item
            if item.source_observation_ids
            else replace(
                item,
                source_observation_ids=(identity,),
                available_at=datetime.fromisoformat(master["available_at"]),
            )
            for item in memberships
            if item.partition_date > prefix.end_date
        )
        suffix_instruments = tuple(
            sorted(
                {key for item in suffix_memberships for key in item.instruments},
                key=lambda key: (key.instrument_type.value, key.symbol),
            )
        )
        if not suffix_memberships:
            raise ResearchDatasetError("forward_seed_union_suffix_required")
        suffix_summary = publish_verified_interval_dataset(
            root,
            DailyBarRequest(
                suffix_instruments, suffix_memberships[0].partition_date, through
            ),
            db=db,
            job_ids=tuple(job.job_id for job in jobs),
            session_memberships=suffix_memberships,
            universe_policy_id=scope["deployment_scope_fingerprint"],
        )
        suffix = read_daily_bar_dataset(
            objects, DatasetRef(objects.resolve_ref(suffix_summary["dataset_id"]))
        ).snapshot
        composed = replace(
            prefix,
            end_date=through,
            cutoff=max(prefix.cutoff, suffix.cutoff),
            instruments=all_instruments,
            partitions=prefix.partitions + suffix.partitions,
            session_memberships=prefix.session_memberships + suffix.session_memberships,
            universe_policy_id=scope["deployment_scope_fingerprint"],
        )
        require_supported_snapshot(composed)
        ref = publish_daily_bar_dataset_manifest(objects, composed)
        restored = read_daily_bar_dataset(objects, ref)
        if restored.snapshot != composed:
            raise ResearchDatasetError("forward_seed_union_replay_mismatch")
        DatasetCatalog(root).register(objects, ref)
        return dataset_summary(root, ref)
    summary = publish_verified_interval_dataset(
        root,
        DailyBarRequest(all_instruments, min(expected), through),
        db=db,
        job_ids=tuple(job.job_id for job in jobs),
        session_memberships=tuple(memberships),
        universe_policy_id=scope["deployment_scope_fingerprint"],
        prefix_dataset_id=prefix_dataset_id,
    )
    return summary


def _existing_forward_seed(
    db,
    config,
    objects,
    catalog,
    *,
    dates,
    through,
    latest_through,
    expected,
    scope,
    now,
    forward_sessions,
):
    from data.market.schema import DAILY_BAR_SCHEMA_VERSION
    from data.source_policy import verification_source_policy_for_config
    from server.services.research.research_observation_inputs import (
        ResearchObservationInputError,
        require_research_dataset_agreement,
    )

    resolver_policy = verified_daily_resolver_policy_id(
        verification_source_policy_for_config(config).policy_id
    )
    entries = (
        catalog.list_daily_bar_datasets(
            start_date=date.fromisoformat(dates[0].trade_date), end_date=through
        )
        if catalog.path.exists()
        else ()
    )
    for entry in entries:
        if (
            entry.start_date != date.fromisoformat(dates[0].trade_date)
            or entry.end_date != through
        ):
            continue
        candidate = read_daily_bar_dataset_manifest(objects, entry.ref)
        # Range transport jobs are not a full-scope seed. Reject their
        # declared scope cheaply; a matching seed still reopens all proof.
        if (
            candidate.universe_policy_id != scope["deployment_scope_fingerprint"]
            or candidate.resolver_policy_id
            not in {resolver_policy, _EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID}
            or candidate.market_schema_version != DAILY_BAR_SCHEMA_VERSION
        ):
            continue
        require_supported_snapshot(candidate)
        restored = read_daily_bar_dataset(objects, entry.ref)
        snapshot = restored.snapshot
        try:
            require_research_dataset_agreement(objects, snapshot)
        except ResearchObservationInputError:
            # A sibling that cannot prove source agreement is not a usable
            # seed. Skip it so preparation can still publish a fresh one
            # instead of aborting the whole forward-seed workflow.
            continue
        if (
            snapshot.universe_policy_id == scope["deployment_scope_fingerprint"]
            and snapshot.verification_bound
            and snapshot.cutoff <= now
            and all(
                snapshot.instruments_for_session(day) == members
                for day, members in expected.items()
            )
            and snapshot.session_memberships[-1].source_observation_ids
            and snapshot.session_memberships[-1].decision_at is not None
            and through == latest_through
        ):
            if forward_sessions:
                from server.services.research.research_corporate_action_jobs import (
                    ensure_dataset_corporate_actions,
                )

                return ensure_dataset_corporate_actions(
                    db,
                    config,
                    snapshot=snapshot,
                    now=now,
                    prospective_start=through,
                    previous_observation_ids=snapshot.corporate_action_observation_ids,
                )
            return {
                "status": "ready",
                "dataset_id": entry.ref.dataset_id,
                "job_ids": [],
                "last_blocker": None,
            }
    return None


def _forward_seed_jobs(
    db,
    config,
    *,
    expected,
    prefix,
    through,
    now,
    replacements,
    halted_batch_instruments=(),
):
    from server.services.market.verified_daily_market_jobs import (
        enqueue_verified_daily_market_jobs_for_range,
        enqueue_verified_daily_market_recovery,
        expired_warmup_without_evidence,
        verified_daily_instrument_batches,
    )

    job_expected = {
        day: members
        for day, members in expected.items()
        if prefix is None or day > prefix.end_date
    }
    all_members = tuple(
        sorted(
            {key for members in job_expected.values() for key in members},
            key=lambda key: (key.instrument_type.value, key.symbol),
        )
    )
    jobs = (
        enqueue_verified_daily_market_jobs_for_range(
            db,
            config,
            SQLiteJobStore(db.path),
            instruments=all_members,
            start_date=min(job_expected),
            end_date=through,
            now=now,
            historical_range=True,
            session_instruments=job_expected,
            **(
                {"halted_batch_instruments": halted_batch_instruments}
                if halted_batch_instruments
                else {}
            ),
        )
        if job_expected
        and (
            prefix is None
            or len(
                verified_daily_instrument_batches(all_members, historical_range=True)
            )
            < sum(
                len(verified_daily_instrument_batches(members))
                for members in job_expected.values()
            )
        )
        else tuple(
            job
            for day, members in job_expected.items()
            for job in enqueue_verified_daily_market_jobs_for_range(
                db,
                config,
                SQLiteJobStore(db.path),
                instruments=members,
                start_date=day,
                end_date=day,
                now=now,
            )
        )
    )
    job_store = SQLiteJobStore(db.path)
    # Re-plan from the current dated membership first. Never sweep unrelated
    # historical jobs or restart a failed successor. The store atomically
    # fences the parent, retains its history and reuses the same recovery ID.
    for job in jobs:
        if (
            job.job_id not in replacements
            and job.queue_name is None
            and expired_warmup_without_evidence(job)
            and job_store.get_successor(job.job_id) is None
        ):
            enqueue_verified_daily_market_recovery(
                job_store,
                job.job_id,
                now=now,
                actor="forward_seed_preparation",
                reason="Current historical warmup lost its lease without publishing evidence",
            )
    jobs = _forward_seed_replacement_jobs(job_store, jobs, replacements)
    jobs = tuple(verified_daily_job_successor(job_store, job) for job in jobs)
    if any(job.status != "succeeded" for job in jobs):
        from server.persistence.market_daily_call_budget import BUDGET_DEFERRED_CODE

        failed = [job for job in jobs if job.status == "failed"]
        if failed:
            return {
                "status": "blocked",
                "job_ids": [job.job_id for job in jobs],
                "last_blocker": {"code": "forward_seed_verified_job_failed"},
            }
        deferred = [job for job in jobs if job.error == BUDGET_DEFERRED_CODE]
        retry_at = min(
            (job.available_at for job in deferred if job.available_at is not None),
            default=None,
        )
        return {
            "status": "waiting",
            "job_ids": [job.job_id for job in jobs],
            "last_blocker": {"code": BUDGET_DEFERRED_CODE, "available_at": retry_at}
            if deferred
            else {"code": "forward_seed_verified_jobs_incomplete"},
        }
    return jobs


def verified_daily_job_successor(store, original_job):
    """Resolve an explicit recovery only after replaying its exact scope and sources."""
    from data.market.quality import MarketQualityDiagnosticKind
    from data.market.quality_evidence import read_market_quality_evidence
    from data.source_policy import MarketDataUseCase, resolve_market_source_policy
    from server.persistence.jobs import job_id_for
    from server.services.market.verified_daily_market_data import (
        provider_fallback_recovery_payload,
    )
    from server.services.market.verified_daily_market_jobs import (
        can_recover_verified_daily_market_job,
    )
    from server.services.research.research_observation_inputs import (
        require_research_dataset_agreement,
    )

    if original_job.kind != VERIFIED_DAILY_MARKET_JOB:
        return original_job
    linked = store.get_successor(original_job.job_id)
    if (
        linked is None
        and original_job.error == "verified_daily_market_cross_source_conflict"
    ):
        return _reported_activity_successor(store, original_job)
    if not can_recover_verified_daily_market_job(original_job):
        if linked is not None:
            raise ResearchDatasetError("forward_seed_replacement_original_ineligible")
        return original_job
    payload = provider_fallback_recovery_payload(original_job.payload)
    replacement = linked
    if replacement is None:
        # Historical terminal failures already fence their original jobs. Keep
        # accepting their existing fully verified recoveries without a migration.
        # A queued original needs the explicit atomic association before its
        # successor can be used; a matching name alone does not fence a worker.
        if original_job.status != "failed":
            return original_job
        replacement = store.get(job_id_for(VERIFIED_DAILY_MARKET_JOB, payload))
        if replacement is None or replacement.status != "succeeded":
            return original_job
    _forward_seed_replacement_jobs(
        store, (original_job,), {original_job.job_id: replacement.job_id}
    )
    if replacement.payload != payload:
        raise ResearchDatasetError("forward_seed_replacement_job_mismatch")
    if replacement.status in {"queued", "running", "failed"}:
        return replacement
    if (
        replacement.status != "succeeded"
        or not (replacement.result_ref or "").startswith("dataset:sha256:")
        or replacement.available_at is None
    ):
        raise ResearchDatasetError("forward_seed_replacement_job_mismatch")
    objects = ContentAddressedObjectStore(
        store.path.resolve().parent / "research" / "objects"
    )
    if (original_job.failure_evidence_ref or "").startswith("quality:"):
        prior = read_market_quality_evidence(
            objects,
            objects.resolve_ref(
                original_job.failure_evidence_ref.removeprefix("quality:")
            ),
        )
        if any(
            item.kind is not MarketQualityDiagnosticKind.MISSING_INSTRUMENT
            for item in prior.report.diagnostics
        ):
            raise ResearchDatasetError(
                "forward_seed_replacement_original_quality_conflict"
            )
    elif original_job.error == "verified_daily_market_quality_blocked":
        raise ResearchDatasetError("forward_seed_replacement_original_quality_missing")
    request = VerifiedDailyMarketJobRequest.from_payload(payload)
    replay = read_daily_bar_dataset(
        objects,
        DatasetRef(
            objects.resolve_ref(replacement.result_ref.removeprefix("dataset:"))
        ),
    )
    expected = {
        (day, key)
        for day in request.expected_sessions()
        for key in request.instruments_for_session(day)
    }
    if (
        replay.snapshot.resolver_policy_id
        != verified_daily_resolver_policy_id(request.source_policy_id)
        or {(bar.session_date, bar.instrument) for bar in replay.bars} != expected
        or len(replay.bars) != len(expected)
    ):
        raise ResearchDatasetError("forward_seed_replacement_dataset_scope_mismatch")
    verification = require_research_dataset_agreement(objects, replay.snapshot)
    route = resolve_market_source_policy(request.source_policy_id).route(
        MarketDataUseCase.DAILY_BARS
    )
    capture_request = DailyBarRequest(
        request.instruments,
        request.range_start_date or request.trade_date,
        request.range_end_date or request.trade_date,
    ).to_capture_request()
    # A range can resume from its own validated partial responses. available_at
    # advances on budget deferral, while creation is the fixed freshness floor.
    fresh_from = (
        replacement.created_at
        if request.is_range and linked is not None
        else replacement.available_at
    )
    if fresh_from is None:
        raise ResearchDatasetError(
            "forward_seed_replacement_capture_scope_or_time_mismatch"
        )
    for evidence in verification.values():
        if any(
            name not in route.candidates
            for name in (
                evidence.report.primary_provider,
                evidence.report.comparison_provider,
            )
        ):
            raise ResearchDatasetError("forward_seed_replacement_provider_mismatch")
        for identity in (
            evidence.primary_materialization_id,
            evidence.comparison_materialization_id,
        ):
            materialization = read_market_revision_materialization(
                objects, objects.resolve_ref(identity)
            )
            capture = read_provider_capture(objects, materialization.capture_ref)
            if json.loads(
                capture.request_json
            ) != capture_request or capture.started_at < datetime.fromisoformat(
                fresh_from
            ):
                raise ResearchDatasetError(
                    "forward_seed_replacement_capture_scope_or_time_mismatch"
                )
    return replacement


def _reported_activity_successor(store, original_job):
    """Consume an explicitly reverified terminal range without revising its frozen prefix."""
    from data.market.reconciliation import (
        STRICT_DAILY_RECONCILIATION,
        TENCENT_EASTMONEY_STOCK_RECONCILIATION,
    )
    from server.persistence.jobs import job_id_for
    from server.services.market.verified_daily_market_data import (
        reported_activity_reverification_payload,
    )

    if (
        original_job.status != "failed"
        or original_job.error != "verified_daily_market_cross_source_conflict"
        or not (original_job.failure_evidence_ref or "").startswith(
            "verification:sha256:"
        )
    ):
        return original_job
    request = reported_activity_reverification_payload(original_job.payload)
    replacement = store.get(job_id_for(VERIFIED_DAILY_MARKET_JOB, request))
    if not replacement or replacement.status != "succeeded":
        return original_job
    if replacement.payload != request or not (replacement.result_ref or "").startswith(
        "dataset:sha256:"
    ):
        raise ResearchDatasetError("forward_seed_replacement_job_mismatch")
    objects = ContentAddressedObjectStore(
        store.path.resolve().parent / "research" / "objects"
    )
    original = read_market_verification_evidence(
        objects,
        objects.resolve_ref(
            original_job.failure_evidence_ref.removeprefix("verification:")
        ),
    )
    snapshot = read_daily_bar_dataset_manifest(
        objects,
        DatasetRef(
            objects.resolve_ref(replacement.result_ref.removeprefix("dataset:"))
        ),
    )

    def captures(evidence):
        return tuple(
            read_market_revision_materialization(
                objects, objects.resolve_ref(identity)
            ).capture_ref
            for identity in (
                evidence.primary_materialization_id,
                evidence.comparison_materialization_id,
            )
        )

    original_captures = captures(original)
    reproduced_failure = False
    for part in snapshot.partitions:
        corrected = read_market_verification_evidence(
            objects, objects.resolve_ref(part.verification_id)
        )
        if (
            corrected.status != MarketVerificationStatus.MATCHED
            or captures(corrected) != original_captures
        ):
            raise ResearchDatasetError("forward_seed_replacement_capture_mismatch")
        if (
            corrected.primary_materialization_id == original.primary_materialization_id
            and corrected.comparison_materialization_id
            == original.comparison_materialization_id
        ):
            reproduced_failure = isinstance(
                corrected.component_relation, TushareEastmoneyActivity
            ) or (
                original.policy == STRICT_DAILY_RECONCILIATION
                and corrected.policy == TENCENT_EASTMONEY_STOCK_RECONCILIATION
            )
    if original.status != MarketVerificationStatus.CONFLICT or not reproduced_failure:
        raise ResearchDatasetError(
            "forward_seed_replacement_original_difference_unverified"
        )
    return replacement


def forward_seed_origin_id(
    scope: dict[str, Any],
    minimum_bars: int,
    verification_policy_id: str,
    *,
    start_date: str | None = None,
    source_dataset_id: str | None = None,
) -> str:
    """Stable scheduler identity, independent of a changing latest session."""
    from server.contracts.content_identity import content_fingerprint

    return "forward_seed_origin:" + content_fingerprint(
        {
            "deployment_scope_fingerprint": scope["deployment_scope_fingerprint"],
            "minimum_bars": max(
                minimum_bars, int(scope["universe_policy"]["minimum_history_rows"])
            ),
            "verification_source_policy_id": verification_policy_id,
            **(
                {"declared_start_date": date.fromisoformat(start_date).isoformat()}
                if start_date is not None
                else {}
            ),
            **({"source_dataset_id": source_dataset_id} if source_dataset_id else {}),
        }
    )


def read_forward_seed_origin(db, origin_id: str):
    """Read the current preparation revision; this is not Dataset validation."""
    from server.persistence.automation_runs import AutomationRunRepository

    repository = AutomationRunRepository(db.path)
    previous, seen = None, set()
    while origin_id not in seen and len(seen) < 32:
        seen.add(origin_id)
        row = repository.get_automation_run_sync(origin_id)
        if row is None:
            if previous is not None:
                raise ValueError("forward_seed_origin_revision_missing")
            return None
        payload = json.loads(row["payload_json"])
        if row["run_type"] != "forward_seed_preparation":
            raise ValueError("forward_seed_origin_revision_invalid")
        if previous is not None:
            prior_payload = json.loads(previous["payload_json"])
            if (
                prior_payload.get("alias_of_origin_id") != row["run_id"]
                and payload.get("supersedes_origin_id") != previous["run_id"]
            ) or any(
                payload.get(key) != prior_payload.get(key)
                for key in (
                    "deployment_scope_fingerprint",
                    "minimum_bars",
                    "verification_source_policy_id",
                    "start_date",
                    "end_date",
                    "master_observation_id",
                    "warmup_instruments",
                )
            ):
                raise ValueError("forward_seed_origin_revision_invalid")
        if row["status"] != "superseded":
            return row
        previous, origin_id = row, row["source_ref"]
        if not isinstance(origin_id, str) or not origin_id.startswith(
            "forward_seed_origin:"
        ):
            raise ValueError("forward_seed_origin_revision_invalid")
    raise ValueError("forward_seed_origin_revision_cycle")


def _forward_seed_replacement_jobs(store, jobs, replacements):
    resolved = []
    for job in jobs:
        replacement_id = replacements.get(job.job_id)
        replacement = store.get(replacement_id) if replacement_id else job
        if (
            replacement is None
            or replacement.kind != VERIFIED_DAILY_MARKET_JOB
            or {
                key: value
                for key, value in replacement.payload.items()
                if key != "observation_round"
            }
            != {
                key: value
                for key, value in job.payload.items()
                if key != "observation_round"
            }
        ):
            raise ValueError("forward_seed_replacement_job_mismatch")
        resolved.append(replacement)
    return tuple(resolved)


def revise_pending_forward_seed_origin(
    db,
    config,
    *,
    origin_id,
    scope,
    now,
    data_store,
    job_replacements=None,
    declared_start_date=None,
):
    """Explicitly inherit one pending window while correcting its actual inputs.

    Original recipes and jobs remain audit records. New jobs arise only for
    changed dated members; exact unchanged transport identities are reused.
    """
    from data.research_market_data import complete_research_market_binding
    from data.source_policy import verification_source_policy_for_config
    from server.contracts.content_identity import content_fingerprint
    from server.persistence.automation_runs import AutomationRunRepository

    row = read_forward_seed_origin(db, origin_id)
    if row is None or row["status"] != "claimed" or row.get("source_ref") is not None:
        raise ValueError("forward_seed_origin_revision_conflict")
    origin = json.loads(row["payload_json"])
    if (
        origin["deployment_scope_fingerprint"] != scope["deployment_scope_fingerprint"]
        or origin["verification_source_policy_id"]
        != verification_source_policy_for_config(config).policy_id
    ):
        raise ValueError("forward_seed_origin_revision_scope_mismatch")
    canonical_alias = None
    if declared_start_date is not None:
        from server.services.market.calendar import (
            resolve_verified_closed_trading_dates_in_range,
        )

        start = date.fromisoformat(declared_start_date)
        days = resolve_verified_closed_trading_dates_in_range(
            db,
            now,
            start_date=start,
            end_date=date.fromisoformat(origin["end_date"]),
            maximum_calendar_days=3653,
        )
        if not days or days[0].trade_date != origin["start_date"]:
            raise ValueError("forward_seed_origin_declared_start_mismatch")
        canonical_id = forward_seed_origin_id(
            scope,
            origin["minimum_bars"],
            origin["verification_source_policy_id"],
            start_date=start.isoformat(),
        )
        if canonical_id != origin_id:
            existing = read_forward_seed_origin(db, canonical_id)
            if existing is not None and existing["run_id"] != row["run_id"]:
                raise ValueError("forward_seed_canonical_origin_conflict")
            if existing is None:
                canonical_alias = {
                    "run_id": canonical_id,
                    "run_type": "forward_seed_preparation",
                    "run_date": row["run_date"],
                    "status": "superseded",
                    "execution_mode": row["execution_mode"],
                    "started_at": now.isoformat(),
                    "source_ref": row["run_id"],
                    "payload": {
                        **origin,
                        "alias_of_origin_id": row["run_id"],
                        "declared_start_date": start.isoformat(),
                    },
                }
    binding, _ = complete_research_market_binding(
        data_store._root,
        binding=origin["market_data_binding"],
        symbols=[key["symbol"] for key in origin["warmup_instruments"]],
        start_date=origin["start_date"],
        end_date=origin["end_date"],
        as_of=now,
    )
    replacements = {**origin.get("job_replacements", {}), **(job_replacements or {})}
    store = SQLiteJobStore(db.path)
    for original, replacement in replacements.items():
        old_job = store.get(original)
        if old_job is None:
            raise ValueError("forward_seed_replacement_job_mismatch")
        _forward_seed_replacement_jobs(store, (old_job,), {original: replacement})
    if (
        canonical_alias is None
        and binding == origin["market_data_binding"]
        and replacements == origin.get("job_replacements", {})
    ):
        return row
    revision_id = "forward_seed_origin:" + content_fingerprint(
        {
            "supersedes_origin_id": row["run_id"],
            "market_data_binding": binding,
            "job_replacements": replacements,
        }
    )
    revision = {
        "run_id": revision_id,
        "run_type": "forward_seed_preparation",
        "run_date": row["run_date"],
        "status": "claimed",
        "execution_mode": row["execution_mode"],
        "started_at": now.isoformat(),
        "source_ref": None,
        "payload": {
            **origin,
            "market_data_binding": binding,
            "job_replacements": replacements,
            "supersedes_origin_id": row["run_id"],
        },
    }
    return AutomationRunRepository(db.path).revise_pending_forward_seed_origin_sync(
        row["run_id"], revision, canonical_alias=canonical_alias
    )


def _verified_seed_master(objects, raw_master, policy, day, now):
    from data.dataset.manifest import bind_stock_master_observation
    from server.services.market.market_universe_truth import (
        market_master_buy_instruments,
        require_complete_market_universe_snapshot,
    )

    master = require_complete_market_universe_snapshot(
        raw_master,
        policy=policy,
        expected_trade_date=day.isoformat(),
        available_as_of=now,
    )
    return (
        master,
        bind_stock_master_observation(objects, master),
        market_master_buy_instruments(master, policy),
    )


def _seed_extension_rosters(
    objects, market_store, scope, dates, prefix, through, now, *, latest_master
):
    """Collect dated memberships and the halted stocks that keep range batches stable."""
    from server.services.market.market_universe_truth import (
        MarketUniversePolicy,
        market_master_halted_batch_instruments,
    )

    memberships = {}
    if prefix is None or prefix.end_date >= through:
        return memberships, set()
    policy = MarketUniversePolicy.from_dict(scope["universe_policy"])
    halted = set(market_master_halted_batch_instruments(latest_master, policy))
    for item in dates:
        day = date.fromisoformat(item.trade_date)
        if not prefix.end_date < day < through:
            continue
        roster = market_store.get_market_universe_snapshot(
            trade_date=item.trade_date, as_of=now
        )
        if roster is not None:
            master, ref, members = _verified_seed_master(
                objects, roster, policy, day, now
            )
            memberships[day] = DailyBarDatasetMembership(
                day,
                members,
                datetime.fromisoformat(master["available_at"]),
                (ref,),
            )
            halted.update(market_master_halted_batch_instruments(master, policy))
    return memberships, halted


def _forward_seed_market_membership(
    objects, market_store, *, origin, planning_prefix, source, scope, through, now
):
    """Bind original and current membership without narrowing the warmup market."""
    from server.services.market.market_universe_truth import MarketUniversePolicy

    original = tuple(
        sorted(
            (
                InstrumentKey.from_values(row["symbol"], row["instrument_type"])
                for row in (
                    origin["warmup_instruments"] if origin else source["instruments"]
                )
            ),
            key=lambda key: (key.instrument_type.value, key.symbol),
        )
    )
    raw_master = (
        {
            **json.loads(objects.read_bytes_by_id(origin["master_observation_id"])),
            "snapshot_id": origin["master_observation_id"],
        }
        if origin
        else market_store.get_market_universe_snapshot(
            trade_date=through.isoformat(), as_of=now
        )
    )
    master, identity, current = _verified_seed_master(
        objects,
        raw_master,
        MarketUniversePolicy.from_dict(scope["universe_policy"]),
        through,
        now,
    )
    warmup_universe = tuple(
        sorted(
            set(original)
            | set(current)
            | (
                set(planning_prefix.instruments)
                if planning_prefix is not None
                else set()
            ),
            key=lambda key: (key.instrument_type.value, key.symbol),
        )
    )
    return master, identity, current, warmup_universe


def _read_forward_seed_supply_prefix(
    objects, snapshot, dataset_id, *, verification_policy, through, current, identity
):
    """Reopen exact supply evidence and retain its current-membership checks."""
    from data.market.schema import DAILY_BAR_SCHEMA_VERSION
    from server.services.research.research_observation_inputs import (
        require_research_dataset_agreement,
    )

    try:
        require_supported_snapshot(snapshot)
        if (
            snapshot.resolver_policy_id
            not in {
                verified_daily_resolver_policy_id(verification_policy),
                _EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID,
            }
            or snapshot.market_schema_version != DAILY_BAR_SCHEMA_VERSION
        ):
            raise ResearchDatasetError("forward_seed_source_prefix_policy_unsupported")
    except ResearchDatasetError:
        raise ResearchDatasetError(
            "forward_seed_source_prefix_policy_unsupported"
        ) from None
    try:
        if not isinstance(dataset_id, str):
            raise ValueError
        restored = read_daily_bar_dataset(
            objects, DatasetRef(objects.resolve_ref(dataset_id))
        )
        if restored.snapshot != snapshot:
            raise ValueError
        require_research_dataset_agreement(objects, restored.snapshot)
    except (
        DatasetReaderError,
        DatasetManifestError,
        ObjectIntegrityError,
        ObjectNotFoundError,
        OSError,
        TypeError,
        ValueError,
    ) as exc:
        raise ResearchDatasetError("forward_seed_source_prefix_unreadable") from exc
    if snapshot.end_date == through:
        membership = snapshot.session_memberships[-1]
        if (
            membership.instruments != current
            or identity not in membership.source_observation_ids
            or membership.decision_at is None
        ):
            raise ResearchDatasetError(
                "forward_seed_source_prefix_current_membership_unverified"
            )
    return restored


def _restore_forward_seed_origin(
    db,
    objects,
    *,
    source_dataset_id,
    scope,
    minimum,
    verification_policy,
    declared_start,
    now,
):
    """Reopen a previous warmup and verify its frozen prefix before extending it."""
    from server.services.research.research_observation_inputs import (
        require_research_dataset_agreement,
    )

    union_source_id = None
    if source_dataset_id:
        try:
            source_snapshot = read_daily_bar_dataset_manifest(
                objects,
                DatasetRef(objects.resolve_ref(source_dataset_id)),
            )
        except (ObjectStoreError, DatasetManifestError, OSError, ValueError) as exc:
            # A completed legacy preparation supplies its independently
            # verified prefix; preserve that existing replay contract.
            legacy = read_forward_seed_origin(
                db,
                forward_seed_origin_id(
                    scope, minimum, verification_policy, start_date=declared_start
                ),
            )
            if (
                not legacy
                or legacy["status"] != "completed"
                or not legacy.get("source_ref")
            ):
                raise DatasetReaderError(
                    "forward_seed_source_prefix_unreadable"
                ) from exc
            source_snapshot = None
        if (
            source_snapshot is not None
            and source_snapshot.resolver_policy_id
            == _EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID
        ):
            union_source_id = source_dataset_id
    origin_id = forward_seed_origin_id(
        scope,
        minimum,
        verification_policy,
        start_date=declared_start,
        source_dataset_id=union_source_id,
    )
    origin_run = read_forward_seed_origin(db, origin_id)
    if origin_run is not None:
        origin_id = origin_run["run_id"]
    origin = json.loads(origin_run["payload_json"]) if origin_run else None
    prefix = None
    if origin_run and origin_run.get("source_ref"):
        prefix = read_daily_bar_dataset(
            objects, DatasetRef(objects.resolve_ref(origin_run["source_ref"]))
        ).snapshot
        require_research_dataset_agreement(objects, prefix)
        if (
            prefix.universe_policy_id != scope["deployment_scope_fingerprint"]
            or not prefix.verification_bound
            or prefix.start_date.isoformat() != origin["start_date"]
            or prefix.cutoff > now
        ):
            raise ValueError("forward_seed_origin_dataset_invalid")
    return origin_id, origin_run, origin, prefix


@market_verification_read_scope()
def ensure_forward_seed_for_source(
    db: Any,
    config: Any,
    *,
    source: dict[str, Any],
    now: datetime,
    data_store: Any = None,
) -> dict[str, Any]:
    """Prepare a bounded, real verified warmup; never certify historical PIT.

    Calls only queue existing provider-budgeted jobs. Repeated calls reuse their
    immutable results, so automatic observation startup can resume after waiting.
    """
    from data.source_policy import verification_source_policy_for_config
    from data.store import DataStore
    from server.bootstrap import resolve_data_dir
    from server.persistence.automation_runs import AutomationRunRepository
    from server.services.market.market_universe_truth import (
        MarketUniversePolicy,
        market_deployment_scope,
    )
    from server.services.research.research_observation_inputs import (
        require_research_dataset_agreement,
    )

    selection = source.get("source_selection") or source.get("selection") or {}
    scope = selection.get("deployment_scope") or {}
    try:
        policy = MarketUniversePolicy.from_dict(scope["universe_policy"])
        canonical_scope = market_deployment_scope(policy)
        if (
            scope != canonical_scope
            and scope != market_deployment_scope(policy, include_panel_size=True)
        ) or scope.get("scope_kind") != "full_declared_market":
            raise ValueError("forward_seed_scope_invalid")
        minimum = max(
            int(source["minimum_bars"]),
            int(scope["universe_policy"]["minimum_history_rows"]),
        )
        forward_sessions = source.get("forward_minimum_observations", 0)
        if type(forward_sessions) is not int or forward_sessions < 0:
            return _forward_seed_blocked("forward_seed_resource_limits_invalid")
        if minimum + forward_sessions > 2000:
            return _forward_seed_blocked(
                "forward_seed_session_budget_exceeded",
                warmup_sessions=minimum,
                minimum_forward_sessions=forward_sessions,
                limit=2000,
            )
        verification_policy = verification_source_policy_for_config(config).policy_id
        declared_start = source.get("start_date") or selection.get("start_date")
        if declared_start is not None:
            declared_start = date.fromisoformat(declared_start).isoformat()
        origins = AutomationRunRepository(db.path)
        root = db.path.resolve().parent / "research"
        objects = ContentAddressedObjectStore(root / "objects")
        origin_id, origin_run, origin, prefix = _restore_forward_seed_origin(
            db,
            objects,
            source_dataset_id=source.get("immutable_dataset_id"),
            scope=scope,
            minimum=minimum,
            verification_policy=verification_policy,
            declared_start=declared_start,
            now=now,
        )
        window = _forward_seed_window(
            db,
            now=now,
            origin=origin,
            prefix=prefix,
            declared_start=declared_start,
            minimum=minimum,
            forward_sessions=forward_sessions,
        )
        if isinstance(window, dict):
            return window
        latest_through, through, dates = window
        planning_prefix = prefix
        planning_prefix_dataset_id = None
        if prefix is None:
            planned = _forward_seed_planning_prefix(
                objects,
                source=source,
                scope=scope,
                dates=dates,
                through=through,
                now=now,
                origin=origin,
            )
            if isinstance(planned, dict):
                return planned
            planning_prefix, planning_prefix_dataset_id = planned
        market_store = data_store or DataStore(resolve_data_dir())
        master, identity, current, warmup_universe = _forward_seed_market_membership(
            objects,
            market_store,
            origin=origin if prefix is None else None,
            planning_prefix=planning_prefix,
            source=source,
            scope=scope,
            through=through,
            now=now,
        )
        extension_masters, halted_batch_instruments = _seed_extension_rosters(
            objects,
            market_store,
            scope,
            dates,
            prefix,
            through,
            now,
            latest_master=master,
        )
        declared = set(warmup_universe)
        for membership in extension_masters.values():
            declared.update(membership.instruments)
        if len(declared) > 10_000:
            return _forward_seed_blocked(
                "forward_seed_instrument_budget_exceeded",
                instruments=len(declared),
                limit=10_000,
            )
        expected, market_binding = _forward_seed_expected(
            market_store,
            config,
            dates=dates,
            through=through,
            current=current,
            warmup_universe=warmup_universe,
            now=now,
            pinned_binding=origin.get("market_data_binding")
            if origin and prefix is None
            else None,
            prefix=planning_prefix,
            extension_masters=extension_masters,
        )
        warmup_rows = sum(len(members) for members in expected.values()) + sum(
            len(item.maintenance_instruments)
            for item in (
                planning_prefix.session_memberships
                if planning_prefix is not None
                else ()
            )
        )
        forward_rows = len(current) * forward_sessions
        if warmup_rows + forward_rows > 20_000_000:
            return _forward_seed_blocked(
                "forward_seed_row_budget_exceeded",
                warmup_rows=warmup_rows,
                minimum_forward_rows=forward_rows,
                limit=20_000_000,
            )
        if origin is None:
            origin = {
                "schema_version": "karkinos.forward_seed_origin.v1",
                "deployment_scope_fingerprint": scope["deployment_scope_fingerprint"],
                "minimum_bars": minimum,
                "verification_source_policy_id": verification_policy,
                "start_date": min(expected).isoformat(),
                "end_date": through.isoformat(),
                "master_observation_id": identity,
                "warmup_instruments": [
                    {"symbol": key.symbol, "instrument_type": key.instrument_type.value}
                    for key in warmup_universe
                ],
                "market_data_binding": market_binding,
                **(
                    {"planning_prefix_dataset_id": planning_prefix_dataset_id}
                    if planning_prefix_dataset_id is not None
                    else {}
                ),
            }
            try:
                claimed = origins.claim_automation_run_once_sync(
                    run_id=origin_id,
                    run_type="forward_seed_preparation",
                    run_date=now.date().isoformat(),
                    claimed_at=now.isoformat(),
                    execution_mode="paper_shadow",
                    payload=origin,
                )
            except RuntimeError:
                if origins.get_automation_run_sync(origin_id) is None:
                    raise
                return ensure_forward_seed_for_source(
                    db, config, source=source, now=now, data_store=market_store
                )
            origin_run = claimed["run"]
            if not claimed["claimed"]:
                return ensure_forward_seed_for_source(
                    db, config, source=source, now=now, data_store=market_store
                )
        existing = _existing_forward_seed(
            db,
            config,
            objects,
            DatasetCatalog(root),
            dates=dates,
            through=through,
            latest_through=latest_through,
            expected=expected,
            scope=scope,
            now=now,
            forward_sessions=forward_sessions,
        )
        if existing is not None:
            return existing
        supply_prefix = prefix
        supply_prefix_dataset_id = (
            origin_run["source_ref"] if prefix is not None else None
        )
        if prefix is None and planning_prefix is not None:
            try:
                restored = _read_forward_seed_supply_prefix(
                    objects,
                    planning_prefix,
                    planning_prefix_dataset_id,
                    verification_policy=verification_policy,
                    through=through,
                    current=current,
                    identity=identity,
                )
            except ResearchDatasetError as exc:
                return {
                    "status": "blocked",
                    "job_ids": [],
                    "last_blocker": {"code": str(exc)},
                }
            supply_prefix = restored.snapshot
            supply_prefix_dataset_id = restored.ref.dataset_id
        jobs = _forward_seed_jobs(
            db,
            config,
            expected=expected,
            prefix=supply_prefix,
            through=through,
            now=now,
            replacements=origin.get("job_replacements", {}),
            halted_batch_instruments=tuple(halted_batch_instruments),
        )
        historical_memberships = dict(extension_masters)
        if isinstance(jobs, dict) and jobs["status"] == "blocked":
            try:
                halt_memberships = _historical_seed_memberships(
                    db,
                    objects,
                    jobs["job_ids"],
                    expected,
                    master,
                    identity,
                    latest_through,
                    now,
                    prefix=supply_prefix,
                    market_store=market_store,
                    market_binding=market_binding,
                    extension_masters=extension_masters,
                )
            except ResearchDatasetError as exc:
                return {**jobs, "last_blocker": {"code": str(exc)}}
            if halt_memberships:
                historical_memberships.update(halt_memberships)
                expected = {
                    day: historical_memberships[day].instruments
                    if day in historical_memberships
                    else members
                    for day, members in expected.items()
                }
                jobs = _forward_seed_jobs(
                    db,
                    config,
                    expected=expected,
                    prefix=supply_prefix,
                    through=through,
                    now=now,
                    replacements=origin.get("job_replacements", {}),
                    halted_batch_instruments=tuple(halted_batch_instruments),
                )
        if isinstance(jobs, dict):
            return jobs
        summary = _publish_forward_seed(
            db,
            root,
            objects,
            jobs=jobs,
            expected=expected,
            master=master,
            identity=identity,
            prefix=supply_prefix,
            through=through,
            latest_through=latest_through,
            now=now,
            scope=scope,
            prefix_dataset_id=supply_prefix_dataset_id,
            historical_memberships=historical_memberships,
        )
        snapshot = read_daily_bar_dataset(
            objects, DatasetRef(objects.resolve_ref(summary["dataset_id"]))
        ).snapshot
        require_research_dataset_agreement(objects, snapshot)
        origins.upsert_automation_run_sync(
            {
                "run_id": origin_id,
                "run_type": "forward_seed_preparation",
                "run_date": origin_run["run_date"],
                "status": "completed",
                "execution_mode": "paper_shadow",
                "started_at": origin_run["started_at"],
                "finished_at": now.isoformat(),
                "source_ref": summary["dataset_id"],
                "payload": {**origin, "prepared_through": through.isoformat()},
            }
        )
        if through < latest_through:
            return ensure_forward_seed_for_source(
                db, config, source=source, now=now, data_store=market_store
            )
        if forward_sessions:
            from server.services.research.research_corporate_action_jobs import (
                ensure_dataset_corporate_actions,
            )

            return ensure_dataset_corporate_actions(
                db,
                config,
                snapshot=snapshot,
                now=now,
                prospective_start=through,
            )
        return {
            "status": "ready",
            "dataset_id": summary["dataset_id"],
            "job_ids": [job.job_id for job in jobs],
            "last_blocker": None,
        }
    except DatasetReaderError as exc:
        return _forward_seed_blocked(str(exc))
    except (ValueError, KeyError, TypeError, ResearchDatasetError) as exc:
        return {"status": "waiting", "job_ids": [], "last_blocker": {"code": str(exc)}}


def _forward_seed_blocked(code: str, **extra: Any) -> dict[str, Any]:
    blocker: dict[str, Any] = {"code": code}
    blocker.update(extra)
    return {"status": "blocked", "job_ids": [], "last_blocker": blocker}


def _forward_seed_window(
    db: Any,
    *,
    now: datetime,
    origin: dict[str, Any] | None,
    prefix: DailyBarDatasetSnapshot | None,
    declared_start: str | None,
    minimum: int,
    forward_sessions: int,
) -> tuple[date, date, tuple[Any, ...]] | dict[str, Any]:
    from server.services.market.calendar import (
        resolve_latest_verified_closed_trading_date,
        resolve_verified_closed_trading_dates_in_range,
    )

    closed = resolve_latest_verified_closed_trading_date(db, now)
    if closed is None:
        raise ValueError("forward_seed_calendar_unavailable")
    latest_through = date.fromisoformat(closed.trade_date)
    through = (
        date.fromisoformat(origin["end_date"])
        if origin and prefix is None
        else latest_through
    )
    dates = resolve_verified_closed_trading_dates_in_range(
        db,
        now,
        start_date=(
            date.fromisoformat(origin["start_date"])
            if origin
            else date.fromisoformat(declared_start)
            if declared_start
            else through - timedelta(days=min(3652, max(30, minimum * 2)))
        ),
        end_date=through,
        maximum_calendar_days=3653,
    )
    if minimum < 1 or len(dates) < minimum:
        raise ValueError("forward_seed_warmup_unavailable")
    if not origin and not declared_start:
        dates = dates[-minimum:]
    if len(dates) + forward_sessions > 2000:
        return _forward_seed_blocked(
            "forward_seed_session_budget_exceeded",
            warmup_sessions=len(dates),
            minimum_forward_sessions=forward_sessions,
            limit=2000,
        )
    return latest_through, through, dates


def _forward_seed_planning_prefix(
    objects: ContentAddressedObjectStore,
    *,
    source: dict[str, Any],
    scope: dict[str, Any],
    dates: tuple[Any, ...],
    through: date,
    now: datetime,
    origin: dict[str, Any] | None,
) -> tuple[DailyBarDatasetSnapshot | None, str | None] | dict[str, Any]:
    try:
        planning_prefix, dataset_id = _source_forward_seed_planning_prefix(
            objects,
            source=source,
            scope=scope,
            dates=dates,
            through=through,
            now=now,
        )
        if (
            origin is not None
            and origin.get("planning_prefix_dataset_id") != dataset_id
        ):
            raise ResearchDatasetError("forward_seed_pending_prefix_mismatch")
    except ResearchDatasetError as exc:
        return _forward_seed_blocked(str(exc))
    return planning_prefix, dataset_id


def resolve_deployment_evaluation_dataset(
    db: Any,
    *,
    source_result_id: int,
    scope: dict[str, Any],
    start_date: str,
    end_date: str,
    cutoff: datetime,
    data_store: Any = None,
) -> dict[str, Any]:
    """Resolve a frozen source's actual forward inputs, or wait for its worker."""
    from analytics.dataset_snapshot import (
        build_backtest_dataset_snapshot,
        load_immutable_dataset_inputs,
    )
    from server.persistence.automation_runs import AutomationRunRepository
    from server.persistence.research_observations import ResearchObservationsRepository
    from server.persistence.research_paper_books import ResearchPaperBooksRepository
    from server.services.market.market_universe_truth import (
        MarketUniversePolicy,
        market_master_buy_instruments,
    )

    root = db.path.resolve().parent / "research"
    objects = ContentAddressedObjectStore(root / "objects")
    try:
        required_sessions = verified_dataset_dates(
            db, date.fromisoformat(start_date), date.fromisoformat(end_date)
        )
        calendar_sessions = verified_dataset_dates(
            db,
            date.fromisoformat(start_date),
            date.fromisoformat(end_date) + timedelta(days=15),
        )
    except ResearchDatasetError:
        return {
            "status": "waiting",
            "last_blocker": {"code": "deployment_final_calendar_unavailable"},
        }
    if not required_sessions:
        return {
            "status": "waiting",
            "last_blocker": {"code": "deployment_final_sessions_unavailable"},
        }
    observations = ResearchObservationsRepository(db.path).list(
        limit=100, source_backtest_result_id=source_result_id
    )
    for observation in observations:
        source = observation["source"]
        selection = source.get("source_selection") or source.get("selection") or {}
        if selection.get("deployment_scope") != scope:
            continue
        identities = []
        run = AutomationRunRepository(db.path).get_automation_run_sync(
            f"research-observation-automation:{observation['id']}:latest:data"
        )
        if run is not None:
            identities.append(json.loads(run["payload_json"]).get("dataset_id"))
        book = ResearchPaperBooksRepository(db.path, clock=lambda: cutoff).get(
            observation["id"]
        )
        for rows in (
            observation.get("publications", []),
            observation.get("outcomes", []),
            (book or {}).get("steps", []),
        ):
            identities.extend(row["dataset_id"] for row in rows)
        for identity in dict.fromkeys(item for item in identities if item):
            ref = DatasetRef(objects.resolve_ref(identity))
            try:
                candidate = read_daily_bar_dataset_manifest(objects, ref)
            except DatasetManifestError as exc:
                raise DatasetReaderIntegrityError(
                    "dataset_reader_manifest_invalid"
                ) from exc
            # Manifest bounds only reject irrelevant prefixes. An admissible
            # candidate still reopens all canonical market and source evidence.
            if (
                candidate.universe_policy_id
                != scope.get("deployment_scope_fingerprint")
                or candidate.cutoff > cutoff
                or candidate.start_date > date.fromisoformat(start_date)
                or candidate.end_date < required_sessions[-1]
            ):
                continue
            result = read_daily_bar_dataset(objects, ref)
            snapshot = result.snapshot
            if (
                snapshot.universe_policy_id != scope.get("deployment_scope_fingerprint")
                or snapshot.cutoff > cutoff
                or snapshot.start_date > date.fromisoformat(start_date)
                or snapshot.end_date < required_sessions[-1]
            ):
                continue
            future = [
                item
                for item in snapshot.session_memberships
                if date.fromisoformat(start_date)
                <= item.partition_date
                <= date.fromisoformat(end_date)
            ]
            if not future or any(
                not item.source_observation_ids or item.decision_at is None
                for item in future
            ):
                continue
            if tuple(item.partition_date for item in future) != required_sessions:
                continue
            valid_memberships = True
            for item in future:
                following = next(
                    (day for day in calendar_sessions if day > item.partition_date),
                    None,
                )
                close = datetime.combine(
                    item.partition_date, time(15), ZoneInfo("Asia/Shanghai")
                )
                deadline = (
                    datetime.combine(following, time(9, 30), ZoneInfo("Asia/Shanghai"))
                    if following is not None
                    else None
                )
                if (
                    item.decision_at is None
                    or deadline is None
                    or not close <= item.decision_at < deadline
                ):
                    valid_memberships = False
                    break
                if len(item.source_observation_ids) != 1:
                    valid_memberships = False
                    break
                observed = json.loads(
                    objects.read_bytes_by_id(item.source_observation_ids[0])
                )
                try:
                    expected_members = market_master_buy_instruments(
                        observed,
                        MarketUniversePolicy.from_dict(scope["universe_policy"]),
                    )
                except ValueError:
                    valid_memberships = False
                    break
                if item.instruments != expected_members:
                    valid_memberships = False
                    break
            if not valid_memberships:
                continue
            if snapshot.end_date != date.fromisoformat(end_date):
                selected_memberships = tuple(
                    item
                    for item in snapshot.session_memberships
                    if item.partition_date <= date.fromisoformat(end_date)
                )
                selected_instruments = tuple(
                    sorted(
                        {
                            key
                            for item in selected_memberships
                            for key in (
                                *item.instruments,
                                *item.maintenance_instruments,
                            )
                        },
                        key=lambda key: (key.instrument_type.value, key.symbol),
                    )
                )
                if (
                    snapshot.corporate_action_observation_ids
                    and selected_instruments != snapshot.instruments
                ):
                    # A new action composition needs its own exact coverage;
                    # never drop reports or rewrite settled financial prefixes.
                    continue
                snapshot = replace(
                    snapshot,
                    end_date=date.fromisoformat(end_date),
                    instruments=selected_instruments,
                    partitions=tuple(
                        part
                        for part in snapshot.partitions
                        if part.partition_date <= date.fromisoformat(end_date)
                    ),
                    session_memberships=selected_memberships,
                )
                ref = publish_daily_bar_dataset_manifest(objects, snapshot)
                read_daily_bar_dataset(objects, ref)
                identity = ref.dataset_id
            _, handlers, binding = load_immutable_dataset_inputs(
                root, {"immutable_dataset_id": identity}
            )
            report_snapshot = build_backtest_dataset_snapshot(
                start_date=snapshot.start_date.isoformat(),
                end_date=snapshot.end_date.isoformat(),
                configured_source="verified_forward_dataset",
                data_handlers=handlers,
                store=data_store,
                source_names=binding["source_names"],
                research_dataset_binding=binding,
            )
            return {
                "status": "ready",
                "dataset_id": identity,
                "dataset_snapshot": report_snapshot,
                "observation_id": observation["id"],
                "last_blocker": None,
            }
    return {
        "status": "waiting",
        "last_blocker": {"code": "deployment_final_inputs_pending"},
    }


def verified_dataset_dates(
    db: Any,
    start: date,
    end: date,
    config: Any = None,
) -> tuple[date, ...]:
    """复用项目已有的交易日历事实，不能用工作日或返回的行情猜交易日。"""
    dates: list[date] = []
    for year in range(start.year, end.year + 1):
        row = db.get_market_calendar_snapshot_sync(exchange="SSE", year=year)
        if not validate_verified_market_calendar(row).verified and config is not None:
            from server.services.market.calendar_automation import (
                MarketCalendarAutomationService,
            )

            # 只在用户明确准备数据时补齐日历；浏览和离线重跑不联网。
            MarketCalendarAutomationService(db=db, config=config).sync_year(year)
            row = db.get_market_calendar_snapshot_sync(exchange="SSE", year=year)
        if not validate_verified_market_calendar(row).verified:
            raise ResearchDatasetError(f"dataset_calendar_unavailable:{year}")
        days = row.get("days", row.get("days_json"))
        days = json.loads(days) if isinstance(days, str) else days
        dates.extend(
            date.fromisoformat(item["date"])
            for item in days
            if item["is_trading_day"]
            and start.isoformat() <= item["date"] <= end.isoformat()
        )
    if not dates:
        raise ResearchDatasetError("dataset_no_trading_sessions")
    return tuple(sorted(dates))


def resolve_research_simulation_market_inputs(
    state: Any,
    research_source: dict[str, Any],
    market_session: dict[str, Any],
) -> dict[str, Any]:
    """Read a bounded current window for one explicitly selected research source.

    Only an immutable derived manifest is written. Original partitions and warmup
    memberships retain their provenance, while a new fixed-basket suffix remains
    exploratory with no invented membership observation or decision time. Catalog
    metadata can reject incomplete coverage; only the ordinary strict Reader can
    supply prices. Receipts supply the separate existing coverage lane, never
    price or dual-source authority. No provider or account state is consulted.
    """
    from collections.abc import Mapping

    from analytics.dataset_snapshot import backtest_dataset_snapshot_content_id
    from server.ai_runtime.contracts import canonical_json, content_fingerprint
    from server.ai_runtime.formula_dsl import (
        formula_requires_cross_section,
        formula_uses_exact_close_ratio,
    )
    from server.ai_runtime.strategy_research_support import selection_from_session
    from server.services.market.calendar import (
        resolve_latest_verified_closed_trading_date,
    )
    from server.services.market.market_universe_truth import (
        MarketUniversePolicy,
        market_deployment_scope,
    )
    from server.services.strategy_scan.universe.evaluation import formula_history_rows

    kwargs: dict[str, Any] = {"verified_dataset_read": None}

    def blocked(code: str) -> dict[str, Any]:
        return {"kwargs": kwargs, "blockers": [code]}

    if research_source.get("status") != "ready":
        return blocked("research_simulation_source_not_ready")
    try:
        source_core = {
            key: value
            for key, value in research_source.items()
            if key != "source_fingerprint"
        }
        if research_source.get("source_fingerprint") != (
            "sha256:" + content_fingerprint(source_core)
        ):
            return blocked("research_simulation_source_fingerprint_mismatch")
        selection = selection_from_session(
            {
                "request_json": canonical_json(
                    {"selection": research_source["selection"]}
                )
            }
        )
        saved = research_source["dataset_snapshot"]
        if (
            not isinstance(saved, Mapping)
            or saved.get("snapshot_id") != selection.dataset_snapshot_id
            or saved.get("snapshot_id")
            != backtest_dataset_snapshot_content_id(
                {key: value for key, value in saved.items() if key != "snapshot_id"}
            )
            or not saved.get("immutable_dataset_id")
        ):
            return blocked("research_simulation_immutable_dataset_binding_missing")
        scope = selection.deployment_scope or {}
        policy = MarketUniversePolicy.from_dict(scope["universe_policy"])
        canonical_scope = market_deployment_scope(policy)
        if (
            scope != canonical_scope
            and scope != market_deployment_scope(policy, include_panel_size=True)
        ) or set(selection.asset_classes) != {"stock"}:
            return blocked("research_simulation_scope_mismatch")
        formula = research_source["formula_ast"]

        def operators(value: Any) -> set[str]:
            if not isinstance(value, Mapping):
                return set()
            return {str(value.get("op") or "")} | set().union(
                *(operators(child) for child in value.values())
            )

        if operators(formula) & {"ema", "rsi", "atr"}:
            return blocked("research_formula_recursive_warmup_unavailable")
        if operators(formula) & {"rank", "roc"}:
            return blocked("research_formula_bounded_warmup_unsupported")
        rows = max(
            policy.minimum_history_rows,
            formula_history_rows(
                formula, minimum_history_rows=policy.minimum_history_rows
            ),
        )
        if rows > 252:
            return blocked("research_formula_warmup_window_too_large")
        db = state.db
        now = datetime.now(timezone.utc)
        closed = resolve_latest_verified_closed_trading_date(db, now)
        as_of = market_session.get("latest_completed_trade_date")
        target = (
            market_session.get("market_date")
            if market_session.get("status") in {"pre_open", "open", "midday_break"}
            else market_session.get("next_trading_date")
        )
        if (
            closed is None
            or closed.trade_date != as_of
            or market_session.get("calendar_verified") is not True
            or not market_session.get("calendar_evidence_refs")
            or not target
            or target <= as_of
        ):
            return blocked("research_latest_verified_calendar_unavailable")
        through = date.fromisoformat(as_of)
        dates = verified_dataset_dates(
            db, through - timedelta(days=rows * 2 + 30), through
        )
        if len(dates) < rows or dates[-1] != through:
            return blocked("research_verified_warmup_sessions_incomplete")
        dates = dates[-rows:]
        kwargs.update(
            trading_dates=[day.isoformat() for day in dates],
            history_start=dates[0].isoformat(),
            target_market_date=target,
        )
        if formula_uses_exact_close_ratio(formula) or formula_requires_cross_section(
            formula
        ):
            read, context = _research_preview_ranked_dataset(
                state,
                selection,
                saved["immutable_dataset_id"],
                through=through,
                minimum=rows,
                now=now,
            )
            kwargs.update(verified_dataset_read=read, cross_section=context)
            return _research_preview_receipts(
                state, kwargs, policy=policy, as_of=as_of, start=dates[0], now=now
            )
        instruments = tuple(
            sorted(
                (
                    InstrumentKey(symbol, InstrumentType.STOCK)
                    for symbol in selection.universe
                ),
                key=lambda key: (key.instrument_type.value, key.symbol),
            )
        )
        expected = set(instruments)
        root = db.path.resolve().parent / "research"
        objects = ContentAddressedObjectStore(root / "objects")
        catalog = DatasetCatalog(root)
        source_end = date.fromisoformat(selection.end_date)
        suffix_dates = tuple(day for day in dates if day > source_end)
        suffix: dict[date, dict[InstrumentKey, tuple[Any, datetime]]] = {
            day: {} for day in suffix_dates
        }
        if suffix_dates:
            if not catalog.path.exists():
                return blocked("research_latest_cross_source_catalog_unavailable")
            for entry in catalog.list_daily_bar_datasets(
                end_date=through, cutoff_lte=now
            ):
                if entry.end_date < suffix_dates[0] or entry.start_date > through:
                    continue
                snapshot = read_daily_bar_dataset_manifest(objects, entry.ref)
                if (
                    not snapshot.verification_bound
                    or not is_verified_daily_resolver_policy(
                        snapshot.resolver_policy_id
                    )
                    or not set(snapshot.instruments) <= expected
                ):
                    continue
                memberships_by_day = {
                    item.partition_date: item for item in snapshot.session_memberships
                }
                if snapshot.session_memberships and not (
                    snapshot.universe_policy_id
                    == "karkinos.dataset.verified_range_projection.v1"
                    and all(
                        item.instruments == snapshot.instruments
                        and not item.maintenance_instruments
                        and not item.source_observation_ids
                        and item.decision_at is None
                        for item in snapshot.session_memberships
                    )
                    and len(snapshot.partitions) == len(snapshot.session_memberships)
                    and all(
                        part.instruments == snapshot.instruments
                        for part in snapshot.partitions
                    )
                ):
                    # Never erase observed or changing membership to make a
                    # different source's current fixed research basket complete.
                    continue
                for part in snapshot.partitions:
                    if part.partition_date not in suffix:
                        continue
                    selected = replace(
                        part, instruments=part.instruments or snapshot.instruments
                    )
                    by_instrument = suffix[part.partition_date]
                    for key in selected.instruments:
                        prior = by_instrument.get(key)
                        if prior is not None and prior[0] != selected:
                            return blocked(
                                "research_latest_cross_source_lineage_conflict"
                            )
                        by_instrument[key] = (
                            selected,
                            memberships_by_day[part.partition_date].available_at
                            if memberships_by_day
                            else snapshot.cutoff,
                        )
            if any(set(parts) != expected for parts in suffix.values()):
                return blocked("research_latest_cross_source_dataset_incomplete")
        # Avoid opening the large historical manifest until the complete current
        # suffix exists. This is manifest selection, never a full-history bar read.
        original = read_daily_bar_dataset_manifest(
            objects, DatasetRef(objects.resolve_ref(saved["immutable_dataset_id"]))
        )
        if (
            not original.verification_bound
            or original.instruments != instruments
            or original.cutoff > now
            or original.start_date > dates[0]
            or original.end_date != source_end
        ):
            return blocked("research_simulation_immutable_dataset_scope_mismatch")
        parts = [part for part in original.partitions if part.partition_date in dates]
        memberships = [
            item
            for item in original.session_memberships
            if item.partition_date in dates
        ]
        cutoff = original.cutoff
        for day, by_instrument in suffix.items():
            day_parts = {part for part, _ in by_instrument.values()}
            available = max(instant for _, instant in by_instrument.values())
            cutoff = max(cutoff, available)
            parts.extend(day_parts)
            memberships.append(DailyBarDatasetMembership(day, instruments, available))
        if not original.session_memberships and suffix:
            memberships = [
                DailyBarDatasetMembership(day, instruments, original.cutoff)
                for day in dates
                if day <= source_end
            ] + memberships
            parts = [
                replace(part, instruments=part.instruments or instruments)
                for part in parts
            ]
        if {part.partition_date for part in parts} != set(dates):
            return blocked("research_cross_source_warmup_coverage_incomplete")
        derived = replace(
            original,
            start_date=dates[0],
            end_date=through,
            cutoff=cutoff,
            partitions=tuple(parts),
            session_memberships=tuple(memberships),
            universe_policy_id=(
                original.universe_policy_id or scope["deployment_scope_fingerprint"]
                if memberships
                else None
            ),
        )
        ref = publish_daily_bar_dataset_manifest(objects, derived)
        kwargs["verified_dataset_read"] = read_daily_bar_dataset(objects, ref)
        counts = dict.fromkeys(instruments, 0)
        for bar in kwargs["verified_dataset_read"].bars:
            counts[bar.instrument] += 1
        short = {key for key, count in counts.items() if count < rows}
        if short:
            # N calendar sessions need not supply N observed bars after a halt.
            # Only a newly listed instrument whose entire possible history is
            # shorter may retain the existing policy's history-too-short lane.
            # These source headers already passed the strict membership reader.
            listing_dates: dict[str, date] = {}
            for identity in {
                identity
                for item in derived.session_memberships
                for identity in item.source_observation_ids
            }:
                source = json.loads(objects.read_bytes_by_id(identity))
                if source.get("schema_version") not in {
                    "karkinos.market_universe_snapshot.v2",
                    "karkinos.market_universe_snapshot.v3",
                }:
                    continue
                for member in source.get("member_metadata") or ():
                    symbol = str(member.get("symbol") or "")
                    if not member.get("list_date"):
                        continue
                    listed = date.fromisoformat(str(member["list_date"]))
                    if symbol in listing_dates and listing_dates[symbol] != listed:
                        return blocked("research_original_listing_date_conflict")
                    listing_dates[symbol] = listed
            if any(
                not dates[0] <= listing_dates.get(key.symbol, date.min) <= through
                for key in short
            ):
                return blocked("research_formula_effective_bar_warmup_incomplete")
        return _research_preview_receipts(
            state, kwargs, policy=policy, as_of=as_of, start=dates[0], now=now
        )
    except ResearchDatasetError as exc:
        return blocked(str(exc))
    except (
        KeyError,
        TypeError,
        ValueError,
        OSError,
        DatasetReaderError,
        DatasetManifestError,
        DatasetCatalogError,
        ObjectStoreError,
    ):
        return blocked("research_simulation_market_inputs_unreadable_or_invalid")


def _research_preview_ranked_dataset(
    state, selection, original_id, *, through, minimum, now
):
    """Reopen the selected source's full dated market before evaluating any rank."""
    from data.source_policy import verification_source_policy_for_config
    from server.services.research.research_observation_inputs import (
        read_research_observation_dataset,
        require_observation_dataset_prefix,
    )
    from server.services.strategy_scan.universe.formula_inputs import (
        formula_dataset_cross_section,
    )

    db, scope = state.db, selection.deployment_scope
    root = db.path.resolve().parent / "research"
    catalog, objects = (
        DatasetCatalog(root),
        ContentAddressedObjectStore(root / "objects"),
    )
    original = catalog.get(original_id)
    origin = read_forward_seed_origin(
        db,
        forward_seed_origin_id(
            scope,
            minimum,
            verification_source_policy_for_config(state.config).policy_id,
            start_date=selection.start_date,
            source_dataset_id=original_id
            if original.resolver_policy_id == _EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID
            else None,
        ),
    )
    anchor = (
        catalog.get(origin["source_ref"])
        if origin and origin.get("source_ref")
        else original
    )
    members_policy = scope["deployment_scope_fingerprint"]
    for entry in catalog.list_daily_bar_datasets(
        start_date=anchor.start_date,
        end_date=through,
        cutoff_lte=now,
        resolver_policy_id=anchor.resolver_policy_id,
    ):
        if entry.start_date != anchor.start_date or entry.end_date != through:
            continue
        snapshot = read_daily_bar_dataset_manifest(objects, entry.ref)
        if snapshot.universe_policy_id != members_policy:
            continue
        calendar = [
            row
            for year in range(anchor.start_date.year, through.year + 2)
            if (row := db.get_market_calendar_snapshot_sync(exchange="SSE", year=year))
            is not None
        ]
        selected = tuple(
            InstrumentKey(symbol, InstrumentType.STOCK) for symbol in selection.universe
        )
        read = read_research_observation_dataset(
            objects,
            entry.ref.dataset_id,
            instruments=selected,
            start_date=anchor.start_date,
            now=now,
            calendar_rows=calendar,
            minimum_bars=minimum,
            deployment_scope=scope,
            membership_after=through,
        )
        if read.snapshot.end_date != through or not set(selected) <= set(
            read.snapshot.instruments
        ):
            raise ResearchDatasetError(
                "research_simulation_immutable_dataset_scope_mismatch"
            )
        require_observation_dataset_prefix(
            objects,
            {
                "forward_input": {
                    "dataset_id": anchor.ref.dataset_id,
                    "start_date": anchor.start_date.isoformat(),
                    "end_date": anchor.end_date.isoformat(),
                },
                "source_selection": selection.to_dict(),
            },
            read.snapshot,
            verified_parent=read,
            verified_source=read if anchor.ref == entry.ref else None,
        )
        context = formula_dataset_cross_section(
            objects,
            read.snapshot,
            minimum_history_rows=scope["universe_policy"]["minimum_history_rows"],
            as_of=now,
            deployment_scope=scope,
        )
        return read, context
    raise ResearchDatasetError("research_full_market_warmup_pending")


def _research_preview_receipts(state, kwargs, *, policy, as_of, start, now):
    from data.research_market_data import resolve_daily_bar_receipts
    from server.services.market.market_universe_truth import (
        require_complete_market_universe_snapshot,
    )

    market_store = getattr(state, "ai_shadow_research_qualification_data_store", None)
    if market_store is None:
        raise ResearchDatasetError("research_market_store_unavailable")
    kwargs["market_snapshot"] = require_complete_market_universe_snapshot(
        market_store.get_market_universe_snapshot(trade_date=as_of, as_of=now),
        policy=policy,
        expected_trade_date=as_of,
        available_as_of=now,
    )
    kwargs["receipts"] = resolve_daily_bar_receipts(
        data_store=market_store,
        start_date=start.isoformat(),
        end_date=as_of,
        config=getattr(state, "config", None),
        snapshot=kwargs["market_snapshot"],
    )
    if set(kwargs["trading_dates"]) - {
        str(receipt.get("trade_date") or "") for receipt in kwargs["receipts"]
    }:
        raise ResearchDatasetError("research_market_daily_receipt_window_incomplete")
    return {"kwargs": kwargs, "blockers": []}
