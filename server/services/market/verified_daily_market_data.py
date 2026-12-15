"""Publish verified daily partitions from a versioned source policy."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from core.types import InstrumentKey, InstrumentType
from data.dataset.catalog import DatasetCatalog
from data.dataset.manifest import publish_daily_bar_dataset_manifest
from data.dataset.model import (
    DailyBarDatasetMembership,
    DailyBarDatasetSnapshot,
    DatasetRef,
)
from data.dataset.reader import read_daily_bar_dataset
from data.dataset.resolver import (
    DailyBarDatasetResolverPolicy,
    resolve_daily_bar_dataset,
)
from data.market.contracts import (
    MAX_DAILY_BAR_JOB_INSTRUMENTS,
    MAX_DAILY_BAR_RANGE_JOB_INSTRUMENTS,
    DailyBarProvider,
    DailyBarRequest,
    MarketDataProviderDescriptor,
)
from data.market.cross_source import (
    CrossSourceDailyBarResult,
    CrossSourceDailyBarUnavailableError,
    ingest_cross_source_daily_bars,
    ingest_cross_source_daily_bars_range,
    ingest_single_source_daily_bars,
    range_source_key,
)
from data.market.ingestion import DailyBarIngestionResult
from data.market.provider_requests import (
    ProviderRequestDeferred,
    check_daily_requests,
    daily_request_endpoints,
    deprioritized_endpoints,
    range_progress,
    request_deferral,
)
from data.market.quality import RESEARCH_STRICT_DAILY, MarketQualityDiagnosticKind
from data.market.reconciliation import (
    TENCENT_EASTMONEY_STOCK_RECONCILIATION,
    DailyBarReconciliationPolicy,
    ReconciliationDifferenceKind,
    reconcile_daily_bar_revisions,
)
from data.market.reported_activity import TushareEastmoneyActivity
from data.market.revision import (
    read_market_revision,
    read_market_revision_materialization,
    validate_daily_bar_materialization,
)
from data.market.serving import MarketServingStore
from data.providers.baostock import (
    has_historical_daily_status,
    read_baostock_historical_status,
)
from data.source_policy import (
    MarketDataUseCase,
    MarketSourcePolicy,
    resolve_market_source_policy,
)
from data.source_routing import (
    DailyBarVerificationPair,
    provider_registry_for_config,
    resolve_daily_bar_verification_pairs,
)
from data.storage.objects import ContentAddressedObjectStore
from server.persistence.market_daily_call_budget import (
    MarketDailyProviderBudgetExhausted,
)
from server.services.market.range_progress import remember_sources, restore_source

VERIFIED_DAILY_MARKET_JOB_SCHEMA_VERSION = "karkinos.market_daily_verified_job.v1"
VERIFIED_DAILY_MARKET_RANGE_JOB_SCHEMA_VERSION = "karkinos.market_daily_verified_job.v2"
VERIFIED_DAILY_SOURCE_RESOLUTION_EVENT = "market.daily.source_resolution"
_NORMALIZER_VERSION = "karkinos.market.normalize.v1"
_RESOLVER_POLICY_PREFIX = "karkinos.dataset.pit.verified.daily.v1:"
_SINGLE_SOURCE_RESOLVER_POLICY_PREFIX = "karkinos.dataset.pit.single_source.daily.v1:"


class VerifiedDailyMarketDataError(RuntimeError):
    """Base failure for verified daily publication."""


class VerifiedDailyMarketDataRequestError(VerifiedDailyMarketDataError):
    """A durable job payload is not a valid market-data request."""


@dataclass(frozen=True, slots=True)
class VerifiedDailySourceResolution:
    """Operational trace of source selection; never part of Dataset identity."""

    source_policy_id: str
    outcome: str
    attempted_pairs: tuple[tuple[str, str], ...]
    unavailable_providers: tuple[str, ...] = ()
    selected_pair: tuple[str, str] | None = None
    selected_provider: str | None = None
    provider_attempts: tuple[dict[str, object], ...] = ()

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": "karkinos.market_daily_source_resolution.v1",
            "source_policy_id": self.source_policy_id,
            "outcome": self.outcome,
            "attempted_pairs": [
                {"primary": primary, "comparison": comparison}
                for primary, comparison in self.attempted_pairs
            ],
            "unavailable_providers": list(self.unavailable_providers),
            "selected_pair": (
                None
                if self.selected_pair is None
                else {
                    "primary": self.selected_pair[0],
                    "comparison": self.selected_pair[1],
                }
            ),
            "selected_provider": self.selected_provider,
            "provider_attempts": list(self.provider_attempts),
        }


class VerifiedDailyMarketDataNotPublishable(VerifiedDailyMarketDataError):
    """Evidence was captured but does not authorize a verified dataset."""

    def __init__(
        self,
        code: str,
        *,
        source_resolution: VerifiedDailySourceResolution | None = None,
        failure_evidence_ref: str | None = None,
    ) -> None:
        self.source_resolution = source_resolution
        self.failure_evidence_ref = failure_evidence_ref
        super().__init__(code)


class VerifiedDailyMarketDataUnavailable(VerifiedDailyMarketDataError):
    """Every eligible independent source pair was unavailable for this attempt."""

    def __init__(
        self,
        code: str,
        *,
        source_resolution: VerifiedDailySourceResolution | None = None,
        retry_at: datetime | None = None,
        failure_evidence_ref: str | None = None,
    ) -> None:
        self.source_resolution = source_resolution
        self.retry_at = retry_at
        self.failure_evidence_ref = failure_evidence_ref
        super().__init__(code)


@dataclass(frozen=True, slots=True)
class VerifiedDailyMarketPublication:
    dataset_ref: DatasetRef
    verification_id: str | None
    trade_date: date
    source_policy_id: str
    primary_provider: str
    comparison_provider: str | None
    source_resolution: VerifiedDailySourceResolution
    source_class: str = "verified"

    def __post_init__(self) -> None:
        if self.source_class not in {"verified", "single_source"}:
            raise ValueError("verified_daily_market_publication_source_class_invalid")
        if (self.source_class == "verified") != (self.verification_id is not None):
            raise ValueError("verified_daily_market_publication_verification_mismatch")

    @property
    def dataset_id(self) -> str:
        return self.dataset_ref.dataset_id

    @property
    def result_ref(self) -> str:
        return f"dataset:{self.dataset_id}"


@dataclass(frozen=True, slots=True)
class VerifiedDailyMarketJobRequest:
    trade_date: date
    instruments: tuple[InstrumentKey, ...]
    source_policy_id: str
    calendar_evidence_refs: tuple[str, ...]
    observation_round: str = "post_close.v1"
    range_start_date: date | None = None
    range_end_date: date | None = None
    session_memberships: tuple[
        tuple[date, tuple[InstrumentKey, ...], tuple[str, ...]], ...
    ] = ()

    @property
    def is_range(self) -> bool:
        return self.range_start_date is not None

    def expected_sessions(self) -> tuple[date, ...]:
        return (
            tuple(item[0] for item in self.session_memberships)
            if self.is_range
            else (self.trade_date,)
        )

    def instruments_for_session(self, day: date) -> tuple[InstrumentKey, ...]:
        if not self.is_range:
            return self.instruments if day == self.trade_date else ()
        return next(
            (item[1] for item in self.session_memberships if item[0] == day), ()
        )

    def calendar_refs_for_session(self, day: date) -> tuple[str, ...]:
        if not self.is_range:
            return self.calendar_evidence_refs if day == self.trade_date else ()
        return next(
            (item[2] for item in self.session_memberships if item[0] == day), ()
        )

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> VerifiedDailyMarketJobRequest:
        if not isinstance(payload, Mapping):
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_payload_invalid"
            )
        version = payload.get("schema_version")
        if version not in (
            VERIFIED_DAILY_MARKET_JOB_SCHEMA_VERSION,
            VERIFIED_DAILY_MARKET_RANGE_JOB_SCHEMA_VERSION,
        ):
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_schema_unsupported"
            )
        try:
            trade_date = date.fromisoformat(str(payload["trade_date"]))
        except (KeyError, ValueError, TypeError) as exc:
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_trade_date_invalid"
            ) from exc

        raw_instruments = payload.get("instruments")
        if not isinstance(raw_instruments, list) or not raw_instruments:
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_instruments_invalid"
            )
        maximum_instruments = (
            MAX_DAILY_BAR_RANGE_JOB_INSTRUMENTS
            if version == VERIFIED_DAILY_MARKET_RANGE_JOB_SCHEMA_VERSION
            else MAX_DAILY_BAR_JOB_INSTRUMENTS
        )
        if len(raw_instruments) > maximum_instruments:
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_job_batch_exceeded"
            )
        instruments: list[InstrumentKey] = []
        seen: set[InstrumentKey] = set()
        for raw in raw_instruments:
            if not isinstance(raw, Mapping):
                raise VerifiedDailyMarketDataRequestError(
                    "verified_daily_market_instrument_invalid"
                )
            try:
                instrument = InstrumentKey(
                    str(raw["symbol"]),
                    InstrumentType(str(raw["instrument_type"])),
                )
            except (KeyError, TypeError, ValueError) as exc:
                raise VerifiedDailyMarketDataRequestError(
                    "verified_daily_market_instrument_invalid"
                ) from exc
            if instrument.instrument_type not in {
                InstrumentType.STOCK,
                InstrumentType.ETF,
            }:
                raise VerifiedDailyMarketDataRequestError(
                    "verified_daily_market_instrument_type_unsupported"
                )
            if instrument in seen:
                raise VerifiedDailyMarketDataRequestError(
                    "verified_daily_market_instrument_duplicate"
                )
            seen.add(instrument)
            instruments.append(instrument)

        source_policy_id = str(payload.get("source_policy_id") or "").strip()
        if not source_policy_id:
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_source_policy_missing"
            )
        # Resolve now so an unknown policy fails before any provider I/O.
        resolve_market_source_policy(source_policy_id)

        raw_refs = payload.get("calendar_evidence_refs")
        if not isinstance(raw_refs, list) or not raw_refs:
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_calendar_evidence_missing"
            )
        refs = tuple(str(item).strip() for item in raw_refs)
        if any(not item for item in refs) or len(set(refs)) != len(refs):
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_calendar_evidence_invalid"
            )

        observation_round = str(
            payload.get("observation_round") or "post_close.v1"
        ).strip()
        if not observation_round:
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_observation_round_invalid"
            )

        range_fields: dict[str, Any] = {}
        if version == VERIFIED_DAILY_MARKET_RANGE_JOB_SCHEMA_VERSION:
            range_fields = _read_range_fields(
                payload, tuple(instruments), refs, trade_date
            )
        elif any(
            key in payload
            for key in ("range_start_date", "range_end_date", "session_memberships")
        ):
            raise VerifiedDailyMarketDataRequestError(
                "verified_daily_market_range_schema_required"
            )

        return cls(
            trade_date=trade_date,
            instruments=tuple(
                sorted(
                    instruments,
                    key=lambda item: (
                        item.instrument_type.value,
                        item.symbol,
                    ),
                )
            ),
            source_policy_id=source_policy_id,
            calendar_evidence_refs=refs,
            observation_round=observation_round,
            **range_fields,
        )

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "schema_version": VERIFIED_DAILY_MARKET_JOB_SCHEMA_VERSION,
            "trade_date": self.trade_date.isoformat(),
            "instruments": [
                {
                    "symbol": item.symbol,
                    "instrument_type": item.instrument_type.value,
                }
                for item in self.instruments
            ],
            "source_policy_id": self.source_policy_id,
            "calendar_evidence_refs": list(self.calendar_evidence_refs),
            "observation_round": self.observation_round,
        }
        if self.is_range:
            assert self.range_start_date is not None and self.range_end_date is not None
            payload.update(
                schema_version=VERIFIED_DAILY_MARKET_RANGE_JOB_SCHEMA_VERSION,
                range_start_date=self.range_start_date.isoformat(),
                range_end_date=self.range_end_date.isoformat(),
                session_memberships=[
                    {
                        "trade_date": day.isoformat(),
                        "instruments": [
                            {
                                "symbol": key.symbol,
                                "instrument_type": key.instrument_type.value,
                            }
                            for key in instruments
                        ],
                        "calendar_evidence_refs": list(refs),
                    }
                    for day, instruments, refs in self.session_memberships
                ],
            )
        return payload


def _read_range_fields(
    payload: Mapping[str, Any],
    instruments: tuple[InstrumentKey, ...],
    refs: tuple[str, ...],
    trade_date: date,
) -> dict[str, Any]:
    try:
        start = date.fromisoformat(payload["range_start_date"])
        end = date.fromisoformat(payload["range_end_date"])
        rows = payload["session_memberships"]
        if (
            not start <= end == trade_date
            or (end - start).days >= 3653
            or not isinstance(rows, list)
            or not 1 <= len(rows) <= 2000
        ):
            raise ValueError()
        memberships = []
        seen = set()
        observed: set[InstrumentKey] = set()
        for row in rows:
            day = date.fromisoformat(row["trade_date"])
            raw = row["instruments"]
            evidence = row["calendar_evidence_refs"]
            if (
                day in seen
                or not start <= day <= end
                or not isinstance(raw, list)
                or not isinstance(evidence, list)
                or not evidence
                or any(not isinstance(ref, str) or not ref.strip() for ref in evidence)
            ):
                raise ValueError()
            members = tuple(
                InstrumentKey(
                    str(item["symbol"]), InstrumentType(str(item["instrument_type"]))
                )
                for item in raw
            )
            if (
                len(set(members)) != len(members)
                or not set(members) <= set(instruments)
                or len(set(evidence)) != len(evidence)
                or not set(evidence) <= set(refs)
            ):
                raise ValueError()
            seen.add(day)
            observed.update(members)
            memberships.append(
                (
                    day,
                    tuple(sorted(members, key=lambda key: key.storage_tuple())),
                    tuple(evidence),
                )
            )
        memberships.sort(key=lambda item: item[0])
        if (
            memberships[0][0] != start
            or memberships[-1][0] != end
            or observed != set(instruments)
            or {ref for _, _, evidence in memberships for ref in evidence} != set(refs)
        ):
            raise ValueError()
    except (KeyError, TypeError, ValueError) as exc:
        raise VerifiedDailyMarketDataRequestError(
            "verified_daily_market_range_payload_invalid"
        ) from exc
    return {
        "range_start_date": start,
        "range_end_date": end,
        "session_memberships": tuple(memberships),
    }


def _prioritize_available_pairs(pairs, request):
    """Only reorder complete eligible pairs before the first request."""
    if len(pairs) < 2:
        return pairs
    endpoints = {
        provider.descriptor.provider: daily_request_endpoints(
            provider.descriptor, request
        )
        for pair in pairs
        for provider in (pair.primary, pair.comparison)
    }
    low = deprioritized_endpoints(set().union(*endpoints.values()))
    if not low:
        return pairs
    return tuple(
        sorted(
            pairs,
            key=lambda pair: sum(
                bool(low & endpoints[name])
                for name in (pair.primary_name, pair.comparison_name)
            ),
        )
    )


class VerifiedDailyMarketDataService:
    """Build verified evidence first, then publish only behind a fencing guard."""

    def __init__(self, root: str | Path, config: object) -> None:
        self.root = Path(root).resolve()
        self._config = config
        # Only failed range work is retained, and only in this worker process.
        self._retry_sources: OrderedDict[
            VerifiedDailyMarketJobRequest,
            dict[tuple[object, ...], tuple[DailyBarIngestionResult, ...]],
        ] = OrderedDict()

    def run(
        self,
        payload: Mapping[str, Any],
        *,
        checked_at: datetime | None = None,
        before_publish: Callable[[], None] | None = None,
        before_provider_fetch: Callable[[MarketDataProviderDescriptor], None]
        | None = None,
        publication_guard: Callable[[Callable[[], None]], None] | None = None,
    ) -> VerifiedDailyMarketPublication:
        attempts: list[dict[str, object]] = []
        budget_resets: list[datetime] = []

        def before_fetch(descriptor: MarketDataProviderDescriptor) -> None:
            attempt: dict[str, object] = {
                "provider": descriptor.provider,
                "upstream_group": descriptor.upstream_group,
                "outcome": "fetch_requested",
            }
            attempts.append(attempt)
            if before_provider_fetch is None:
                return
            try:
                before_provider_fetch(descriptor)
            except MarketDailyProviderBudgetExhausted as exc:
                attempt.update(
                    outcome="budget_exhausted",
                    used=exc.used,
                    limit=exc.limit,
                    available_at=exc.available_at.isoformat(),
                )
                budget_resets.append(exc.available_at)
                raise CrossSourceDailyBarUnavailableError(
                    descriptor.provider, "budget_exhausted"
                ) from exc

        try:
            publication = self._run(
                payload,
                checked_at=checked_at,
                before_publish=before_publish,
                before_provider_fetch=before_fetch,
                publication_guard=publication_guard,
                provider_attempts=attempts,
            )
        except Exception as exc:
            # A later parse/integrity failure must retain earlier budget skips
            # and captures too, without changing its original failure type.
            resolution = getattr(exc, "source_resolution", None)
            if not isinstance(resolution, VerifiedDailySourceResolution):
                resolution = VerifiedDailySourceResolution(
                    str(payload.get("source_policy_id", "")), "quality_blocked", ()
                )
            setattr(
                exc,
                "source_resolution",
                replace(resolution, provider_attempts=tuple(attempts)),
            )
            if isinstance(exc, VerifiedDailyMarketDataUnavailable):
                budget_resets.extend(
                    datetime.fromisoformat(str(a["retry_at"]))
                    for a in attempts
                    if a.get("retry_at")
                )
                if budget_resets:
                    exc.retry_at = min(budget_resets)
            raise
        selected = publication.source_resolution.selected_pair or ()
        selected_by_date: dict[object, list[dict[str, object]]] = {}
        for source in attempts:
            if source["provider"] in selected and "materialization_id" in source:
                selected_by_date.setdefault(source["trade_date"], []).append(
                    {
                        key: source[key]
                        for key in ("provider", "capture_id", "materialization_id")
                    }
                )
        for attempt in tuple(attempts):
            if not attempt.get("missing_instruments"):
                continue
            attempts.append(
                {
                    "provider": attempt["provider"],
                    "outcome": "missing_records_completed",
                    "capture_id": attempt["capture_id"],
                    "trade_date": attempt["trade_date"],
                    "instruments": attempt["missing_instruments"],
                    "selected_sources": selected_by_date[attempt["trade_date"]],
                }
            )
        return replace(
            publication,
            source_resolution=replace(
                publication.source_resolution, provider_attempts=tuple(attempts)
            ),
        )

    def _run(
        self,
        payload: Mapping[str, Any],
        *,
        checked_at: datetime | None,
        before_publish: Callable[[], None] | None,
        before_provider_fetch: Callable[[MarketDataProviderDescriptor], None],
        publication_guard: Callable[[Callable[[], None]], None] | None,
        provider_attempts: list[dict[str, object]],
    ) -> VerifiedDailyMarketPublication:
        request = VerifiedDailyMarketJobRequest.from_payload(payload)
        checked_at = _utc_now(checked_at) if checked_at is not None else None
        if request.is_range:
            return self._run_range(
                request,
                checked_at=checked_at,
                before_publish=before_publish,
                before_provider_fetch=before_provider_fetch,
                publication_guard=publication_guard,
                provider_attempts=provider_attempts,
            )

        daily_request = DailyBarRequest(
            request.instruments,
            request.trade_date,
            request.trade_date,
        )
        policy = resolve_market_source_policy(request.source_policy_id)
        registry = provider_registry_for_config(self._config, include_tdx=False)
        pairs = resolve_daily_bar_verification_pairs(
            policy,
            registry,
            daily_request,
        )

        store = ContentAddressedObjectStore(self.root / "objects")
        evidence: CrossSourceDailyBarResult | None = None
        selected_pair = None
        pairs = _prioritize_available_pairs(pairs, daily_request)
        unavailable_providers: set[str] = set()
        attempted_pairs: list[tuple[str, str]] = []
        ingestion_cache: dict[tuple[object, ...], DailyBarIngestionResult] = {}
        missing_failure = None
        for pair in pairs:
            if {
                pair.primary_name,
                pair.comparison_name,
            } & unavailable_providers:
                continue
            attempted_pairs.append((pair.primary_name, pair.comparison_name))
            try:
                for provider in (pair.primary, pair.comparison):
                    if not any(
                        row.capture.provider == provider.descriptor.provider
                        for row in ingestion_cache.values()
                    ):
                        _check_endpoint_availability(provider.descriptor, daily_request)
                candidate_evidence = ingest_cross_source_daily_bars(
                    pair.primary,
                    pair.comparison,
                    store,
                    request=daily_request,
                    quality_policy=RESEARCH_STRICT_DAILY,
                    normalizer_version=_NORMALIZER_VERSION,
                    reconciliation_policy=pair.reconciliation_policy,
                    checked_at=checked_at,
                    before_fetch=before_provider_fetch,
                    ingestion_cache=ingestion_cache,
                )
            except CrossSourceDailyBarUnavailableError as exc:
                _record_unavailable(store, exc, provider_attempts)
                unavailable_providers.add(exc.provider)
                continue
            finally:
                _record_ingestions(ingestion_cache.values(), provider_attempts)

            if not candidate_evidence.eligible_for_verified_dataset:
                code = _fallback_blocker(
                    store, candidate_evidence, pair.reconciliation_policy
                )
                if code is None:
                    missing_failure = candidate_evidence
                    continue
                outcome = "quality_blocked" if "conflict" not in code else "conflict"
                raise VerifiedDailyMarketDataNotPublishable(
                    code,
                    failure_evidence_ref=_not_publishable_evidence_ref(
                        candidate_evidence
                    ),
                    source_resolution=VerifiedDailySourceResolution(
                        source_policy_id=policy.policy_id,
                        outcome=outcome,
                        attempted_pairs=tuple(attempted_pairs),
                        unavailable_providers=tuple(sorted(unavailable_providers)),
                        selected_pair=(pair.primary_name, pair.comparison_name),
                    ),
                )
            evidence = candidate_evidence
            selected_pair = pair
            break

        if evidence is None or selected_pair is None:
            _record_unpaired_sources(pairs, provider_attempts)
            if missing_failure is not None:
                resolution = VerifiedDailySourceResolution(
                    policy.policy_id,
                    "missing_data",
                    tuple(attempted_pairs),
                    tuple(sorted(unavailable_providers)),
                )
                _raise_missing_failure(missing_failure, resolution, provider_attempts)
            single_source = self._publish_single_source(
                request,
                daily_request=daily_request,
                policy=policy,
                pairs=pairs,
                store=store,
                checked_at=checked_at,
                unavailable_providers=unavailable_providers,
                attempted_pairs=attempted_pairs,
                ingestion_cache=ingestion_cache,
                before_publish=before_publish,
                before_provider_fetch=before_provider_fetch,
                publication_guard=publication_guard,
            )
            if single_source is not None:
                return single_source
            unavailable = ",".join(sorted(unavailable_providers)) or "unknown"
            raise VerifiedDailyMarketDataUnavailable(
                f"verified_daily_market_sources_unavailable:{unavailable}",
                source_resolution=VerifiedDailySourceResolution(
                    source_policy_id=policy.policy_id,
                    outcome="unavailable",
                    attempted_pairs=tuple(attempted_pairs),
                    unavailable_providers=tuple(sorted(unavailable_providers)),
                ),
            )
        assert evidence.verification is not None
        pair = selected_pair
        verified_at = evidence.verification.checked_at

        candidates = evidence.resolution_candidates()
        resolver_policy = DailyBarDatasetResolverPolicy(
            policy_id=verified_daily_resolver_policy_id(policy.policy_id),
            provider_priority=(pair.primary_name, pair.comparison_name),
            required_quality_policy_id=RESEARCH_STRICT_DAILY.policy_id,
        )
        cutoff = max(
            evidence.primary.capture.completed_at,
            evidence.comparison.capture.completed_at,
            verified_at,
        )
        snapshot = resolve_daily_bar_dataset(
            store,
            candidates=candidates,
            start_date=request.trade_date,
            end_date=request.trade_date,
            cutoff=cutoff,
            instruments=request.instruments,
            expected_partition_dates=(request.trade_date,),
            policy=resolver_policy,
        )
        if not snapshot.verification_bound:
            raise VerifiedDailyMarketDataNotPublishable(
                "verified_daily_market_dataset_not_verification_bound"
            )

        dataset_ref = publish_daily_bar_dataset_manifest(store, snapshot)
        # Re-read from immutable truth before making any mutable projection visible.
        replayed = read_daily_bar_dataset(store, dataset_ref)
        if replayed.snapshot != snapshot:
            raise VerifiedDailyMarketDataError(
                "verified_daily_market_dataset_replay_mismatch"
            )

        if before_publish is not None:
            before_publish()

        def publish() -> None:
            DatasetCatalog(self.root).register(
                store, dataset_ref, registered_at=verified_at
            )
            selected = _selected_candidate(evidence, snapshot.partitions[0].provider)
            MarketServingStore(self.root).apply_daily_bar_revision(
                store,
                revision=selected.revision,
                materialization=selected.materialization,
            )

        if publication_guard is None:
            publish()
        else:
            publication_guard(publish)

        return VerifiedDailyMarketPublication(
            dataset_ref=dataset_ref,
            verification_id=evidence.verification.verification_id,
            trade_date=request.trade_date,
            source_policy_id=policy.policy_id,
            primary_provider=pair.primary_name,
            comparison_provider=pair.comparison_name,
            source_resolution=VerifiedDailySourceResolution(
                source_policy_id=policy.policy_id,
                outcome="matched",
                attempted_pairs=tuple(attempted_pairs),
                unavailable_providers=tuple(sorted(unavailable_providers)),
                selected_pair=(pair.primary_name, pair.comparison_name),
            ),
        )

    def _publish_single_source(
        self,
        request: VerifiedDailyMarketJobRequest,
        *,
        daily_request: DailyBarRequest,
        policy: MarketSourcePolicy,
        pairs: tuple[DailyBarVerificationPair, ...],
        store: ContentAddressedObjectStore,
        checked_at: datetime | None,
        unavailable_providers: set[str],
        attempted_pairs: list[tuple[str, str]],
        ingestion_cache: dict[tuple[object, ...], DailyBarIngestionResult],
        before_publish: Callable[[], None] | None,
        before_provider_fetch: Callable[[MarketDataProviderDescriptor], None] | None,
        publication_guard: Callable[[Callable[[], None]], None] | None,
    ) -> VerifiedDailyMarketPublication | None:
        """Publish the labelled single-source class when policy explicitly allows it.

        Disagreement between two live sources has already raised before this
        point: this path only covers sources that could not produce an
        observation at all, and it records no agreement claim.
        """
        route = policy.route(MarketDataUseCase.DAILY_BARS)
        if not route.single_source_allowed:
            return None
        providers: dict[str, DailyBarProvider] = {}
        for pair in pairs:
            providers.setdefault(pair.primary_name, pair.primary)
            providers.setdefault(pair.comparison_name, pair.comparison)
        selected = None
        selected_provider = None
        for name in route.candidates:
            provider = providers.get(name)
            if provider is None or name in unavailable_providers:
                continue
            try:
                selected = ingest_single_source_daily_bars(
                    provider,
                    store,
                    request=daily_request,
                    quality_policy=RESEARCH_STRICT_DAILY,
                    normalizer_version=_NORMALIZER_VERSION,
                    checked_at=checked_at,
                    before_fetch=before_provider_fetch,
                    ingestion_cache=ingestion_cache,
                )
            except CrossSourceDailyBarUnavailableError as exc:
                unavailable_providers.add(exc.provider)
                continue
            selected_provider = name
            break
        if selected is None or selected_provider is None:
            return None
        if not selected.eligible_for_single_source_dataset:
            raise VerifiedDailyMarketDataNotPublishable(
                "verified_daily_market_single_source_quality_blocked",
                failure_evidence_ref=f"quality:{selected.quality.quality_id}",
                source_resolution=VerifiedDailySourceResolution(
                    source_policy_id=policy.policy_id,
                    outcome="single_source_blocked",
                    attempted_pairs=tuple(attempted_pairs),
                    unavailable_providers=tuple(sorted(unavailable_providers)),
                    selected_provider=selected_provider,
                ),
            )
        cutoff = selected.ingestion.capture.completed_at
        if checked_at is not None and checked_at > cutoff:
            cutoff = checked_at
        resolver_policy = DailyBarDatasetResolverPolicy(
            policy_id=single_source_daily_resolver_policy_id(policy.policy_id),
            provider_priority=(selected_provider,),
            required_quality_policy_id=RESEARCH_STRICT_DAILY.policy_id,
            verification_required=False,
        )
        snapshot = resolve_daily_bar_dataset(
            store,
            candidates=selected.resolution_candidates(),
            start_date=request.trade_date,
            end_date=request.trade_date,
            cutoff=cutoff,
            instruments=request.instruments,
            expected_partition_dates=(request.trade_date,),
            policy=resolver_policy,
        )
        if snapshot.source_class != "single_source":
            raise VerifiedDailyMarketDataError(
                "verified_daily_market_single_source_class_mismatch"
            )

        dataset_ref = publish_daily_bar_dataset_manifest(store, snapshot)
        replayed = read_daily_bar_dataset(store, dataset_ref)
        if replayed.snapshot != snapshot:
            raise VerifiedDailyMarketDataError(
                "verified_daily_market_dataset_replay_mismatch"
            )
        if before_publish is not None:
            before_publish()

        def publish() -> None:
            DatasetCatalog(self.root).register(store, dataset_ref, registered_at=cutoff)
            MarketServingStore(self.root).apply_daily_bar_revision(
                store,
                revision=selected.ingestion.revision,
                materialization=selected.ingestion.materialization,
            )

        if publication_guard is None:
            publish()
        else:
            publication_guard(publish)
        return VerifiedDailyMarketPublication(
            dataset_ref=dataset_ref,
            verification_id=None,
            trade_date=request.trade_date,
            source_policy_id=policy.policy_id,
            primary_provider=selected_provider,
            comparison_provider=None,
            source_resolution=VerifiedDailySourceResolution(
                source_policy_id=policy.policy_id,
                outcome="single_source",
                attempted_pairs=tuple(attempted_pairs),
                unavailable_providers=tuple(sorted(unavailable_providers)),
                selected_provider=selected_provider,
            ),
            source_class="single_source",
        )

    def _resume_range_sources(self, request, store, checked_at):
        sources = self._retry_sources.pop(request, {})
        now = _utc_now(checked_at)
        for key, rows in list(sources.items()):
            if not rows or any(
                not row.eligible_for_dataset_publication
                or row.quality.checked_at > now
                or not timedelta(0)
                <= now - row.capture.completed_at
                < timedelta(days=1)
                for row in rows
            ):
                del sources[key]
                continue
            # The cache is an I/O optimization, never a verification result.
            # Reopen immutable lineage before allowing another independent fetch.
            for item in rows:
                revision = read_market_revision(store, item.revision.ref)
                materialization = read_market_revision_materialization(
                    store, item.materialization.manifest_ref
                )
                if revision != item.revision or materialization != item.materialization:
                    raise ValueError("range_retry_materialization_conflict")
                validate_daily_bar_materialization(
                    store, revision=revision, materialization=materialization
                )
        return sources

    def _run_range(
        self,
        request: VerifiedDailyMarketJobRequest,
        *,
        checked_at: datetime | None,
        before_publish: Callable[[], None] | None,
        before_provider_fetch: Callable[[MarketDataProviderDescriptor], None] | None,
        publication_guard: Callable[[Callable[[], None]], None] | None,
        provider_attempts: list[dict[str, object]],
    ) -> VerifiedDailyMarketPublication:
        """Capture a historical range once per source; retain daily verification.

        Memberships are an explicit transport projection, with no historical
        availability claim. Each materialization retains the real range capture.
        """
        assert (
            request.range_start_date is not None and request.range_end_date is not None
        )
        daily_request = DailyBarRequest(
            request.instruments, request.range_start_date, request.range_end_date
        )
        expected = {
            day: members for day, members, _ in request.session_memberships if members
        }
        policy = resolve_market_source_policy(request.source_policy_id)
        pairs = resolve_daily_bar_verification_pairs(
            policy,
            provider_registry_for_config(self._config, include_tdx=False),
            daily_request,
        )
        store = ContentAddressedObjectStore(self.root / "objects")
        pairs = _prioritize_available_pairs(pairs, daily_request)
        unavailable: set[str] = set()
        attempted: list[tuple[str, str]] = []
        evidence_rows: tuple[CrossSourceDailyBarResult, ...] = ()
        selected_pair = None
        missing_failure = None
        # Worker checkpoints are fenced by job identity (including grant and generation).
        # The small in-memory cache is only for non-worker callers.
        durable = range_progress.get() is not None
        ingestion_cache = (
            {} if durable else self._resume_range_sources(request, store, checked_at)
        )
        reopened = set()

        def before_fetch(descriptor):
            remember_sources(ingestion_cache, checked_at)
            before_provider_fetch(descriptor)

        for pair in pairs:
            if {pair.primary_name, pair.comparison_name} & unavailable:
                continue
            attempted.append((pair.primary_name, pair.comparison_name))
            try:
                for provider in (pair.primary, pair.comparison):
                    descriptor = provider.descriptor
                    key = range_source_key(
                        store,
                        descriptor,
                        daily_request,
                        RESEARCH_STRICT_DAILY,
                        _NORMALIZER_VERSION,
                        checked_at,
                        expected,
                    )
                    if durable and key not in reopened:
                        reopened.add(key)
                        restored = restore_source(
                            store,
                            descriptor,
                            daily_request,
                            expected,
                            _NORMALIZER_VERSION,
                            checked_at,
                        )
                        if restored is not None:
                            ingestion_cache[key] = restored
                    if key not in ingestion_cache:
                        _check_endpoint_availability(descriptor, daily_request)
                rows = ingest_cross_source_daily_bars_range(
                    pair.primary,
                    pair.comparison,
                    store,
                    request=daily_request,
                    expected_sessions=expected,
                    quality_policy=RESEARCH_STRICT_DAILY,
                    normalizer_version=_NORMALIZER_VERSION,
                    reconciliation_policy=pair.reconciliation_policy,
                    checked_at=checked_at,
                    before_fetch=before_fetch,
                    ingestion_cache=ingestion_cache,
                )
            except CrossSourceDailyBarUnavailableError as exc:
                _record_unavailable(store, exc, provider_attempts)
                unavailable.add(exc.provider)
                continue
            finally:
                remember_sources(ingestion_cache, checked_at)
                _record_ingestions(
                    (item for source in ingestion_cache.values() for item in source),
                    provider_attempts,
                )
            failure = None
            pair_missing = None
            for row in rows:
                if row.eligible_for_verified_dataset:
                    continue
                code = _fallback_blocker(store, row, pair.reconciliation_policy)
                if code is None:
                    pair_missing = row
                    continue
                if failure is None or code != "verified_daily_market_quality_blocked":
                    failure = code, row
                if code != "verified_daily_market_quality_blocked":
                    break  # An earlier coverage gap cannot hide a later conflict.
            if failure is not None:
                code, failed = failure
                raise VerifiedDailyMarketDataNotPublishable(
                    code,
                    failure_evidence_ref=_not_publishable_evidence_ref(failed),
                    source_resolution=VerifiedDailySourceResolution(
                        policy.policy_id,
                        "quality_blocked" if "conflict" not in code else "conflict",
                        tuple(attempted),
                        tuple(sorted(unavailable)),
                        (pair.primary_name, pair.comparison_name),
                    ),
                )
            if pair_missing is not None:
                missing_failure = pair_missing
                continue
            evidence_rows, selected_pair = rows, pair
            break
        if not evidence_rows or selected_pair is None:
            _record_unpaired_sources(pairs, provider_attempts)
            if (
                not durable
                and ingestion_cache
                and unavailable
                and missing_failure is None
            ):
                self._retry_sources[request] = ingestion_cache
                while len(self._retry_sources) > 16:
                    self._retry_sources.popitem(last=False)
            if missing_failure is not None:
                _raise_missing_failure(
                    missing_failure,
                    VerifiedDailySourceResolution(
                        policy.policy_id,
                        "missing_data",
                        tuple(attempted),
                        tuple(sorted(unavailable)),
                    ),
                    provider_attempts,
                )
            if policy.route(MarketDataUseCase.DAILY_BARS).single_source_allowed:
                # Single-source composition for ranges is a deliberate phase-2
                # gap: publish nothing rather than a partially labelled range.
                raise VerifiedDailyMarketDataUnavailable(
                    "verified_daily_market_single_source_range_unsupported",
                    source_resolution=VerifiedDailySourceResolution(
                        policy.policy_id,
                        "single_source_unsupported",
                        tuple(attempted),
                        tuple(sorted(unavailable)),
                    ),
                )
            raise VerifiedDailyMarketDataUnavailable(
                "verified_daily_market_sources_unavailable:"
                + (",".join(sorted(unavailable)) or "unknown"),
                source_resolution=VerifiedDailySourceResolution(
                    policy.policy_id,
                    "unavailable",
                    tuple(attempted),
                    tuple(sorted(unavailable)),
                ),
            )
        return self._publish_range_evidence(
            request,
            store=store,
            expected=expected,
            evidence_rows=evidence_rows,
            pair=selected_pair,
            source_policy_id=policy.policy_id,
            source_resolution=VerifiedDailySourceResolution(
                policy.policy_id,
                "matched",
                tuple(attempted),
                tuple(sorted(unavailable)),
                (selected_pair.primary_name, selected_pair.comparison_name),
            ),
            before_publish=before_publish,
            publication_guard=publication_guard,
        )

    def reverify_captured_range(
        self,
        payload: Mapping[str, Any],
        *,
        verification_ids: tuple[str, ...],
        checked_at: datetime,
        reported_activity: Mapping[date, TushareEastmoneyActivity] | None = None,
        tencent_eastmoney_reported_amount: bool = False,
        before_publish: Callable[[], None] | None = None,
        publication_guard: Callable[[Callable[[], None]], None] | None = None,
    ) -> VerifiedDailyMarketPublication:
        """Re-evaluate original daily or range captures, with no provider I/O."""
        from data.market.cross_source import reverify_captured_daily_bar_evidence
        from data.market.verification_evidence import read_market_verification_evidence

        request = VerifiedDailyMarketJobRequest.from_payload(payload)
        if not verification_ids:
            raise VerifiedDailyMarketDataRequestError(
                "captured_reverification_evidence_required"
            )
        daily_request = DailyBarRequest(
            request.instruments,
            request.range_start_date or request.trade_date,
            request.range_end_date or request.trade_date,
        )
        expected = {
            day: members
            for day in request.expected_sessions()
            if (members := request.instruments_for_session(day))
        }
        policy = resolve_market_source_policy(request.source_policy_id)
        store = ContentAddressedObjectStore(self.root / "objects")
        original = read_market_verification_evidence(
            store, store.resolve_ref(verification_ids[0])
        )
        pairs = resolve_daily_bar_verification_pairs(
            policy,
            provider_registry_for_config(self._config, include_tdx=False),
            daily_request,
        )
        pair = next(
            (
                candidate
                for candidate in pairs
                if (candidate.primary_name, candidate.comparison_name)
                == (
                    original.report.primary_provider,
                    original.report.comparison_provider,
                )
            ),
            None,
        )
        if pair is None:
            raise VerifiedDailyMarketDataRequestError(
                "captured_reverification_pair_not_allowed"
            )
        if tencent_eastmoney_reported_amount:
            if {pair.primary_name, pair.comparison_name} != {
                "akshare_tencent",
                "akshare",
            }:
                raise VerifiedDailyMarketDataRequestError(
                    "captured_reverification_pair_not_allowed"
                )
            pair = replace(
                pair, reconciliation_policy=TENCENT_EASTMONEY_STOCK_RECONCILIATION
            )
        rows = reverify_captured_daily_bar_evidence(
            store,
            verification_ids=verification_ids,
            request=daily_request,
            expected_sessions=expected,
            primary_descriptor=pair.primary.descriptor,
            comparison_descriptor=pair.comparison.descriptor,
            reconciliation_policy=pair.reconciliation_policy,
            checked_at=_utc_now(checked_at),
            reported_activity=reported_activity,
        )
        for row in rows:
            if not row.eligible_for_verified_dataset:
                raise VerifiedDailyMarketDataNotPublishable(
                    _not_publishable_code(store, row),
                    failure_evidence_ref=_not_publishable_evidence_ref(row),
                )
        return self._publish_range_evidence(
            request,
            store=store,
            expected=expected,
            evidence_rows=rows,
            pair=pair,
            source_policy_id=policy.policy_id,
            source_resolution=VerifiedDailySourceResolution(
                policy.policy_id,
                "captured_reverified",
                (),
                (),
                (pair.primary_name, pair.comparison_name),
            ),
            before_publish=before_publish,
            publication_guard=publication_guard,
        )

    def _publish_range_evidence(
        self,
        request,
        *,
        store,
        expected,
        evidence_rows,
        pair,
        source_policy_id,
        source_resolution,
        before_publish,
        publication_guard,
    ):
        if len(evidence_rows) != len(expected):
            raise VerifiedDailyMarketDataError(
                "verified_daily_market_range_coverage_mismatch"
            )
        resolver_policy = DailyBarDatasetResolverPolicy(
            policy_id=verified_daily_resolver_policy_id(source_policy_id),
            provider_priority=(pair.primary_name, pair.comparison_name),
            required_quality_policy_id=RESEARCH_STRICT_DAILY.policy_id,
        )
        snapshots = []
        for (day, members), evidence in zip(
            expected.items(), evidence_rows, strict=True
        ):
            assert evidence.verification is not None
            cutoff = max(
                evidence.primary.capture.completed_at,
                evidence.comparison.capture.completed_at,
                evidence.verification.checked_at,
            )
            snapshot = resolve_daily_bar_dataset(
                store,
                candidates=evidence.resolution_candidates(),
                start_date=day,
                end_date=day,
                cutoff=cutoff,
                instruments=members,
                expected_partition_dates=(day,),
                policy=resolver_policy,
            )
            if not snapshot.verification_bound:
                raise VerifiedDailyMarketDataNotPublishable(
                    "verified_daily_market_dataset_not_verification_bound"
                )
            snapshots.append(snapshot)
        snapshot = DailyBarDatasetSnapshot(
            start_date=snapshots[0].start_date,
            end_date=snapshots[-1].end_date,
            cutoff=max(item.cutoff for item in snapshots),
            instruments=request.instruments,
            resolver_policy_id=resolver_policy.policy_id,
            market_schema_version=snapshots[0].market_schema_version,
            partitions=tuple(
                replace(item.partitions[0], instruments=item.instruments)
                for item in snapshots
            ),
            session_memberships=tuple(
                DailyBarDatasetMembership(
                    item.start_date, item.instruments, item.cutoff
                )
                for item in snapshots
            ),
            universe_policy_id="karkinos.dataset.verified_range_projection.v1",
        )
        ref = publish_daily_bar_dataset_manifest(store, snapshot)
        if read_daily_bar_dataset(store, ref).snapshot != snapshot:
            raise VerifiedDailyMarketDataError(
                "verified_daily_market_dataset_replay_mismatch"
            )
        if before_publish is not None:
            before_publish()

        def publish() -> None:
            DatasetCatalog(self.root).register(
                store, ref, registered_at=snapshot.cutoff
            )
            serving = MarketServingStore(self.root)
            for daily, evidence in zip(snapshots, evidence_rows, strict=True):
                selected = _selected_candidate(evidence, daily.partitions[0].provider)
                serving.apply_daily_bar_revision(
                    store,
                    revision=selected.revision,
                    materialization=selected.materialization,
                )

        if publication_guard is None:
            publish()
        else:
            publication_guard(publish)
        assert evidence_rows[-1].verification is not None
        return VerifiedDailyMarketPublication(
            dataset_ref=ref,
            verification_id=evidence_rows[-1].verification.verification_id,
            trade_date=request.trade_date,
            source_policy_id=source_policy_id,
            primary_provider=pair.primary_name,
            comparison_provider=pair.comparison_name,
            source_resolution=source_resolution,
        )


def _selected_candidate(
    evidence: CrossSourceDailyBarResult,
    provider: str,
):
    if evidence.primary.revision.provider == provider:
        return evidence.primary
    if evidence.comparison.revision.provider == provider:
        return evidence.comparison
    raise VerifiedDailyMarketDataError(
        "verified_daily_market_selected_provider_missing"
    )


def verified_daily_resolver_policy_id(source_policy_id: str) -> str:
    return _RESOLVER_POLICY_PREFIX + source_policy_id


def reported_activity_reverification_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Identify a recheck of the same range using original captures and exchange disclosures."""
    return {
        **payload,
        "observation_round": f"{payload['observation_round']}.reported_activity",
    }


def provider_fallback_recovery_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Append an explicit fresh-fetch successor without changing the source scope."""
    VerifiedDailyMarketJobRequest.from_payload(payload)
    return {
        **payload,
        "observation_round": f"{payload['observation_round']}.provider_fallback",
    }


def is_verified_daily_resolver_policy(policy_id: str) -> bool:
    return str(policy_id).startswith(_RESOLVER_POLICY_PREFIX)


def single_source_daily_resolver_policy_id(source_policy_id: str) -> str:
    return _SINGLE_SOURCE_RESOLVER_POLICY_PREFIX + source_policy_id


def is_single_source_daily_resolver_policy(policy_id: str) -> bool:
    return str(policy_id).startswith(_SINGLE_SOURCE_RESOLVER_POLICY_PREFIX)


def _not_publishable_code(
    store: ContentAddressedObjectStore, result: CrossSourceDailyBarResult
) -> str:
    if result.verification is not None:
        return "verified_daily_market_cross_source_conflict"
    for side, other in (
        (result.primary, result.comparison),
        (result.comparison, result.primary),
    ):
        if not has_historical_daily_status(side.capture):
            continue
        missing = {
            d.instrument
            for d in side.quality.diagnostics
            if d.kind is MarketQualityDiagnosticKind.MISSING_INSTRUMENT
        }
        if not missing:
            continue
        _, _, statuses = read_baostock_historical_status(
            store, side.capture.capture_ref
        )
        suspended = {
            key
            for key, status in statuses.get(side.revision.partition_date, {}).items()
            if status == "0" and key in missing
        }
        if not suspended:
            continue
        if any(
            d.kind is MarketQualityDiagnosticKind.MATERIALIZATION_INTEGRITY_FAILURE
            for d in other.quality.diagnostics
        ):
            return "verified_daily_market_quality_integrity_blocked"
        if any(
            bar.instrument in suspended and (bar.volume > 0 or bar.amount > 0)
            for bar in validate_daily_bar_materialization(
                store, revision=other.revision, materialization=other.materialization
            )
        ):
            # A later halt correction must never hide the other source's trade.
            return "verified_daily_market_trade_coverage_conflict"
        return "verified_daily_market_suspension_requires_status"
    return "verified_daily_market_quality_blocked"


def _fallback_blocker(
    store: ContentAddressedObjectStore,
    result: CrossSourceDailyBarResult,
    policy: DailyBarReconciliationPolicy,
) -> str | None:
    """Only coverage gaps may fall through; compare all overlapping real rows."""
    code = _not_publishable_code(store, result)
    if code != "verified_daily_market_quality_blocked":
        return code
    diagnostics = (
        result.primary.quality.diagnostics + result.comparison.quality.diagnostics
    )
    if not diagnostics or any(
        item.kind is not MarketQualityDiagnosticKind.MISSING_INSTRUMENT
        for item in diagnostics
    ):
        return code
    report = reconcile_daily_bar_revisions(
        store,
        primary_revision=result.primary.revision,
        primary_materialization=result.primary.materialization,
        comparison_revision=result.comparison.revision,
        comparison_materialization=result.comparison.materialization,
        policy=policy,
    )
    if any(
        item.kind
        not in {
            ReconciliationDifferenceKind.MISSING_PRIMARY,
            ReconciliationDifferenceKind.MISSING_COMPARISON,
        }
        for item in report.differences
    ):
        return "verified_daily_market_cross_source_conflict"
    return None


def _record_ingestions(
    ingestions: Iterable[DailyBarIngestionResult], attempts: list[dict[str, object]]
) -> None:
    """Keep immutable row provenance for rejected as well as selected sources."""
    recorded = {entry.get("materialization_id") for entry in attempts}
    for item in ingestions:
        if item.materialization.materialization_id in recorded:
            continue
        entry: dict[str, object] = {
            "provider": item.capture.provider,
            "outcome": item.quality.status.value,
            "capture_id": item.capture.capture_id,
            "raw_object_id": item.capture.raw_object_ref.object_id,
            "materialization_id": item.materialization.materialization_id,
            "trade_date": item.revision.partition_date.isoformat(),
            "missing_instruments": [
                {
                    "symbol": diagnostic.instrument.symbol,
                    "instrument_type": diagnostic.instrument.instrument_type.value,
                }
                for diagnostic in item.quality.diagnostics
                if diagnostic.kind is MarketQualityDiagnosticKind.MISSING_INSTRUMENT
                and diagnostic.instrument is not None
            ],
        }
        attempts.append(entry)
        recorded.add(item.materialization.materialization_id)


def _record_unpaired_sources(
    pairs: tuple[DailyBarVerificationPair, ...], attempts: list[dict[str, object]]
) -> None:
    attempted = {item["provider"] for item in attempts}
    for pair in pairs:
        for provider in (pair.primary, pair.comparison):
            descriptor = provider.descriptor
            if descriptor.provider not in attempted:
                attempts.append(
                    {
                        "provider": descriptor.provider,
                        "upstream_group": descriptor.upstream_group,
                        "outcome": "no_independent_pair",
                    }
                )
                attempted.add(descriptor.provider)


def _check_endpoint_availability(descriptor, request):
    # No need to call one half of a pair if the other half cannot run yet.
    try:
        check_daily_requests(descriptor, request)
    except ProviderRequestDeferred as exc:
        raise CrossSourceDailyBarUnavailableError(
            descriptor.provider, "budget_exhausted"
        ) from exc


def _record_unavailable(
    store: ContentAddressedObjectStore,
    error: CrossSourceDailyBarUnavailableError,
    attempts: list[dict[str, object]],
) -> None:
    entry: dict[str, object] = {"provider": error.provider, "outcome": error.reason}
    deferred = request_deferral(error)
    if deferred:
        entry.update(
            outcome="budget_exhausted",
            reason=deferred.reason,
            retry_at=deferred.retry_at.isoformat(),
        )
    if error.capture is not None:
        entry["capture_id"] = error.capture.capture_id
    attempts.append(entry)
    if error.capture is not None and has_historical_daily_status(error.capture):
        _, _, statuses = read_baostock_historical_status(
            store, error.capture.capture_ref
        )
        if any(status == "0" for day in statuses.values() for status in day.values()):
            entry["outcome"] = "suspended"
            raise VerifiedDailyMarketDataNotPublishable(
                "verified_daily_market_suspension_requires_status",
                failure_evidence_ref=f"capture:{error.capture.capture_id}",
            )


def _raise_missing_failure(
    evidence: CrossSourceDailyBarResult,
    resolution: VerifiedDailySourceResolution,
    attempts: list[dict[str, object]],
) -> None:
    ref = _not_publishable_evidence_ref(evidence)
    if any(item["outcome"] == "budget_exhausted" for item in attempts):
        raise VerifiedDailyMarketDataUnavailable(
            "verified_daily_market_sources_unavailable",
            source_resolution=resolution,
            failure_evidence_ref=ref,
        )
    raise VerifiedDailyMarketDataNotPublishable(
        "verified_daily_market_quality_blocked",
        source_resolution=resolution,
        failure_evidence_ref=ref,
    )


def _not_publishable_evidence_ref(result: CrossSourceDailyBarResult) -> str:
    if result.verification is not None:
        return f"verification:{result.verification.verification_id}"
    blocked = next(
        quality
        for quality in (result.primary_quality, result.comparison_quality)
        if quality.report.blocks_publication
    )
    return f"quality:{blocked.quality_id}"


def _utc_now(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(timezone.utc)
    if not isinstance(value, datetime):
        raise TypeError("verified_daily_market_checked_at_must_be_datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("verified_daily_market_checked_at_must_be_timezone_aware")
    return value.astimezone(timezone.utc)


__all__ = [
    "VERIFIED_DAILY_MARKET_JOB_SCHEMA_VERSION",
    "VERIFIED_DAILY_MARKET_RANGE_JOB_SCHEMA_VERSION",
    "VERIFIED_DAILY_SOURCE_RESOLUTION_EVENT",
    "VerifiedDailyMarketDataError",
    "VerifiedDailyMarketDataNotPublishable",
    "VerifiedDailyMarketDataRequestError",
    "VerifiedDailyMarketDataUnavailable",
    "VerifiedDailyMarketDataService",
    "VerifiedDailyMarketJobRequest",
    "VerifiedDailyMarketPublication",
    "VerifiedDailySourceResolution",
    "is_single_source_daily_resolver_policy",
    "is_verified_daily_resolver_policy",
    "single_source_daily_resolver_policy_id",
    "verified_daily_resolver_policy_id",
]
