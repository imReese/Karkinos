"""Audited after-close ingestion for the full A-share research universe."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import date, datetime, time, timedelta, timezone
from time import sleep as default_sleep
from typing import Any, Callable

import pandas as pd

from core.types import AssetClass, BarFrequency, Symbol
from data.manager import build_sources_for_config
from data.research_market_data import select_replayable_scoped_receipts
from data.source_policy import MarketDataUseCase
from data.source_routing import configured_legacy_provider_names
from data.storage.objects import ContentAddressedObjectStore
from data.store import DataStore
from server.bootstrap import resolve_data_dir
from server.contracts.content_identity import content_fingerprint
from server.release_activation import wait_for_release_activation
from server.services.market.calendar import (
    POST_CLOSE_INGESTION_TIME,
    latest_verified_closed_trading_date,
    validate_verified_market_calendar,
)
from server.services.market.history import history_session_symbols, market_history_start
from server.services.market.history_status import (
    collect_historical_status,
    historical_observations,
    reconcile_continuations,
)
from server.services.market.hours import get_shanghai_now
from server.services.market.market_universe_coverage import (
    MARKET_UNIVERSE_COVERAGE_POLICY_ID,
    StockSessionStatus,
    archived_stock_status,
    automation_coverage_policy_dict,
    compute_market_coverage_evidence_fingerprint,
    measure_history_coverage,
    missing_exchanges,
    scoped_symbols_by_date,
    session_gap,
)
from server.services.market.market_universe_runs import (
    MARKET_UNIVERSE_AUTOMATION_INTERVAL_SECONDS,
    find_prior_market_universe_run,
    is_failed_run_throttled,
    is_matching_pending_blocked_run,
    market_sync_run_id,
    market_universe_legacy_candidate_ids,
    record_market_sync,
    resolve_reusable_completed_run,
    validate_run_predecessor_ancestry,
)
from server.services.market.market_universe_truth import (
    MarketUniversePolicy,
    market_universe_observation,
    normalize_a_share_members,
    require_complete_market_universe_snapshot,
)

logger = logging.getLogger(__name__)

MARKET_UNIVERSE_AUTOMATION_SCHEMA_PREFIX = "karkinos.market_universe_automation."
MARKET_UNIVERSE_AUTOMATION_SCHEMA_VERSION = "karkinos.market_universe_automation.v7"


def validate_market_universe_automation_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate that an automation run payload conforms to the market universe contract."""
    if not isinstance(payload, Mapping):
        raise ValueError("market_universe_automation_payload_missing")
    schema = payload.get("schema_version")
    if not schema or not str(schema).startswith(
        MARKET_UNIVERSE_AUTOMATION_SCHEMA_PREFIX
    ):
        raise ValueError(f"market_universe_automation_schema_invalid: {schema}")
    for required in (
        "trigger",
        "security_master_provider",
        "daily_bar_provider",
        "policy",
        "asset_scope",
    ):
        if required not in payload:
            raise ValueError(f"market_universe_automation_payload_missing_{required}")
    return dict(payload)


def _empty_status_capture(
    objects: ContentAddressedObjectStore,
    snapshot: Mapping[str, Any],
    trade_date: str,
) -> str | None:
    from data.market.capture import read_provider_capture

    for cid in snapshot["source_capture_ids"]:
        cap = read_provider_capture(objects, objects.resolve_ref(cid))
        if cap.provider == "baostock" and cap.operation == "query_all_stock":
            if (
                json.loads(cap.request_json).get("day") == trade_date
                and cap.record_count == 0
            ):
                return cid
    return None


class MarketUniverseAutomationService:
    """Refresh and freeze the stock master plus full-market bar history."""

    def __init__(
        self,
        *,
        db: Any,
        config: Any,
        data_store: DataStore | None = None,
        source: Any | None = None,
        policy: MarketUniversePolicy | None = None,
        throttle_seconds: float | None = None,
        sleep_fn: Callable[[float], None] = default_sleep,
        capture_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._db = db
        inserter = getattr(db, "insert_automation_run_if_absent_sync", None)
        if not callable(inserter):
            raise TypeError(
                "market_universe_automation_requires_atomic_run_inserter: "
                "db must implement insert_automation_run_if_absent_sync"
            )
        self._config = config
        self._data_store = data_store or DataStore(resolve_data_dir())
        self._policy = policy or MarketUniversePolicy()
        self._capture_clock = capture_clock or (lambda: datetime.now(timezone.utc))

        if source is not None:
            injected_name = _injected_provider_name(config, source)
            self._security_master_source = source
            self._security_master_provider_name = injected_name
            self._daily_batch_source = (
                source
                if callable(getattr(source, "fetch_market_daily_bars", None))
                else None
            )
            self._daily_bar_provider_name = injected_name
            self._daily_source = source
        else:
            sources = build_sources_for_config(config)

            master_names = configured_legacy_provider_names(
                config,
                MarketDataUseCase.SECURITY_MASTER,
            )
            if not master_names:
                raise RuntimeError("market_universe_security_master_route_unavailable")
            self._security_master_provider_name = master_names[0]
            self._security_master_source = sources[self._security_master_provider_name]

            daily_names = configured_legacy_provider_names(
                config,
                MarketDataUseCase.DAILY_BARS,
            )
            if not daily_names:
                raise RuntimeError("market_universe_daily_bar_route_unavailable")
            batch_name = next(
                (
                    name
                    for name in daily_names
                    if name in sources
                    and callable(
                        getattr(sources[name], "fetch_market_daily_bars", None)
                    )
                ),
                None,
            )
            self._daily_bar_provider_name = batch_name or daily_names[0]
            self._daily_batch_source = (
                sources[batch_name] if batch_name is not None else None
            )
            self._daily_source = sources[self._daily_bar_provider_name]

        self._throttle_seconds = (
            _provider_request_interval_seconds(self._daily_bar_provider_name)
            if throttle_seconds is None
            else float(throttle_seconds)
        )
        if self._throttle_seconds < 0:
            raise ValueError("market_universe_throttle_seconds_invalid")
        self._sleep = sleep_fn

    def run_due(self, *, now: datetime | None = None) -> dict[str, Any]:
        current = get_shanghai_now(now)
        trade_date = latest_verified_closed_trading_date(self._db, current)
        run_date = current.date().isoformat()
        master_provider_name = self._security_master_provider_name
        daily_provider_name = self._daily_bar_provider_name
        if trade_date is None:
            return self._calendar_blocked_run(current, now=now)
        task_key = (
            f"market_universe_sync:"
            f"{master_provider_name}:{daily_provider_name}:{trade_date}"
        )
        validation_policy_id = MARKET_UNIVERSE_COVERAGE_POLICY_ID
        policy_fingerprint = content_fingerprint(
            automation_coverage_policy_dict(self._policy)
        )

        start_date = market_history_start(self._config, trade_date)
        trading_dates = verified_trading_dates(
            self._db,
            start_date=start_date.isoformat(),
            end_date=trade_date,
        )

        latest_master: dict[str, Any] | None = (
            self._data_store.get_market_universe_snapshot(
                trade_date=trade_date, provider_name=master_provider_name
            )
        )
        current_receipts = self._data_store.list_market_daily_ingestion_receipts(
            start_date=start_date.isoformat(),
            end_date=trade_date,
            provider_name=daily_provider_name,
        )

        prior_run = find_prior_market_universe_run(
            self._db,
            task_key=task_key,
            trade_date=trade_date,
            master_provider_name=master_provider_name,
            daily_provider_name=daily_provider_name,
            run_date=run_date,
        )

        master_members = (
            [str(m.get("symbol") or "") for m in latest_master.get("members") or []]
            if latest_master
            else []
        )
        master_metadata = (
            latest_master.get("member_metadata") or [] if latest_master else []
        )
        receipt_dates = {str(item.get("trade_date")) for item in current_receipts}
        has_complete_current_receipts = bool(
            trading_dates and receipt_dates.issuperset(trading_dates)
        )
        scoped_receipts, scope_drift = self._read_scoped_receipts(
            start_date, trade_date, daily_provider_name
        )

        stock_master_metadata_fetched = False
        stock_master_useful_name_count = 0
        instrument_metadata_persisted_count = 0
        provider_contacted = False
        snapshot: dict[str, Any] | None = None
        session_status: dict[str, Any] = {}
        evidence_fingerprint = None
        try:
            # Replay the archive at most once per run. A new close collects first.
            archive = (
                self._archived_status(trading_dates, current) if latest_master else None
            )
            verified_halts = (
                self._verified_session_halts(
                    trading_dates,
                    current_receipts,
                    scoped_receipts,
                    master_members,
                    master_metadata,
                    as_of=current,
                    archive=archive,
                )
                if latest_master
                else {}
            )
            evidence_fingerprint = (
                compute_market_coverage_evidence_fingerprint(
                    snapshot_id=str(latest_master.get("snapshot_id") or ""),
                    trading_dates=trading_dates,
                    receipts=current_receipts,
                    members=master_members,
                    member_metadata=master_metadata,
                    scoped_receipts=scoped_receipts,
                    verified_halts=verified_halts,
                )
                if latest_master and has_complete_current_receipts and not scope_drift
                else None
            )

            run_id = market_sync_run_id(
                trade_date=trade_date,
                task_key=task_key,
                validation_policy_id=validation_policy_id,
                policy_fingerprint=policy_fingerprint,
                evidence_fingerprint=evidence_fingerprint,
            )
            legacy_candidate_ids = market_universe_legacy_candidate_ids(
                master_provider_name=master_provider_name,
                daily_provider_name=daily_provider_name,
                trade_date=trade_date,
                task_key=task_key,
            )

            reusable_run = resolve_reusable_completed_run(
                self._db,
                self._policy,
                run_id=run_id,
                prior_run=prior_run,
                task_key=task_key,
                trade_date=trade_date,
                master_provider_name=master_provider_name,
                daily_provider_name=daily_provider_name,
                legacy_candidate_ids=legacy_candidate_ids,
                latest_master=latest_master,
                master_members=master_members,
                evidence_fingerprint=evidence_fingerprint,
                validation_policy_id=validation_policy_id,
                policy_fingerprint=policy_fingerprint,
            )
            if reusable_run is not None:
                return reusable_run

            # 3. Throttle / backoff check if prior run failed with identical inputs
            if prior_run and is_failed_run_throttled(
                prior_run=prior_run,
                validation_policy_id=validation_policy_id,
                policy_fingerprint=policy_fingerprint,
                evidence_fingerprint=evidence_fingerprint,
                latest_master=latest_master,
                current=current,
            ):
                return prior_run

            (
                snapshot,
                provider_contacted,
                stock_master_metadata_fetched,
                stock_master_useful_name_count,
                instrument_metadata_persisted_count,
            ) = self._ensure_market_universe_snapshot(
                trade_date=trade_date,
                master_provider_name=master_provider_name,
            )
            snapshot = require_complete_market_universe_snapshot(
                snapshot,
                policy=self._policy,
                expected_trade_date=trade_date,
            )
            members = [str(member["symbol"]) for member in snapshot["members"]]
            start_date = market_history_start(self._config, trade_date)
            trading_dates = verified_trading_dates(
                self._db,
                start_date=start_date.isoformat(),
                end_date=trade_date,
            )
            if len(trading_dates) < self._policy.minimum_history_rows:
                raise ValueError("verified_market_history_window_incomplete")

            (
                updated,
                failed,
                remote_attempted,
                receipt_skipped,
            ) = self._refresh_daily_bars(
                daily_provider_name=daily_provider_name,
                trading_dates=trading_dates,
                members=members,
                snapshot=snapshot,
                trade_date=trade_date,
                verified_halts=verified_halts,
            )

            # Resolve halts against the verified bar batch from this same run.
            # The official membership is durable even if this optional I/O fails.
            if snapshot.get("source_capture_ids") and callable(
                getattr(self._security_master_source, "refresh_symbol_status", None)
            ):
                from server.services.market.stock_session_status import (
                    refresh_session_status,
                )

                snapshot, status_contacted = refresh_session_status(
                    db=self._db,
                    store=self._data_store,
                    source=self._security_master_source,
                    daily_provider=daily_provider_name,
                    snapshot=snapshot,
                    now=current,
                    details=session_status,
                )
                provider_contacted = provider_contacted or status_contacted
            history_recovery = {}
            if (
                not scope_drift
                and not failed
                and not updated
                and has_complete_current_receipts
                and latest_master
                and latest_master.get("snapshot_id") == snapshot.get("snapshot_id")
                and callable(
                    getattr(self._daily_batch_source, "fetch_market_daily_bars", None)
                )
            ):
                # A bounded pass over previously partial days, after the latest
                # close and its suspension evidence have had first use of budget.
                history_recovery = self._recover_history(
                    current=current,
                    trade_date=trade_date,
                    provider=daily_provider_name,
                    members=members,
                    metadata=snapshot.get("member_metadata") or [],
                    receipts=current_receipts,
                    scoped=scoped_receipts,
                    halts=verified_halts,
                    sessions=trading_dates,
                )
                provider_contacted = provider_contacted or bool(
                    history_recovery.get("status_attempted")
                )
                remote_attempted += history_recovery.get("attempted", 0)
                updated += history_recovery.get("updated", 0)
                failed += history_recovery.get("failed", 0)
            coverage_as_of = current if now is not None else get_shanghai_now()
            coverage = self._history_coverage(
                start_date=start_date,
                trade_date=trade_date,
                daily_provider_name=daily_provider_name,
                trading_dates=trading_dates,
                members=members,
                member_metadata=snapshot.get("member_metadata") or [],
                snapshot_id=snapshot.get("snapshot_id"),
                as_of=coverage_as_of,
                archive=archive,
                verified_halts=verified_halts
                if latest_master
                and latest_master.get("snapshot_id") == snapshot.get("snapshot_id")
                and not remote_attempted
                and not history_recovery.get("status_run_id")
                else None,
            )
            blockers = coverage["blockers"]
            final_evidence_fingerprint = (
                coverage.get("coverage_evidence_fingerprint") or evidence_fingerprint
            )
            status = (
                "completed"
                if (not blockers and final_evidence_fingerprint)
                else "failed"
            )
            base_run_id = market_sync_run_id(
                trade_date=trade_date,
                task_key=task_key,
                validation_policy_id=validation_policy_id,
                policy_fingerprint=policy_fingerprint,
                evidence_fingerprint=final_evidence_fingerprint,
            )
            prior_run_id = None
            if prior_run and str(prior_run.get("run_id") or "") != base_run_id:
                is_valid, _ = validate_run_predecessor_ancestry(
                    prior_run,
                    current_run_id=str(prior_run.get("run_id") or ""),
                    db=self._db,
                    task_key=task_key,
                    trade_date=trade_date,
                    master_provider_name=master_provider_name,
                    daily_provider_name=daily_provider_name,
                    legacy_candidate_ids=legacy_candidate_ids,
                )
                if is_valid:
                    prior_run_id = str(prior_run.get("run_id") or "")

            return self._record_run(
                finished_at=get_shanghai_now(now),
                run_id=base_run_id,
                run_date=run_date,
                status=status,
                source_ref=prior_run_id,
                now=current,
                payload={
                    **self._base_payload(master_provider_name, daily_provider_name),
                    "task_key": task_key,
                    "validation_policy_id": validation_policy_id,
                    "policy_fingerprint": policy_fingerprint,
                    "evidence_fingerprint": final_evidence_fingerprint,
                    "coverage_validation_policy_id": validation_policy_id,
                    "prior_run_id": prior_run_id,
                    "supersedes_run_id": prior_run_id,
                    "trade_date": trade_date,
                    "market_universe_snapshot_id": snapshot["snapshot_id"],
                    "session_status": session_status,
                    "history_recovery": history_recovery,
                    "market_universe_member_count": snapshot["member_count"],
                    "market_universe_observation": market_universe_observation(
                        snapshot
                    ),
                    "verified_history_start_date": start_date.isoformat(),
                    "verified_trading_date_count": len(trading_dates),
                    **coverage,
                    "persisted_receipt_skipped_count": receipt_skipped,
                    "remote_bar_refresh_attempt_count": remote_attempted,
                    "bar_refresh_success_count": updated,
                    "bar_refresh_failure_count": failed,
                    "provider_request_interval_seconds": self._throttle_seconds,
                    "provider_contacted": provider_contacted or remote_attempted > 0,
                    "stock_master_metadata_fetched": stock_master_metadata_fetched,
                    "stock_master_useful_name_count": (stock_master_useful_name_count),
                    "instrument_metadata_persisted_count": (
                        instrument_metadata_persisted_count
                    ),
                },
            )
        except Exception as exc:
            return self._handle_run_due_failure(
                finished_at=get_shanghai_now(now),
                exc=exc,
                session_status=session_status,
                current=current,
                run_date=run_date,
                trade_date=trade_date,
                task_key=task_key,
                validation_policy_id=validation_policy_id,
                policy_fingerprint=policy_fingerprint,
                evidence_fingerprint=evidence_fingerprint,
                prior_run=prior_run,
                master_provider_name=master_provider_name,
                daily_provider_name=daily_provider_name,
                snapshot=snapshot,
                stock_master_metadata_fetched=stock_master_metadata_fetched,
                stock_master_useful_name_count=stock_master_useful_name_count,
                instrument_metadata_persisted_count=instrument_metadata_persisted_count,
            )

    def _calendar_blocked_run(
        self, current: datetime, *, now: datetime | None
    ) -> dict[str, Any]:
        """Keep an existing calendar blocker only when its source lineage still verifies."""
        run_date = current.date().isoformat()
        master_provider_name = self._security_master_provider_name
        daily_provider_name = self._daily_bar_provider_name
        pending_ids = (
            f"market_universe_sync:pending:{run_date}",
            f"market_universe_sync:pending:{run_date}:{master_provider_name}:{daily_provider_name}",
        )
        getter = getattr(self._db, "get_automation_run_sync", None)
        if callable(getter):
            for pid in pending_ids:
                existing_pending = getter(pid)
                if is_matching_pending_blocked_run(
                    existing_pending,
                    run_date=run_date,
                    master_provider_name=master_provider_name,
                    daily_provider_name=daily_provider_name,
                ):
                    is_valid_ancestry, _ = validate_run_predecessor_ancestry(
                        existing_pending,
                        current_run_id=pid,
                        db=self._db,
                        pending_run_date=run_date,
                        master_provider_name=master_provider_name,
                        daily_provider_name=daily_provider_name,
                    )
                    if is_valid_ancestry:
                        return existing_pending
        return self._record_run(
            finished_at=get_shanghai_now(now),
            run_id=pending_ids[0],
            run_date=run_date,
            status="blocked",
            now=current,
            payload={
                **self._base_payload(
                    master_provider_name,
                    daily_provider_name,
                ),
                "trade_date": None,
                "blockers": ["verified_closed_trading_date_unavailable"],
                "retryable": True,
            },
        )

    def _handle_run_due_failure(
        self,
        *,
        finished_at: datetime,
        exc: Exception,
        session_status: dict[str, Any],
        current: datetime,
        run_date: str,
        trade_date: str,
        task_key: str,
        validation_policy_id: str,
        policy_fingerprint: str,
        evidence_fingerprint: str | None,
        prior_run: dict[str, Any] | None,
        master_provider_name: str,
        daily_provider_name: str,
        snapshot: dict[str, Any] | None,
        stock_master_metadata_fetched: bool,
        stock_master_useful_name_count: int,
        instrument_metadata_persisted_count: int,
    ) -> dict[str, Any]:
        logger.warning("Market-universe automation failed closed", exc_info=True)
        prior_run_id = str(prior_run.get("run_id") or "") if prior_run else None
        fail_evidence_fp = evidence_fingerprint or content_fingerprint(
            {"error": type(exc).__name__, "message": str(exc), "task_key": task_key}
        )
        base_fail_run_id = market_sync_run_id(
            trade_date=trade_date,
            task_key=task_key,
            validation_policy_id=validation_policy_id,
            policy_fingerprint=policy_fingerprint,
            evidence_fingerprint=fail_evidence_fp,
        )
        prior_fail_id = None
        if prior_run and str(prior_run.get("run_id") or "") != base_fail_run_id:
            fail_legacy_ids = market_universe_legacy_candidate_ids(
                master_provider_name=master_provider_name,
                daily_provider_name=daily_provider_name,
                trade_date=trade_date,
                task_key=task_key,
            )
            is_valid, _ = validate_run_predecessor_ancestry(
                prior_run,
                current_run_id=str(prior_run.get("run_id") or ""),
                db=self._db,
                task_key=task_key,
                trade_date=trade_date,
                master_provider_name=master_provider_name,
                daily_provider_name=daily_provider_name,
                legacy_candidate_ids=fail_legacy_ids,
            )
            if is_valid:
                prior_fail_id = str(prior_run.get("run_id") or "")

        return self._record_run(
            finished_at=finished_at,
            run_id=base_fail_run_id,
            run_date=run_date,
            status="failed",
            source_ref=prior_fail_id,
            now=current,
            payload={
                **self._base_payload(
                    master_provider_name,
                    daily_provider_name,
                ),
                "task_key": task_key,
                "validation_policy_id": validation_policy_id,
                "policy_fingerprint": policy_fingerprint,
                "evidence_fingerprint": fail_evidence_fp,
                "coverage_validation_policy_id": validation_policy_id,
                "prior_run_id": prior_fail_id,
                "supersedes_run_id": prior_fail_id,
                "trade_date": trade_date,
                "market_universe_snapshot_id": snapshot.get("snapshot_id")
                if snapshot
                else None,
                "stock_master_metadata_fetched": stock_master_metadata_fetched,
                "stock_master_useful_name_count": (stock_master_useful_name_count),
                "instrument_metadata_persisted_count": (
                    instrument_metadata_persisted_count
                ),
                "session_status": session_status,
                "error": {"type": type(exc).__name__, "message": str(exc)},
                "retryable": not (
                    isinstance(exc, ValueError)
                    and str(exc).startswith("stock_master_")
                    and not str(exc).endswith("unavailable")
                ),
            },
        )

    def _ensure_market_universe_snapshot(
        self,
        *,
        trade_date: str,
        master_provider_name: str,
    ) -> tuple[dict[str, Any] | None, bool, bool, int, int]:
        snapshot = self._data_store.get_market_universe_snapshot(
            trade_date=trade_date,
            provider_name=master_provider_name,
        )
        provider_contacted = False
        stock_master_metadata_fetched = False
        stock_master_useful_name_count = 0
        instrument_metadata_persisted_count = 0
        symbol_metadata: Any = None
        source_capture_ids = None

        metadata_lister = getattr(
            self._security_master_source, "list_symbol_metadata", None
        )
        capture_lister = getattr(
            self._security_master_source, "capture_symbol_metadata", None
        )
        refresh_status = getattr(
            self._security_master_source, "refresh_symbol_status", None
        )
        empty_status = None
        if (
            snapshot
            and callable(capture_lister)
            and not callable(refresh_status)
            and snapshot.get("source_capture_ids")
        ):
            objects = ContentAddressedObjectStore(
                self._data_store._root / "research" / "objects"
            )
            empty_status = _empty_status_capture(objects, snapshot, trade_date)

        if (
            snapshot is None
            or snapshot.get("schema_version")
            not in {
                "karkinos.market_universe_snapshot.v2",
                "karkinos.market_universe_snapshot.v3",
            }
            or (
                snapshot.get("schema_version") == "karkinos.market_universe_snapshot.v2"
                and callable(metadata_lister)
            )
            or (callable(capture_lister) and not snapshot.get("source_capture_ids"))
            or empty_status is not None
        ):
            capture_started_at = self._capture_clock()
            metadata_lister = getattr(
                self._security_master_source, "list_symbol_metadata", None
            )
            if callable(capture_lister):
                (
                    symbol_metadata,
                    source_capture_ids,
                    capture_started_at,
                    capture_completed_at,
                ) = capture_lister(
                    ContentAddressedObjectStore(
                        self._data_store._root / "research" / "objects"
                    ),
                    trade_date=trade_date,
                )
            elif callable(metadata_lister):
                symbol_metadata = metadata_lister()
            if symbol_metadata is None:
                symbols = self._security_master_source.list_symbols()
            else:
                stock_master_metadata_fetched = True
                symbols = [
                    item.get("symbol")
                    for item in symbol_metadata
                    if isinstance(item, Mapping)
                ]
            if source_capture_ids is None:
                capture_completed_at = self._capture_clock()
            provider_contacted = True
            normalized_members = normalize_a_share_members(symbols)
            if len(normalized_members) < self._policy.minimum_master_member_count:
                raise ValueError("market_universe_provider_result_incomplete")
            if stock_master_metadata_fetched:
                metadata_items = _useful_stock_master_metadata(
                    symbol_metadata or [],
                    members=normalized_members,
                    provider_name=master_provider_name,
                    fetched_at=capture_completed_at.isoformat(),
                    trade_date=trade_date,
                )
                stock_master_useful_name_count = len(metadata_items)
                if metadata_items:
                    batch_upsert = getattr(
                        self._db, "upsert_instrument_metadata_batch_sync", None
                    )
                    if not callable(batch_upsert):
                        raise RuntimeError(
                            "instrument_metadata_batch_persistence_unavailable"
                        )
                    instrument_metadata_persisted_count = int(
                        batch_upsert(metadata_items)
                    )
                    if instrument_metadata_persisted_count != len(metadata_items):
                        raise RuntimeError(
                            "instrument_metadata_batch_persistence_incomplete"
                        )
            snapshot = self._data_store.save_market_universe_snapshot(
                trade_date=trade_date,
                provider_name=master_provider_name,
                members=normalized_members,
                capture_started_at=capture_started_at,
                capture_completed_at=capture_completed_at,
                source_metadata=symbol_metadata,
                source_capture_ids=source_capture_ids,
            )
        return (
            snapshot,
            provider_contacted,
            stock_master_metadata_fetched,
            stock_master_useful_name_count,
            instrument_metadata_persisted_count,
        )

    def _refresh_daily_bars(
        self,
        *,
        daily_provider_name: str,
        trading_dates: Sequence[str],
        members: Sequence[str],
        snapshot: Mapping[str, Any] | None = None,
        trade_date: str | None = None,
        verified_halts: Mapping[str, StockSessionStatus] | None = None,
    ) -> tuple[int, int, int, int]:
        updated = 0
        failed = 0
        remote_attempted = 0
        receipt_skipped = 0
        batch_fetcher = (
            None
            if self._daily_batch_source is None
            else getattr(
                self._daily_batch_source,
                "fetch_market_daily_bars",
                None,
            )
        )
        if callable(batch_fetcher):
            member_set = set(members)
            member_metadata = (
                (snapshot.get("member_metadata") or []) if snapshot else []
            )
            current_trade_date = (
                str(trade_date)
                if trade_date
                else (
                    str(snapshot.get("trade_date") or "")
                    if snapshot
                    else (str(trading_dates[-1]) if trading_dates else "")
                )
            )
            for market_date in trading_dates:
                receipt: dict[str, Any] | None = (
                    self._data_store.get_market_daily_ingestion_receipt(
                        trade_date=market_date,
                        provider_name=daily_provider_name,
                    )
                )
                if receipt is not None:
                    if not current_trade_date or str(market_date) != str(
                        current_trade_date
                    ):
                        receipt_skipped += 1
                        continue
                    receipt_symbols = set(receipt.get("symbols") or [])
                    expected_symbols = (
                        history_session_symbols(members, member_metadata, market_date)
                        if member_metadata
                        else member_set
                    )
                    halted_symbols = set()
                    if snapshot is not None and str(
                        snapshot.get("trade_date") or ""
                    ) == str(market_date):
                        from data.store import stock_master_nontrading_instruments

                        try:
                            halted_symbols = {
                                key.symbol
                                for key in stock_master_nontrading_instruments(
                                    snapshot, session_date=market_date
                                )
                            }
                        except Exception:
                            halted_symbols = set()
                    scoped_symbols: set[str] = set()
                    if hasattr(self._data_store, "list_market_daily_scoped_receipts"):
                        try:
                            scopes = self._data_store.list_market_daily_scoped_receipts(
                                trade_date=market_date,
                                provider_name=daily_provider_name,
                                verify=True,
                            )
                            for sc in select_replayable_scoped_receipts(
                                [receipt], scopes
                            ):
                                scoped_symbols.update(sc.get("symbols") or [])
                        except (ValueError, OSError):
                            scoped_symbols = set()
                    if verified_halts and market_date in verified_halts:
                        halted_symbols.update(verified_halts[market_date].nontrading)
                        halted_symbols.update(verified_halts[market_date].conflicts)
                    covered = receipt_symbols | scoped_symbols | halted_symbols
                    missing_symbols = expected_symbols - covered
                    if not missing_symbols or "source_volumes" in receipt:
                        # The source-volume reader cannot replay additional scopes.
                        # Coverage stays blocked for any remaining symbols.
                        receipt_skipped += 1
                        continue

                    # Unverified missing symbols exist in this partial receipt; attempt bounded recovery
                    if self._throttle_seconds:
                        self._sleep(self._throttle_seconds)
                    remote_attempted += 1
                    try:
                        if self._recover_missing_symbols(
                            market_date, daily_provider_name, missing_symbols
                        ):
                            updated += 1
                        else:
                            receipt_skipped += 1
                    except Exception:
                        failed += 1
                        logger.warning(
                            "Recovery refresh for missing symbols failed for %s",
                            market_date,
                            exc_info=True,
                        )
                        break
                    continue
                if self._throttle_seconds:
                    self._sleep(self._throttle_seconds)
                remote_attempted += 1
                try:
                    frame = batch_fetcher(market_date)
                    frame = frame.loc[
                        frame["symbol"].astype(str).isin(member_set)
                    ].copy()
                    if frame.empty:
                        raise ValueError("market_daily_batch_no_active_members")
                    self._data_store.ingest_market_daily_batch(
                        trade_date=market_date,
                        provider_name=daily_provider_name,
                        bars=frame,
                    )
                    updated += 1
                except Exception:
                    failed += 1
                    logger.warning(
                        "Full-market daily batch refresh failed for %s",
                        market_date,
                        exc_info=True,
                    )
                    break
        else:
            missing_dates = [
                day
                for day in trading_dates
                if self._data_store.get_market_daily_ingestion_receipt(
                    trade_date=day, provider_name=daily_provider_name
                )
                is None
            ]
            receipt_skipped = len(trading_dates) - len(missing_dates)
            fresh_frames = {}
            for symbol_text in members if missing_dates else ():
                if self._throttle_seconds:
                    self._sleep(self._throttle_seconds)
                remote_attempted += 1
                try:
                    frame = self._daily_source.fetch_bars(
                        Symbol(symbol_text),
                        start=datetime.fromisoformat(missing_dates[0]),
                        end=datetime.combine(
                            datetime.fromisoformat(missing_dates[-1]).date(),
                            time.max,
                        ),
                        frequency=BarFrequency.DAILY,
                        asset_class=AssetClass.STOCK,
                    )
                    if (
                        frame.attrs.get("volume_unit") != "shares"
                        or frame.attrs.get("amount_unit") != "CNY"
                        or frame.attrs.get("adjustment_mode") != "none"
                    ):
                        raise ValueError("market_daily_provider_units_unverified")
                    if not frame.empty:
                        fresh_frames[symbol_text] = frame
                    updated += 1
                except Exception:
                    failed += 1
                    logger.warning(
                        "Full-market per-symbol refresh failed for %s",
                        symbol_text,
                        exc_info=True,
                    )
                    break
            if not failed and missing_dates:
                _freeze_market_dates(
                    data_store=self._data_store,
                    provider_name=daily_provider_name,
                    frames=fresh_frames,
                    trading_dates=missing_dates,
                )
        return updated, failed, remote_attempted, receipt_skipped

    def _recover_missing_symbols(
        self,
        day: str,
        provider: str,
        missing: set[str],
        *,
        known: set[str] | None = None,
    ) -> int:
        """Freeze only new rows from the same provider, without changing the full receipt."""
        frame = self._daily_batch_source.fetch_market_daily_bars(day)
        recovered = frame.loc[frame["symbol"].astype(str).isin(missing)].copy()
        if recovered.empty:
            # Never suppress another attempt on an empty or truncated response.
            if known is not None and (
                frame.empty
                or not known.issubset(set(frame["symbol"].astype(str)))
                or not (
                    pd.to_datetime(frame["timestamp"]).dt.date
                    == datetime.fromisoformat(day).date()
                ).all()
            ):
                raise ValueError("market_daily_recheck_incomplete")
            return 0
        self._data_store.ingest_scoped_market_daily_batch(
            trade_date=day,
            provider_name=provider,
            bars=recovered,
            symbols=list(recovered["symbol"].astype(str).unique()),
        )
        return len(recovered)

    def _recover_history(
        self,
        *,
        current,
        trade_date,
        provider,
        members,
        metadata,
        receipts,
        scoped,
        halts,
        sessions,
    ) -> dict[str, Any]:
        """Rotate through verified historical gaps. A cursor is never proof of coverage."""
        previous = {}
        last_status_attempt = None
        reader = getattr(self._db, "list_automation_runs_sync", None)
        if callable(reader):
            for row in reader(run_type="market_universe_sync", limit=48):
                try:
                    payload = json.loads(row["payload_json"])
                    if payload.get("daily_bar_provider") != provider:
                        continue
                    detail = payload.get("history_recovery")
                    if not isinstance(detail, dict):
                        continue
                    if last_status_attempt is None and detail.get("status_attempted"):
                        last_status_attempt = detail
                    if not previous and isinstance(detail.get("last_day"), str):
                        previous = detail
                    if previous and last_status_attempt is not None:
                        break
                except (ValueError, TypeError, AttributeError, KeyError):
                    continue
        by_day = {
            r["trade_date"]: r for r in receipts if r.get("provider_name") == provider
        }
        scopes = scoped_symbols_by_date(
            select_replayable_scoped_receipts(receipts, scoped)
        )
        # A successful recheck without a new bar is scheduling information
        # only. It never qualifies a halt or reduces the reported gap.
        checked = previous.get("awaiting_status")
        if not isinstance(checked, dict):
            checked = {}
        waiting = {}
        fingerprints = {}
        gaps = {}
        unknown = {}
        for day in sessions:
            receipt = by_day.get(day)
            if day >= trade_date or not receipt:
                continue
            status = halts.get(day, StockSessionStatus())
            additions = scopes.get(day, set())
            gap = session_gap(members, metadata, receipt, additions)
            gap.difference_update(
                status.nontrading, status.conflicts, status.unavailable
            )
            if not gap:
                continue
            known = set(receipt["symbols"]) | additions
            absent = missing_exchanges(gap, known)
            if not absent and (pending := gap - status.active - status.checked):
                unknown[day] = pending
            if "source_volumes" in receipt:
                continue
            if not (gap & status.active) and not absent:
                signature = content_fingerprint(
                    {
                        "receipt": receipt.get("receipt_fingerprint"),
                        "missing": sorted(gap),
                        "scoped_symbols": sorted(additions),
                        "dataset_id": status.dataset_id,
                        "master_id": status.master_id,
                    }
                )
                if checked.get(day) == signature:
                    waiting[day] = signature
                    continue
                fingerprints[day] = signature
            gaps[day] = gap
        # Price backoff must not starve newly available suspension evidence.
        detail = {}
        capture = getattr(
            self._security_master_source, "capture_historical_status", None
        )
        if unknown and callable(capture):
            detail = collect_historical_status(
                self._db,
                ContentAddressedObjectStore(
                    self._data_store._root / "research" / "objects"
                ),
                capture,
                unknown,
                through=trade_date,
                cursor=(last_status_attempt or {}).get("status_cursor"),
            )
            for day, symbols in detail.pop("checked_scope", {}).items():
                # Only defer keys just checked. A partial price request cannot
                # establish a no-progress fingerprint for the original scope.
                if day in gaps:
                    gaps[day].difference_update(symbols)
                    fingerprints.pop(day, None)
                    if not gaps[day]:
                        del gaps[day]
        if previous.get("retry_at"):
            try:
                retry_at = datetime.fromisoformat(previous["retry_at"])
                if retry_at.utcoffset() is not None and current < retry_at:
                    return {
                        **detail,
                        "cooling_down": True,
                        "retry_at": previous["retry_at"],
                    }
            except (ValueError, TypeError):
                pass
        if not gaps:
            if not waiting:
                return detail
            return {
                **detail,
                "last_day": previous["last_day"],
                "attempted": 0,
                "awaiting_status": waiting,
            }

        # Each request covers one session. Start with the widest gaps and
        # rotate after a stall so persistent suspensions cannot block other dates.
        days = sorted(gaps, key=lambda day: (-len(gaps[day]), day))
        last = previous.get("last_day", "")
        if previous.get("stalls") and last in gaps:
            start = days.index(last) + 1
            days = days[start:] + days[:start]
        attempted = updated = failed = rows = 0
        for day in days[:3]:
            if self._throttle_seconds:
                self._sleep(self._throttle_seconds)
            attempted += 1
            last = day
            try:
                recovered = self._recover_missing_symbols(
                    day,
                    provider,
                    gaps[day],
                    known=set(by_day[day]["symbols"]) | scopes.get(day, set()),
                )
            except Exception:
                logger.warning(
                    "Historical daily recovery stopped for %s", day, exc_info=True
                )
                failed = 1
                break
            if recovered:
                updated += 1
                rows += recovered
            elif day in fingerprints:
                waiting[day] = fingerprints[day]
        prior = previous.get("stalls")
        stalls = (
            0
            if rows and not failed
            else min(4, 1 + (prior if type(prior) is int and prior > 0 else 0))
        )
        return {
            **detail,
            "last_day": last,
            "awaiting_status": waiting,
            "attempted": attempted,
            "updated": updated,
            "failed": failed,
            "recovered_rows": rows,
            "stalls": stalls,
            "retry_at": (current + timedelta(hours=2**stalls)).isoformat(),
        }

    def _archived_status(self, trading_dates, as_of):
        root = getattr(self._data_store, "_root", None)
        return (
            archived_stock_status(root / "research", trading_dates, as_of=as_of)
            if root
            else {}
        )

    def _verified_session_halts(
        self,
        trading_dates,
        receipts,
        scoped_receipts,
        members,
        metadata,
        *,
        as_of,
        archive=None,
    ):
        """Reconcile dated status against the exact traded set, before exclusions."""
        from data.store import require_stock_master_capture_evidence

        result: dict[str, StockSessionStatus] = {}
        if not hasattr(self._data_store, "_root") or not trading_dates:
            return result
        if archive is None:
            archive = self._archived_status(trading_dates, as_of)
        scopes = scoped_symbols_by_date(
            select_replayable_scoped_receipts(receipts, scoped_receipts)
        )
        sessions = set(trading_dates)
        latest = max(sessions)
        objects = ContentAddressedObjectStore(
            self._data_store._root / "research" / "objects"
        )
        history = historical_observations(self._db, objects, sessions, as_of=as_of)
        anchors = {}
        candidates = {}
        for receipt in receipts:
            day = str(receipt["trade_date"])
            if day not in sessions:
                continue
            expected = history_session_symbols(members, metadata, day)
            observed = set(receipt["symbols"]) | scopes.get(day, set())
            gap = expected - observed
            past = (
                archive.get(day, StockSessionStatus())
                if day < latest
                else StockSessionStatus()
            )
            master_id = None
            activity = {}
            try:
                master = self._data_store.get_market_universe_snapshot(
                    trade_date=day, as_of=as_of
                )
                if master and master.get("source_capture_ids"):
                    starts = {}
                    require_stock_master_capture_evidence(
                        objects,
                        master,
                        dated_activity=activity,
                        continuous_since=starts,
                    )
                    master_id = str(master["snapshot_id"])
                    if starts:
                        anchors[day] = master_id, starts
            except (ValueError, OSError, RuntimeError):
                logger.warning("Unverified suspension evidence for %s", day)
                continue

            states = activity.get(datetime.fromisoformat(day).date(), {})
            halted = {
                key.symbol for key, value in states.items() if value == "0"
            } & expected
            active = {
                key.symbol for key, value in states.items() if value == "1"
            } | past.active
            supplemental = (past.archive_halts & expected) - halted
            no_trades = (past.archive_no_transactions & expected) - halted
            official, partial, checked, runs = set(), set(), set(), set()
            open_notices = []
            unavailable = set()
            for symbol, observations in history.get(day, {}).items():
                if symbol not in expected:
                    continue
                for run_id, through, flag in observations:
                    runs.add(run_id)
                    if through == latest:
                        checked.add(symbol)
                    if flag == "0":
                        official.add(symbol)
                    elif flag == "1":
                        active.add(symbol)
                    elif flag == "not_full_day":
                        partial.add(symbol)
                    elif flag == "unavailable":
                        unavailable.add(symbol)
                    elif isinstance(flag, date):
                        open_notices.append((through, symbol, flag))
            conflicts = (halted | supplemental | no_trades | official) & (
                observed | active | past.partial | partial
            )
            blocked = conflicts | unavailable
            for end, symbol, start in open_notices:
                if symbol in gap and symbol not in (
                    active | partial | past.partial | blocked
                ):
                    candidates.setdefault((end, symbol, start), set()).add(day)
            extra = official - halted - supplemental - no_trades - blocked
            inactive = {s for s in extra if s.startswith("920")}
            if (
                halted
                or supplemental
                or no_trades
                or runs
                or (gap and (master_id or past.dataset_id))
            ):
                result[day] = StockSessionStatus(
                    master_id=master_id,
                    master_halts=frozenset(halted - blocked),
                    dataset_id=past.dataset_id,
                    archive_halts=frozenset(supplemental - blocked),
                    archive_no_transactions=frozenset(no_trades - blocked),
                    active=frozenset((gap & active) - blocked),
                    conflicts=frozenset(conflicts),
                    unavailable=frozenset(unavailable),
                    exchange_halts=frozenset(extra - inactive),
                    no_transactions=frozenset(inactive),
                    exchange_runs=tuple(sorted(runs)),
                    checked=frozenset(checked),
                )
        reconcile_continuations(result, sessions, anchors, candidates)
        return result

    def _read_scoped_receipts(self, start_date, trade_date, provider):
        read = getattr(self._data_store, "list_market_daily_scoped_receipts", None)
        if not callable(read):
            return [], False
        try:
            return read(
                start_date=start_date.isoformat(),
                end_date=trade_date,
                provider_name=provider,
                verify=True,
            ), False
        except (ValueError, OSError):
            return [], True

    def _history_coverage(
        self,
        *,
        start_date,
        trade_date,
        daily_provider_name,
        trading_dates,
        members,
        member_metadata=(),
        snapshot_id=None,
        archive=None,
        verified_halts=None,
        as_of: datetime | None = None,
    ):
        receipts = self._data_store.list_market_daily_ingestion_receipts(
            start_date=start_date.isoformat(),
            end_date=trade_date,
            provider_name=daily_provider_name,
        )
        scoped_receipts, scoped_drift = self._read_scoped_receipts(
            start_date, trade_date, daily_provider_name
        )
        scoped_receipts = select_replayable_scoped_receipts(receipts, scoped_receipts)
        frames = self._data_store.load_market_bar_windows(
            symbols=members,
            start_date=start_date.isoformat(),
            end_date=trade_date,
            receipts=[*receipts, *scoped_receipts],
        )
        if verified_halts is None:
            verified_halts = self._verified_session_halts(
                trading_dates,
                receipts,
                scoped_receipts,
                members,
                member_metadata,
                as_of=as_of or datetime.now(timezone.utc),
                archive=archive,
            )
        return measure_history_coverage(
            policy=self._policy,
            frames=frames,
            receipts=receipts,
            trading_dates=trading_dates,
            trade_date=trade_date,
            members=members,
            member_metadata=member_metadata,
            scoped_receipts=scoped_receipts,
            verified_halts=verified_halts,
            snapshot_id=snapshot_id,
            scoped_drift=scoped_drift,
        )

    def _record_run(
        self,
        *,
        run_id: str,
        run_date: str,
        status: str,
        now: datetime,
        payload: dict[str, Any],
        source_ref: str | None = None,
        finished_at: datetime | None = None,
    ) -> dict[str, Any]:
        return record_market_sync(
            self._db,
            self._policy,
            run_id=run_id,
            run_date=run_date,
            status=status,
            now=now,
            payload=payload,
            source_ref=source_ref,
            finished_at=finished_at,
        )

    def _base_payload(
        self,
        security_master_provider: str,
        daily_bar_provider: str,
    ) -> dict[str, Any]:
        return {
            "schema_version": MARKET_UNIVERSE_AUTOMATION_SCHEMA_VERSION,
            "trigger": "server_background_market_data_ingestion",
            "security_master_provider": security_master_provider,
            "daily_bar_provider": daily_bar_provider,
            "source_policy_id": str(
                getattr(
                    self._config,
                    "market_data_source_policy",
                    "legacy_injected_source",
                )
                or "legacy_injected_source"
            ),
            "policy": automation_coverage_policy_dict(self._policy),
            "asset_scope": ["stock"],
            "read_endpoints_contact_providers": False,
            "changes_account_truth": False,
            "changes_strategy_promotion": False,
            "creates_order": False,
            "changes_execution_authority": False,
            "changes_capital_authority": False,
        }


def _useful_stock_master_metadata(
    rows: Sequence[Mapping[str, Any]],
    *,
    members: Sequence[Mapping[str, Any]],
    provider_name: str,
    fetched_at: str,
    trade_date: str,
) -> list[dict[str, Any]]:
    member_by_symbol = {
        str(member.get("symbol") or "").strip(): member
        for member in members
        if str(member.get("symbol") or "").strip()
    }
    normalized: dict[str, dict[str, Any]] = {}
    for row in rows:
        symbol = str(row.get("symbol") or "").strip().split(".", maxsplit=1)[0]
        display_name = str(row.get("display_name") or "").strip()
        member = member_by_symbol.get(symbol)
        if (
            member is None
            or not display_name
            or display_name == symbol
            or display_name == f"{symbol} A股"
        ):
            continue
        normalized[symbol] = {
            "symbol": symbol,
            "asset_type": "stock",
            "display_name": display_name,
            "provider_symbol": str(row.get("provider_symbol") or symbol),
            "exchange": member.get("exchange"),
            "market": "cn",
            "provider_name": provider_name,
            "source": "market_universe_stock_master",
            "fetched_at": fetched_at,
            "metadata": {
                "stock_master_trade_date": trade_date,
                "listing_status": member.get("listing_status"),
                "board": member.get("board"),
            },
        }
    return [normalized[symbol] for symbol in sorted(normalized)]


def _next_universe_check_delay(
    started: datetime, finished: datetime, interval_seconds: float
) -> float:
    """A pre-close pass must not postpone the new session until after rehearsal."""
    local = get_shanghai_now(started)
    cutoff = datetime.combine(local.date(), POST_CLOSE_INGESTION_TIME, local.tzinfo)
    if local >= cutoff:
        return interval_seconds
    # Give the close collector its first pass. The next run still resolves
    # the actual verified calendar and enforces the existing input budgets.
    check_at = cutoff + timedelta(minutes=5)
    return min(
        interval_seconds,
        max(0.0, (check_at - get_shanghai_now(finished)).total_seconds()),
    )


async def run_market_universe_automation_loop(
    *,
    db: Any,
    config: Any,
    interval_seconds: float = MARKET_UNIVERSE_AUTOMATION_INTERVAL_SECONDS,
) -> None:
    """Ingest at startup and hourly, waking for the newly closed session."""
    service = MarketUniverseAutomationService(db=db, config=config)
    while True:
        await wait_for_release_activation()
        started = get_shanghai_now()
        try:
            await asyncio.to_thread(service.run_due)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Unexpected market-universe automation failure")
        await asyncio.sleep(
            _next_universe_check_delay(started, get_shanghai_now(), interval_seconds)
        )


def _injected_provider_name(config: Any, source: Any) -> str:
    descriptor = getattr(source, "descriptor", None)
    provider = str(getattr(descriptor, "provider", "") or "").strip().lower()
    if provider:
        return provider
    legacy = str(getattr(config, "data_source", "") or "").strip().lower()
    if legacy:
        return legacy
    return source.__class__.__name__.strip().lower()


def _provider_request_interval_seconds(provider_name: str) -> float:
    """Leave capacity below TuShare's base 50 requests/minute ceiling."""
    return 2.0 if provider_name.strip().lower() == "tushare" else 0.0


def verified_trading_dates(
    db: Any,
    *,
    start_date: str,
    end_date: str,
) -> list[str]:
    if not start_date or not end_date:
        raise ValueError("verified_trading_dates_range_invalid")
    try:
        start = datetime.fromisoformat(start_date).date()
        end = datetime.fromisoformat(end_date).date()
    except ValueError as exc:
        raise ValueError("verified_trading_dates_range_invalid") from exc
    dates: set[str] = set()
    for year in range(start.year, end.year + 1):
        row = db.get_market_calendar_snapshot_sync(exchange="SSE", year=year)
        validation = validate_verified_market_calendar(row)
        if not validation.verified:
            raise ValueError(
                f"research_calendar_incomplete:{year}:{validation.blockers[0]}"
            )
        days = row.get("days") or json.loads(str(row.get("days_json") or "[]"))
        dates.update(
            str(day.get("date"))
            for day in days
            if isinstance(day, dict)
            and day.get("is_trading_day") is True
            and start_date <= str(day.get("date") or "") <= end_date
        )
    return sorted(dates)


def _freeze_market_dates(
    *,
    data_store: DataStore,
    provider_name: str,
    frames: Mapping[str, pd.DataFrame],
    trading_dates: list[str],
) -> None:
    rows_by_date: dict[str, list[pd.DataFrame]] = {
        market_date: [] for market_date in trading_dates
    }
    for symbol, frame in frames.items():
        dated = frame.copy()
        dated["trade_date"] = pd.to_datetime(dated["timestamp"]).dt.date.map(
            lambda value: value.isoformat()
        )
        for market_date, selected in dated.groupby("trade_date", sort=False):
            if market_date not in rows_by_date:
                continue
            batch = selected.drop(columns=["trade_date"]).copy()
            batch["symbol"] = symbol
            rows_by_date[market_date].append(batch)
    for market_date in trading_dates:
        existing = data_store.get_market_daily_ingestion_receipt(
            trade_date=market_date,
            provider_name=provider_name,
        )
        if existing is not None:
            continue
        parts = rows_by_date[market_date]
        if not parts:
            raise ValueError(f"persisted_market_date_missing:{market_date}")
        data_store.ingest_market_daily_batch(
            trade_date=market_date,
            provider_name=provider_name,
            bars=pd.concat(parts, ignore_index=True),
        )
