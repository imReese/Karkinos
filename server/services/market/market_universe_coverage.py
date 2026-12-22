"""Strict historical coverage and evidence qualification for a stock universe."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pandas as pd

from core.types import InstrumentType
from data.dataset.catalog import DatasetCatalog
from data.dataset.manifest import read_daily_bar_dataset_manifest
from data.dataset.reader import read_dataset_membership_evidence
from data.research_market_data import select_replayable_scoped_receipts
from data.storage.objects import ContentAddressedObjectStore, ObjectRef
from domain.instrument import a_share_identity
from server.contracts.content_identity import content_fingerprint
from server.services.market.history import history_session_symbols
from server.services.market.market_universe_truth import MarketUniversePolicy

MARKET_UNIVERSE_COVERAGE_POLICY_ID = (
    "karkinos.market_universe_coverage.strict_per_symbol.v1"
)


@dataclass(frozen=True)
class StockSessionStatus:
    """Dated evidence for one session. A traded bar always vetoes a halt."""

    master_id: str | None = None
    master_halts: frozenset[str] = frozenset()
    dataset_id: str | None = None
    archive_halts: frozenset[str] = frozenset()
    archive_no_transactions: frozenset[str] = frozenset()
    active: frozenset[str] = frozenset()
    partial: frozenset[str] = frozenset()
    conflicts: frozenset[str] = frozenset()
    unavailable: frozenset[str] = frozenset()
    exchange_halts: frozenset[str] = frozenset()
    no_transactions: frozenset[str] = frozenset()
    exchange_runs: tuple[str, ...] = ()
    checked: frozenset[str] = frozenset()
    closing_snapshots: frozenset[str] = frozenset()

    @property
    def halted(self) -> frozenset[str]:
        return self.master_halts | self.archive_halts | self.exchange_halts

    @property
    def nontrading(self) -> frozenset[str]:
        return self.halted | self.no_transactions | self.archive_no_transactions


class _StatusInputs(ContentAddressedObjectStore):
    """Track the complete object dependencies of one successful status decode."""

    def __init__(self, root: Path):
        super().__init__(root)
        self.references: set[ObjectRef] = set()

    def read_bytes(self, ref: ObjectRef) -> bytes:
        raw = super().read_bytes(ref)
        self.references.add(ref)
        return raw

    def read_bytes_by_id(self, object_id: str) -> bytes:
        raw = super().read_bytes_by_id(object_id)
        self.references.add(ObjectRef(object_id, len(raw)))
        return raw


def _verified_projection(root, cache, slot, identity, decode):
    # Re-select the catalog entry / verified snapshot before calling. Keep one
    # projection per slot in this worker; reopen every dependency on every hit.
    previous = cache.get(slot) if cache is not None else None
    if previous and previous[0] == (root, identity):
        objects = ContentAddressedObjectStore(root)
        for ref in previous[1]:
            objects.read_bytes(ref)
        return previous[2]
    inputs = _StatusInputs(root)
    result = decode(inputs)
    if cache is not None and inputs.references:
        cache[slot] = ((root, identity), frozenset(inputs.references), result)
    return result


def master_trading_status(root, master, cache):
    from data.store import require_stock_master_capture_evidence

    day = master["trade_date"]

    def decode(objects):
        activity, starts = {}, {}
        require_stock_master_capture_evidence(
            objects, master, dated_activity=activity, continuous_since=starts
        )
        states = activity.get(date.fromisoformat(day), {})
        return (
            frozenset(k.symbol for k, v in states.items() if v == "0"),
            frozenset(k.symbol for k, v in states.items() if v == "1"),
            tuple(starts.items()),
        )

    return _verified_projection(root, cache, day, master["snapshot_id"], decode)


def archived_stock_status(
    root: Path, sessions: Sequence[str], *, as_of: datetime, cache=None
) -> dict[str, StockSessionStatus]:
    """Replay one registered union's raw observations for older sessions only.

    The catalog selects a candidate by date coverage, never by the number of
    exclusions. No archive price, historical membership or live authority transfers.
    """
    from server.services.research.dataset_policy import (
        EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID,
    )

    catalog = DatasetCatalog(root)
    if not catalog.path.is_file() or len(sessions) < 2:
        return {}
    latest = max(sessions)
    historical = {date.fromisoformat(d) for d in sessions if d < latest}
    if not historical:
        return {}
    first, last = min(historical), max(historical)
    try:
        candidates = catalog.list_daily_bar_datasets(
            cutoff_lte=as_of,
            resolver_policy_id=EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID,
        )
        chosen = max(
            (
                entry
                for entry in candidates
                if entry.registered_at <= as_of
                and entry.start_date <= last
                and entry.end_date >= first
            ),
            key=lambda entry: (
                sum(entry.start_date <= d <= entry.end_date for d in historical),
                entry.instrument_count,
                entry.cutoff,
                entry.ref.dataset_id,
            ),
            default=None,
        )
        if chosen is None:
            return {}
        result = _verified_projection(
            root / "objects",
            cache,
            "archive",
            (chosen, frozenset(historical)),
            lambda objects: _archive_projection(objects, chosen, historical),
        )
        return dict(result)
    except (ValueError, TypeError, KeyError, OSError, RuntimeError):
        logging.getLogger(__name__).warning(
            "Cannot verify archived trading status", exc_info=True
        )
        return {}


def _archive_projection(objects, chosen, historical):
    from server.services.research.dataset_policy import require_supported_snapshot

    snapshot = read_daily_bar_dataset_manifest(objects, chosen.ref)
    require_supported_snapshot(snapshot)
    if (
        snapshot.resolver_policy_id != chosen.resolver_policy_id
        or snapshot.cutoff != chosen.cutoff
        or snapshot.start_date != chosen.start_date
        or snapshot.end_date != chosen.end_date
        or snapshot.instrument_count != chosen.instrument_count
        or snapshot.partition_count != chosen.partition_count
    ):
        raise ValueError("market_history_archive_identity_mismatch")
    evidence = {}
    no_activity = {}
    halted = read_dataset_membership_evidence(
        objects,
        snapshot,
        cross_section_evidence=evidence,
        no_transaction_evidence=no_activity,
    )
    declared = {
        k for k in snapshot.instruments if k.instrument_type is InstrumentType.STOCK
    }
    result = {}
    for membership in snapshot.session_memberships:
        d = membership.partition_date
        if d not in historical or membership.available_at > snapshot.cutoff:
            continue
        excluded = declared.intersection(halted.get(d, ()))
        if not excluded.isdisjoint(membership.instruments) or not excluded.isdisjoint(
            membership.maintenance_instruments
        ):
            raise ValueError("market_history_archive_trading_conflict")
        status = evidence[d][1]
        inactive = excluded.intersection(no_activity.get(d, ()))
        result[d.isoformat()] = StockSessionStatus(
            dataset_id=chosen.ref.dataset_id,
            archive_halts=frozenset(k.symbol for k in excluded - inactive),
            archive_no_transactions=frozenset(k.symbol for k in inactive),
            active=frozenset(
                k.symbol for k, v in status.items() if k in declared and v == "1"
            ),
            partial=frozenset(
                k.symbol
                for k, v in status.items()
                if k in declared and v == "not_full_day"
            ),
        )
    return result


def automation_coverage_policy_dict(policy: MarketUniversePolicy) -> dict[str, Any]:
    """Bind the source eligibility and coverage rules used by this measurement."""
    from server.services.research.dataset_policy import (
        EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID,
    )

    return {
        **policy.to_dict(),
        "panel_size": policy.panel_size,
        "historical_status_source": EXPLICIT_VERIFIED_SOURCE_UNION_POLICY_ID,
        "require_exchange_coverage": True,
        "replay_exchange_history": True,
    }


def missing_exchanges(missing, observed):
    """Return venues with expected stocks but no primary or supplemental bar."""

    def venues(symbols):
        return {
            identity["exchange"] for s in symbols if (identity := a_share_identity(s))
        }

    return sorted(venues(missing) - venues(observed))


def session_gap(members, metadata, receipt, scoped_symbols):
    session = str(receipt["trade_date"])
    expected = history_session_symbols(members, metadata, session)
    return expected - set(receipt.get("symbols") or ()) - scoped_symbols


def scoped_symbols_by_date(scoped_receipts):
    by_date: dict[str, set[str]] = {}
    for scoped in scoped_receipts:
        day = str(scoped.get("trade_date") or "")
        by_date.setdefault(day, set()).update(scoped.get("symbols") or ())
    return by_date


def check_receipts_session_coverage(
    *,
    trading_dates: Sequence[str],
    receipts: Sequence[Mapping[str, Any]],
    members: Sequence[str] | None = None,
    member_metadata: Sequence[Mapping[str, Any]] | None = None,
    scoped_receipts: Sequence[Mapping[str, Any]] | None = None,
    verified_halts: Mapping[str, StockSessionStatus] | None = None,
) -> bool:
    """Verify that receipts exist for every required trading date and cover all listed symbols."""
    if not trading_dates or not receipts:
        return False
    scoped_receipts = select_replayable_scoped_receipts(receipts, scoped_receipts or ())
    scoped_by_date = scoped_symbols_by_date(scoped_receipts)
    receipt_by_date = {str(r.get("trade_date")): r for r in receipts}
    member_symbols = [str(m) for m in members or []]
    metadata = member_metadata or []
    for session in trading_dates:
        receipt = receipt_by_date.get(session)
        if receipt is None:
            return False
        row_count = int(receipt.get("row_count") or 0)
        if row_count <= 0:
            return False
        if member_symbols:
            missing = session_gap(
                member_symbols, metadata, receipt, scoped_by_date.get(session, set())
            )
            status = (verified_halts or {}).get(session, StockSessionStatus())
            if (
                status.conflicts
                or status.unavailable
                or missing != status.nontrading
                or (
                    (status.exchange_halts or status.no_transactions)
                    and (not status.exchange_runs or session == max(trading_dates))
                )
                or (status.master_halts and not status.master_id)
                or (
                    (status.archive_halts or status.archive_no_transactions)
                    and (not status.dataset_id or session == max(trading_dates))
                )
            ):
                return False
    return True


def compute_market_coverage_evidence_fingerprint(
    *,
    snapshot_id: str | None,
    trading_dates: Sequence[str],
    receipts: Sequence[Mapping[str, Any]],
    members: Sequence[str] | None = None,
    member_metadata: Sequence[Mapping[str, Any]] | None = None,
    scoped_receipts: Sequence[Mapping[str, Any]] | None = None,
    verified_halts: Mapping[str, StockSessionStatus] | None = None,
) -> str | None:
    """Deterministic content fingerprint binding master snapshot and daily bar receipts.

    Returns None if snapshot_id is absent, trading_dates is empty, or receipts
    do not completely cover all required trading dates and listing-aware symbols.
    """
    if not snapshot_id or not trading_dates:
        return None
    scoped_receipts = select_replayable_scoped_receipts(receipts, scoped_receipts or ())
    if not check_receipts_session_coverage(
        trading_dates=trading_dates,
        receipts=receipts,
        members=members,
        member_metadata=member_metadata,
        scoped_receipts=scoped_receipts,
        verified_halts=verified_halts,
    ):
        return None

    receipt_cores = [
        {
            "trade_date": str(r.get("trade_date")),
            "provider_name": str(r.get("provider_name")),
            "row_count": int(r.get("row_count") or 0),
            "dataset_fingerprint": str(r.get("dataset_fingerprint") or ""),
            "receipt_fingerprint": str(r.get("receipt_fingerprint") or ""),
        }
        for r in receipts
        if str(r.get("trade_date")) in trading_dates
    ]
    scoped_cores = [
        {
            "trade_date": str(sc.get("trade_date")),
            "provider_name": str(sc.get("provider_name")),
            "scope_fingerprint": str(sc.get("scope_fingerprint") or ""),
            "row_count": int(sc.get("row_count") or 0),
            "dataset_fingerprint": str(sc.get("dataset_fingerprint") or ""),
            "receipt_fingerprint": str(sc.get("receipt_fingerprint") or ""),
        }
        for sc in (scoped_receipts or [])
        if str(sc.get("trade_date")) in trading_dates
    ]
    payload: dict[str, Any] = {
        "policy_id": MARKET_UNIVERSE_COVERAGE_POLICY_ID,
        "snapshot_id": snapshot_id,
        "trading_dates": sorted(trading_dates),
        "receipts": receipt_cores,
    }
    if verified_halts:
        payload["dated_status_sources"] = {
            day: {
                "snapshot_id": status.master_id,
                "symbols": sorted(status.master_halts),
            }
            for day, status in sorted(verified_halts.items())
            if status.master_halts
        }
        if exchange := _exchange_bindings(verified_halts):
            payload["exchange_status_sources"] = exchange
        if archived := _archive_bindings(verified_halts):
            payload["archived_halts"] = archived
    if scoped_cores:
        payload["scoped_receipts"] = sorted(
            scoped_cores,
            key=lambda x: (
                x["trade_date"],
                x["provider_name"],
                x["scope_fingerprint"],
            ),
        )
    return content_fingerprint(payload)


def is_qualified_market_universe_coverage_run(
    existing: Mapping[str, Any],
    *,
    expected_snapshot_id: str | None,
    expected_fingerprint: str | None,
    expected_policy_id: str | None = None,
    expected_policy_fingerprint: str | None = None,
    expected_task_key: str | None = None,
    expected_panel_size: int | None = None,
    expected_member_count: int | None = None,
) -> bool:
    """Validate whether an existing completed run meets strict coverage qualifications.

    Avoids blindly trusting status == 'completed' without verifying the underlying
    validation policy identity, evidence completeness, and content fingerprint.
    Both current verified snapshot identity and evidence fingerprint are strictly
    required to be non-empty; if current evidence is absent, completion cannot be reused.
    Returns False on malformed payloads, unparseable JSON, or invalid count types.
    """
    if str(existing.get("status") or "") != "completed":
        return False
    if not expected_snapshot_id or not expected_fingerprint:
        return False
    if not expected_policy_id or not expected_policy_fingerprint:
        return False
    try:
        payload = json.loads(str(existing.get("payload_json") or "{}"))
    except Exception:
        return False
    if not isinstance(payload, Mapping):
        return False

    if expected_task_key:
        recorded_task_key = payload.get("task_key")
        if (
            not isinstance(recorded_task_key, str)
            or recorded_task_key != expected_task_key
        ):
            return False

    def _strict_non_negative_int(val: Any) -> int | None:
        if isinstance(val, bool):
            return None
        if isinstance(val, int):
            return val if val >= 0 else None
        if isinstance(val, str) and val.strip().isdigit():
            try:
                parsed = int(val.strip())
                return parsed if parsed >= 0 else None
            except ValueError:
                return None
        return None

    # 1. Validation policy identity & policy fingerprint
    # Reject missing or malformed aliases: every present alias must strictly match expected_policy_id
    has_primary_policy = "validation_policy_id" in payload
    has_alias_policy = "coverage_validation_policy_id" in payload
    if not (has_primary_policy or has_alias_policy):
        return False
    if has_primary_policy and payload["validation_policy_id"] != expected_policy_id:
        return False
    if (
        has_alias_policy
        and payload["coverage_validation_policy_id"] != expected_policy_id
    ):
        return False

    rec_policy = payload.get("policy")
    if rec_policy is not None:
        if not isinstance(rec_policy, Mapping):
            return False
        try:
            claimed_policy_fp = content_fingerprint(dict(rec_policy))
        except Exception:
            return False
        if payload.get("policy_fingerprint") != claimed_policy_fp:
            return False
    if payload.get("policy_fingerprint") != expected_policy_fingerprint:
        return False

    # 2. Evidence completeness: strict list types, no blockers, frozen is True
    if payload.get("full_market_history_frozen") is not True:
        return False

    blockers = payload.get("blockers")
    if not isinstance(blockers, list) or len(blockers) != 0:
        return False

    partial_dates = payload.get("full_market_partial_receipt_dates")
    if not isinstance(partial_dates, list) or len(partial_dates) != 0:
        return False

    missing_dates = payload.get("full_market_missing_receipt_dates")
    if not isinstance(missing_dates, list) or len(missing_dates) != 0:
        return False

    uncovered_count = _strict_non_negative_int(
        payload.get("full_market_uncovered_symbol_session_count")
    )
    if uncovered_count is None or uncovered_count != 0:
        return False

    missing_date_count = _strict_non_negative_int(
        payload.get("full_market_missing_receipt_date_count")
    )
    if missing_date_count is None or missing_date_count != 0:
        return False

    if "full_market_partial_receipt_date_count" in payload:
        partial_date_count = _strict_non_negative_int(
            payload.get("full_market_partial_receipt_date_count")
        )
        if partial_date_count is None or partial_date_count != 0:
            return False

    daily_receipt_count = _strict_non_negative_int(
        payload.get("full_market_daily_receipt_count")
    )
    if daily_receipt_count is None or daily_receipt_count <= 0:
        return False

    # 3. Content identity & fingerprint: master snapshot and daily receipt evidence must match
    if payload.get("market_universe_snapshot_id") != expected_snapshot_id:
        return False

    # Reject missing or malformed evidence fingerprint aliases
    has_primary_fp = "evidence_fingerprint" in payload
    has_alias_fp = "coverage_evidence_fingerprint" in payload
    if not (has_primary_fp or has_alias_fp):
        return False
    if has_primary_fp and payload["evidence_fingerprint"] != expected_fingerprint:
        return False
    if (
        has_alias_fp
        and payload["coverage_evidence_fingerprint"] != expected_fingerprint
    ):
        return False

    member_count_raw = _strict_non_negative_int(
        payload.get("market_universe_member_count")
    )
    ready_count_raw = _strict_non_negative_int(payload.get("persisted_bar_ready_count"))
    cross_count_raw = _strict_non_negative_int(
        payload.get("latest_cross_section_row_count")
    )
    if member_count_raw is not None:
        if ready_count_raw is not None and ready_count_raw > member_count_raw:
            return False
        if cross_count_raw is not None and cross_count_raw > member_count_raw:
            return False
        excluded_count_raw = _strict_non_negative_int(
            payload.get("persisted_bar_excluded_count")
        )
        if (
            excluded_count_raw is not None
            and ready_count_raw is not None
            and ready_count_raw + excluded_count_raw != member_count_raw
        ):
            return False

    if expected_panel_size is not None:
        if not isinstance(rec_policy, Mapping):
            return False
        rec_panel = rec_policy.get("panel_size")
        if not isinstance(rec_panel, int) or isinstance(rec_panel, bool):
            return False
        if rec_panel != expected_panel_size:
            return False

        min_master = rec_policy.get("minimum_master_member_count")
        if isinstance(min_master, int) and not isinstance(min_master, bool):
            member_count_check = _strict_non_negative_int(
                payload.get("market_universe_member_count")
            )
            if member_count_check is not None and member_count_check < min_master:
                return False

        member_count = _strict_non_negative_int(
            payload.get("market_universe_member_count")
        )
        if member_count is None or member_count <= 0:
            return False
        if expected_member_count is not None and member_count != expected_member_count:
            return False

        ready_count = _strict_non_negative_int(payload.get("persisted_bar_ready_count"))
        if ready_count is None:
            return False
        min_ready_count = _strict_non_negative_int(
            payload.get("minimum_persisted_bar_ready_count")
        )
        if min_ready_count is None:
            return False

        cross_count = _strict_non_negative_int(
            payload.get("latest_cross_section_row_count")
        )
        if cross_count is None:
            return False
        min_cross_count = _strict_non_negative_int(
            payload.get("minimum_latest_cross_section_row_count")
        )
        if min_cross_count is None:
            return False

        calc_min_ready = max(expected_panel_size, (member_count * 8) // 10)
        calc_min_cross = max(expected_panel_size, (member_count * 9) // 10)

        if min_ready_count != calc_min_ready:
            return False
        if min_cross_count != calc_min_cross:
            return False
        if ready_count < calc_min_ready:
            return False
        if cross_count < calc_min_cross:
            return False
        if ready_count > member_count:
            return False
        if cross_count > member_count:
            return False

        excluded_count = _strict_non_negative_int(
            payload.get("persisted_bar_excluded_count")
        )
        if excluded_count is not None and ready_count + excluded_count != member_count:
            return False

    return True


def _exchange_bindings(statuses):
    return {
        day: {
            "runs": list(status.exchange_runs),
            "closing_snapshots": sorted(status.closing_snapshots),
            "halts": sorted(status.exchange_halts),
            "no_transactions": sorted(status.no_transactions),
        }
        for day, status in sorted(statuses.items())
        if status.exchange_runs
    }


def _archive_bindings(statuses):
    return {
        day: {
            "dataset_id": status.dataset_id,
            "symbols": sorted(status.archive_halts),
            **(
                {"no_transactions": sorted(status.archive_no_transactions)}
                if status.archive_no_transactions
                else {}
            ),
        }
        for day, status in sorted(statuses.items())
        if status.archive_halts or status.archive_no_transactions
    }


def measure_history_coverage(
    *,
    policy: MarketUniversePolicy,
    frames,
    receipts,
    trading_dates,
    trade_date,
    members,
    member_metadata,
    scoped_receipts,
    verified_halts,
    snapshot_id,
    scoped_drift: bool,
):
    """Measure research history without mutating or fetching market data."""
    receipt_dates = {str(item["trade_date"]) for item in receipts}
    blockers: list[str] = []
    missing_receipt_dates = sorted(set(trading_dates) - receipt_dates)
    if missing_receipt_dates:
        blockers.append("full_market_daily_receipt_coverage_incomplete")

    if scoped_drift:
        blockers.append("market_daily_ingestion_receipt_drift")
    ready = sum(
        1
        for frame in frames.values()
        if _frame_window_ready(
            frame,
            end_date=trade_date,
            minimum_rows=policy.minimum_history_rows,
        )
    )
    scoped_by_date = scoped_symbols_by_date(scoped_receipts)
    partial_dates = []
    missing_symbol_sessions = 0
    missing_by_exchange: dict[str, int] = {}
    conflicts = {}
    unavailable = {}
    missing_bars = 0
    latest_gaps = 0
    absent_venues = []

    for receipt in receipts:
        session = str(receipt["trade_date"])
        if session not in trading_dates:
            continue
        missing = session_gap(
            members, member_metadata, receipt, scoped_by_date.get(session, set())
        )
        status = verified_halts.get(session, StockSessionStatus())
        missing.difference_update(status.nontrading)
        missing_bars += len(missing & status.active)
        if status.unavailable:
            unavailable[session] = sorted(status.unavailable)
            missing.update(status.unavailable)
        if status.conflicts:
            conflicts[session] = {
                "master_id": status.master_id,
                "dataset_id": status.dataset_id,
                "symbols": sorted(status.conflicts),
            }
            missing.update(status.conflicts)
        if session == trade_date:
            latest_gaps = len(missing)
            expected = history_session_symbols(members, member_metadata, session)
            present = set(receipt.get("symbols") or []) | scoped_by_date.get(
                session, set()
            )
            absent_venues = missing_exchanges(missing, expected & present)
        if missing:
            partial_dates.append(session)
            missing_symbol_sessions += len(missing)
            for symbol in missing:
                exchange = (a_share_identity(symbol) or {}).get("exchange", "unknown")
                missing_by_exchange[exchange] = missing_by_exchange.get(exchange, 0) + 1
    if unavailable:
        blockers.append("historical_status_evidence_unavailable")
    if conflicts:
        blockers.append("full_market_trading_status_conflict")
    if absent_venues:
        blockers.append("full_market_exchange_missing")
    if partial_dates:
        blockers.append("full_market_daily_symbol_coverage_unverified")
    end_receipt: Mapping[str, Any] = next(
        (item for item in receipts if str(item.get("trade_date") or "") == trade_date),
        {},
    )
    end_symbols = set(end_receipt.get("symbols") or [])
    scoped_end_symbols = scoped_by_date.get(trade_date, set())
    end_cross_section_count = (
        len(end_symbols | scoped_end_symbols)
        if end_symbols
        else int(end_receipt.get("row_count") or 0)
    )
    minimum_end_cross_section_count = max(
        policy.panel_size,
        int(len(members) * 0.9),
    )
    minimum_ready_count = max(
        policy.panel_size,
        int(len(members) * 0.8),
    )
    if end_cross_section_count < minimum_end_cross_section_count:
        blockers.append("full_market_latest_cross_section_incomplete")
    if ready < minimum_ready_count:
        blockers.append("full_market_persisted_bar_coverage_incomplete")
    conflict_count = sum(len(s.conflicts) for s in verified_halts.values())
    full_coverage = not missing_receipt_dates and not partial_dates and not blockers
    return {
        "full_market_daily_receipt_count": len(receipts),
        "full_market_missing_receipt_dates": missing_receipt_dates[:100],
        "full_market_missing_receipt_date_count": len(missing_receipt_dates),
        "full_market_partial_receipt_dates": partial_dates[:100],
        "full_market_partial_receipt_date_count": len(partial_dates),
        "full_market_uncovered_symbol_session_count": missing_symbol_sessions,
        "uncovered_symbol_sessions_by_exchange": missing_by_exchange,
        "verified_halt_session_count": sum(
            len(s.halted) for s in verified_halts.values()
        ),
        "exchange_status_sources": _exchange_bindings(verified_halts),
        "exchange_halt_count": sum(
            len(s.exchange_halts) for s in verified_halts.values()
        ),
        "no_transaction_count": sum(
            len(s.no_transactions | s.archive_no_transactions)
            for s in verified_halts.values()
        ),
        "archived_halts": _archive_bindings(verified_halts),
        "archived_halt_count": sum(
            len(s.archive_halts) for s in verified_halts.values()
        ),
        "trading_status_conflict_count": conflict_count,
        "unverified_session_count": missing_symbol_sessions
        - missing_bars
        - conflict_count,
        "trading_status_conflicts": conflicts,
        "unavailable_status_evidence": unavailable,
        "missing_bar_count": missing_bars,
        "latest_session_uncovered": latest_gaps
        if trade_date in receipt_dates
        else None,
        "missing_exchanges": absent_venues,
        "history_repair_entrypoint": "market_sync.full-market"
        if partial_dates
        else None,
        "persisted_bar_ready_count": ready,
        "persisted_bar_excluded_count": len(members) - ready,
        "minimum_persisted_bar_ready_count": minimum_ready_count,
        "latest_cross_section_row_count": end_cross_section_count,
        "minimum_latest_cross_section_row_count": minimum_end_cross_section_count,
        "full_market_history_frozen": not missing_receipt_dates
        and not partial_dates
        and ("market_daily_ingestion_receipt_drift" not in blockers),
        "coverage_evidence_fingerprint": compute_market_coverage_evidence_fingerprint(
            snapshot_id=str(snapshot_id or ""),
            trading_dates=trading_dates,
            receipts=receipts,
            members=members,
            member_metadata=member_metadata,
            scoped_receipts=scoped_receipts,
            verified_halts=verified_halts,
        )
        if (snapshot_id and full_coverage)
        else None,
        "blockers": blockers,
        "retryable": bool(blockers),
    }


def _frame_window_ready(
    frame: pd.DataFrame,
    *,
    end_date: str,
    minimum_rows: int,
) -> bool:
    if frame is None or frame.empty or "timestamp" not in frame.columns:
        return False
    timestamps = pd.to_datetime(frame["timestamp"]).sort_values()
    return bool(
        len(timestamps) >= minimum_rows
        and timestamps.iloc[-1].date().isoformat() == end_date
    )
