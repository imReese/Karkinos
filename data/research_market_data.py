"""Reproducible research views of immutable daily receipts.

Old receipts keep their original units and values. A new research snapshot binds
both those receipts and this explicit normalization version; no source row or
historical experiment is rewritten. Unknown historical units fail closed.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pandas as pd

from data.market_daily_receipt import compatible_stock_scope
from data.market_daily_store import (
    CANONICAL_STOCK_BAR_UNITS,
    RESEARCH_BAR_NORMALIZATION,
    read_verified_market_daily_receipt_records_on_connection,
    stock_receipt_uses_provider_units,
)

VERIFIED_SUPPLEMENT_NORMALIZATION = (
    "karkinos.receipt_stock_units.verified_supplement.v2"
)


def complete_research_market_binding(
    root: str | Path,
    *,
    binding: Mapping[str, Any],
    symbols: Sequence[str],
    start_date: str,
    end_date: str,
    as_of: datetime,
    dataset_ids: Sequence[str] | None = None,
) -> tuple[dict[str, Any], dict[str, pd.DataFrame]]:
    """Bind real verified history for symbols absent from immutable old receipts.

    For new research, dataset_ids optionally bounds the candidate archives.
    Replays use the bound Dataset IDs and retain each original receipt row.
    """
    if as_of.utcoffset() is None:
        raise ValueError("research_market_supplement_as_of_invalid")
    arguments = dict(symbols=symbols, start_date=start_date, end_date=end_date)
    frames = load_research_market_frames(root, binding=binding, **arguments)
    if binding.get("verified_dataset_supplements"):
        # Only explicit discovery can extend a pending binding. Ordinary
        # replay uses load_research_market_frames without touching the catalog.
        if datetime.fromisoformat(binding["verified_supplement_as_of"]) > as_of:
            raise ValueError("research_market_supplement_as_of_invalid")
    receipt_dates = {str(ref["trade_date"]) for ref in binding["receipts"]}
    missing_dates = {
        symbol: receipt_dates
        - {value.date().isoformat() for value in frames[symbol]["timestamp"]}
        if symbol in frames
        else set(receipt_dates)
        for symbol in symbols
    }
    supplements = list(binding.get("verified_dataset_supplements", []))
    original_count = len(supplements)
    original_symbols = {
        s
        for s, frame in frames.items()
        if frame.attrs.get("provider_name") == "receipt_and_verified_supplement"
    }
    original_symbols.update(
        set(frames) - {s for item in supplements for s in item["symbols"]}
    )
    for verified, selected_keys in _verified_supplements(
        root, missing_dates, receipt_dates, as_of, dataset_ids
    ):
        symbols_by_day: dict[str, list[str]] = {}
        for day, symbol in selected_keys:
            symbols_by_day.setdefault(day, []).append(symbol)
        selected = sorted({symbol for _, symbol in selected_keys})
        _check_series_overlap(frames, verified, selected)
        supplements.append(
            {
                "dataset_id": verified.ref.dataset_id,
                "symbols": selected,
                "session_memberships": [
                    {"trade_date": day, "symbols": sorted(members)}
                    for day, members in sorted(symbols_by_day.items())
                ],
            }
        )
        for symbol, extra in verified_daily_market_frames(
            verified, selected, start_date, end_date, selected_keys=selected_keys
        ).items():
            if symbol in frames:
                prev = frames[symbol]
                provider = _merged_provider(
                    prev.attrs["provider_name"],
                    extra.attrs["provider_name"],
                    has_receipt=symbol in original_symbols,
                )
                extra = (
                    pd.concat([prev, extra], ignore_index=True)
                    .sort_values("timestamp")
                    .reset_index(drop=True)
                )
                extra.attrs.update(
                    provider_name=provider,
                    adjustment_mode="none",
                    volume_unit="shares",
                    amount_unit="CNY",
                )
            frames[symbol] = extra
    if len(supplements) == original_count:
        return dict(binding), frames
    completed = {
        **binding,
        "normalizer_version": VERIFIED_SUPPLEMENT_NORMALIZATION,
        "verified_supplement_as_of": as_of.isoformat(),
        "verified_dataset_supplements": sorted(
            supplements, key=lambda item: item["dataset_id"]
        ),
    }
    return completed, frames


def _check_series_overlap(frames, verified, selected):
    """Do not splice a new stock series across incompatible price bases.

    Check only symbols that would receive new bars. The original signed
    binding still replays its original values, even after a catalog change.
    """
    shared = frames.keys() & set(selected)
    if not shared:
        return
    prices = {
        (symbol, row.timestamp.date()): (row.open, row.high, row.low, row.close)
        for symbol in shared
        for row in frames[symbol].itertuples(index=False)
    }
    for bar in verified.bars:
        if (
            bar.instrument.instrument_type.value != "stock"
            or bar.instrument.symbol not in shared
        ):
            continue
        previous = prices.get((bar.instrument.symbol, bar.session_date))
        if previous is not None and tuple(Decimal(str(x)) for x in previous) != (
            bar.open,
            bar.high,
            bar.low,
            bar.close,
        ):
            raise ValueError(
                f"research_market_supplement_price_conflict:{bar.instrument.symbol}:{bar.session_date}"
            )


def _merged_provider(previous: str | None, provider: str, *, has_receipt: bool) -> str:
    if has_receipt:
        return "receipt_and_verified_supplement"
    if previous and previous != provider:
        return "verified_multi_source"
    return provider


def _verified_supplements(root, missing_dates, receipt_dates, as_of, dataset_ids):
    """Cover only unbound keys, with whole-window sources preferred over shards."""
    from data.dataset.catalog import DatasetCatalog
    from data.dataset.manifest import read_daily_bar_dataset_manifest
    from data.dataset.reader import DatasetReaderIntegrityError, read_daily_bar_dataset
    from data.storage.objects import ContentAddressedObjectStore

    missing = {symbol: days for symbol, days in missing_dates.items() if days}
    catalog = DatasetCatalog(Path(root) / "research")
    if not missing or not catalog.path.exists():
        return
    objects = ContentAddressedObjectStore(catalog.root / "objects")
    required_start, required_end = min(receipt_dates), max(receipt_dates)

    def priority(entry):
        if (
            entry.start_date.isoformat() <= required_start
            and entry.end_date.isoformat() >= required_end
        ):
            return (0, 0)
        return (1, -(entry.end_date - entry.start_date).days)

    # Preserve deterministic full-range priority. A catalog hit alone never
    # authorizes a row and cannot upgrade retrospective evidence to PIT.
    entries = (
        reversed(catalog.list_daily_bar_datasets(cutoff_lte=as_of))
        if dataset_ids is None
        else (catalog.get(key) for key in sorted(set(dataset_ids)))
    )
    remaining_days = set().union(*missing.values())
    for entry in sorted(entries, key=priority):
        if entry.cutoff > as_of:
            continue
        left, right = entry.start_date.isoformat(), entry.end_date.isoformat()
        if not any(left <= d <= right for d in remaining_days):
            continue
        snapshot = read_daily_bar_dataset_manifest(objects, entry.ref)
        if (
            snapshot.cutoff != entry.cutoff
            or snapshot.start_date != entry.start_date
            or snapshot.end_date != entry.end_date
            or snapshot.cutoff > as_of
        ):
            raise ValueError("research_market_supplement_catalog_drift")
        if not snapshot.verification_bound:
            continue
        # Avoid replaying every instrument or unrelated day in the catalog
        # when a listed symbol has no row on the dates that are missing.
        if not any(
            (day := part.partition_date.isoformat()) in remaining_days
            and any(
                key.instrument_type.value == "stock"
                and day in missing.get(key.symbol, ())
                for key in (part.instruments or snapshot.instruments)
            )
            for part in snapshot.partitions
        ):
            continue
        del snapshot
        try:
            verified = read_daily_bar_dataset(objects, entry.ref)
        except DatasetReaderIntegrityError as exc:
            if str(exc) != "dataset_reader_verification_not_matched":
                raise
            continue
        selected_keys = {
            (bar.session_date.isoformat(), bar.instrument.symbol)
            for bar in verified.bars
            if bar.instrument.instrument_type.value == "stock"
            and bar.session_date.isoformat() in missing.get(bar.instrument.symbol, ())
        }
        if not selected_keys:
            continue
        yield verified, selected_keys
        for day, symbol in selected_keys:
            missing[symbol].remove(day)
            if not missing[symbol]:
                del missing[symbol]
        if not missing:
            return
        remaining_days = set().union(*missing.values())


def verified_daily_market_frames(
    result, symbols, start_date, end_date, *, selected_keys=None
):
    """Project already verified Dataset bars without fetching or changing evidence."""
    selected = set(symbols)
    records = [
        {
            "symbol": bar.instrument.symbol,
            "timestamp": pd.Timestamp(bar.session_date),
            "open": float(bar.open),
            "high": float(bar.high),
            "low": float(bar.low),
            "close": float(bar.close),
            "volume": float(bar.volume),
            "amount": float(bar.amount),
        }
        for bar in result.bars
        if bar.instrument.instrument_type.value == "stock"
        and bar.instrument.symbol in selected
        and start_date <= bar.session_date.isoformat() <= end_date
        and (
            selected_keys is None
            or (bar.session_date.isoformat(), bar.instrument.symbol) in selected_keys
        )
    ]
    if not records:
        return {}
    providers = {part.provider for part in result.snapshot.partitions}
    provider = next(iter(providers)) if len(providers) == 1 else "verified_multi_source"
    frames = {}
    for symbol, group in pd.DataFrame.from_records(records).groupby(
        "symbol", sort=True
    ):
        frame = (
            group.drop(columns="symbol").sort_values("timestamp").reset_index(drop=True)
        )
        frame["timestamp"] = frame["timestamp"].astype("datetime64[us]")
        frame.attrs.update(
            provider_name=provider,
            adjustment_mode="none",
            volume_unit="shares",
            amount_unit="CNY",
        )
        frames[str(symbol)] = frame
    return frames


def select_replayable_scoped_receipts(
    full_receipts: Sequence[Mapping[str, Any]],
    scoped_receipts: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Admit verified supplements only for the chosen full receipt authority.

    A source-volume receipt must be replayed alone; an incompatible or
    redundant scope cannot close a coverage gap. Callers verify the persisted
    receipts before using this selector.
    """
    full_by_date = {str(r.get("trade_date") or ""): r for r in full_receipts}
    covered = {
        day: set(receipt.get("symbols") or []) for day, receipt in full_by_date.items()
    }
    admitted: list[dict[str, Any]] = []
    for scope in sorted(
        scoped_receipts,
        key=lambda r: (
            str(r.get("trade_date") or ""),
            -len(r.get("symbols") or []),
            str(r.get("provider_name") or ""),
            str(r.get("scope_fingerprint") or ""),
        ),
    ):
        day = str(scope.get("trade_date") or "")
        full = full_by_date.get(day)
        if full is None or not compatible_stock_scope(full, scope):
            continue
        symbols = set(scope.get("symbols") or [])
        if symbols - covered[day]:
            admitted.append(dict(scope))
            covered[day].update(symbols)
    return admitted


def resolve_daily_bar_receipts(
    *,
    data_store: Any,
    start_date: str,
    end_date: str,
    config: Any = None,
    snapshot: Mapping[str, Any] | None = None,
    preferred_provider: str | None = None,
) -> list[dict[str, Any]]:
    """Choose verified receipts per date using deterministic provider priority.

    The source may vary between dates. Reading a receipt neither contacts its
    provider nor upgrades historical availability or membership to PIT proof.
    """
    preferred = str(preferred_provider or "").strip()
    provider_priority: list[str] = []
    if preferred:
        provider_priority.append(preferred)
    if config is not None:
        data_source = str(getattr(config, "data_source", "") or "").strip()
        if data_source and data_source not in provider_priority:
            provider_priority.append(data_source)
        try:
            from data.source_policy import MarketDataUseCase
            from data.source_routing import configured_data_provider_names

            for candidate in configured_data_provider_names(
                config, MarketDataUseCase.DAILY_BARS
            ):
                if candidate not in provider_priority:
                    provider_priority.append(candidate)
        except Exception:
            pass
    snapshot_provider = str(
        (snapshot.get("provider_name") if isinstance(snapshot, Mapping) else "") or ""
    ).strip()
    if snapshot_provider and snapshot_provider not in provider_priority:
        provider_priority.append(snapshot_provider)
    raw_receipts = [
        dict(item)
        for item in data_store.list_market_daily_ingestion_receipts(
            start_date=start_date,
            end_date=end_date,
            provider_name=preferred if preferred else None,
            verify=True,
        )
    ]
    by_date: dict[str, list[dict[str, Any]]] = {}
    for item in raw_receipts:
        date_key = str(item.get("trade_date") or "").strip()
        if date_key:
            by_date.setdefault(date_key, []).append(item)
    selected: list[dict[str, Any]] = []
    for date_key in sorted(by_date.keys()):
        candidates = by_date[date_key]
        if len(candidates) == 1:
            selected.append(candidates[0])
        else:

            def rank(cand: dict[str, Any]) -> tuple[int, str]:
                provider = str(cand.get("provider_name") or "").strip()
                index = (
                    provider_priority.index(provider)
                    if provider in provider_priority
                    else 9999
                )
                return index, provider

            candidates.sort(key=rank)
            selected.append(candidates[0])
    return with_scoped_receipts(data_store, selected)


def with_scoped_receipts(data_store, receipts):
    """Discover compatible additions for exactly the selected provider window."""
    reader = getattr(data_store, "list_market_daily_scoped_receipts", None)
    if not receipts or not callable(reader):
        return list(receipts)
    days = [row["trade_date"] for row in receipts]
    providers = {row["provider_name"] for row in receipts}
    scoped = reader(
        start_date=min(days),
        end_date=max(days),
        provider_name=next(iter(providers)) if len(providers) == 1 else None,
        verify=True,
    )
    return [*receipts, *select_replayable_scoped_receipts(receipts, scoped)]


def research_market_binding(receipts: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    refs = []
    for row in receipts:
        ref = {
            key: row[key]
            for key in ("trade_date", "provider_name", "receipt_fingerprint")
        }
        if row.get("scope_type") == "scoped":
            ref["scope_fingerprint"] = row["scope_fingerprint"]
        refs.append(ref)
    if any("scope_fingerprint" in ref for ref in refs):
        refs.sort(key=lambda ref: (ref["trade_date"], ref.get("scope_fingerprint", "")))
    return {
        "normalizer_version": RESEARCH_BAR_NORMALIZATION,
        "units": dict(CANONICAL_STOCK_BAR_UNITS),
        "price_basis": "unadjusted",
        # A captured historical series does not prove historical availability
        # or point-in-time universe membership.
        "point_in_time_verified": False,
        "receipts": refs,
    }


def load_research_market_frames(
    root: str | Path,
    *,
    binding: Mapping[str, Any],
    symbols: Sequence[str],
    start_date: str,
    end_date: str,
) -> dict[str, pd.DataFrame]:
    """Verify and normalize exact receipt members in one read-only transaction."""
    refs = binding.get("receipts")
    if (
        binding.get("normalizer_version")
        not in {RESEARCH_BAR_NORMALIZATION, VERIFIED_SUPPLEMENT_NORMALIZATION}
        or binding.get("units") != CANONICAL_STOCK_BAR_UNITS
        or binding.get("price_basis") != "unadjusted"
        or binding.get("point_in_time_verified") is not False
        or not isinstance(refs, list)
        or not refs
        or any(not isinstance(ref, Mapping) for ref in refs)
    ):
        raise ValueError("research_market_binding_invalid")
    dates = [str(ref.get("trade_date") or "") for ref in refs]
    full_days = [
        str(r.get("trade_date") or "") for r in refs if "scope_fingerprint" not in r
    ]
    if (
        dates != sorted(dates)
        or full_days != sorted(set(dates))
        or any(day < start_date or day > end_date for day in dates)
    ):
        raise ValueError("research_market_receipt_dates_invalid")
    wanted = set(symbols)
    supplements = binding.get("verified_dataset_supplements", [])
    if (
        not isinstance(supplements, list)
        or (binding["normalizer_version"] == RESEARCH_BAR_NORMALIZATION and supplements)
        or (
            binding["normalizer_version"] == VERIFIED_SUPPLEMENT_NORMALIZATION
            and not supplements
        )
    ):
        raise ValueError("research_market_supplement_binding_invalid")
    supplement_as_of = None
    if supplements:
        try:
            supplement_as_of = datetime.fromisoformat(
                binding["verified_supplement_as_of"]
            )
            if supplement_as_of.utcoffset() is None:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise ValueError("research_market_supplement_as_of_invalid") from None
    parts = []
    receipt_members: dict[str, set[str]] = {}
    all_receipt_symbols = set()
    path = Path(root).expanduser().resolve() / "meta.db"
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    try:
        conn.execute("BEGIN")
        full = None
        scopes: set[str] = set()
        covered: set[str] = set()
        for ref in refs:
            identity = (ref.get("trade_date"), ref.get("provider_name"))
            scoped = "scope_fingerprint" in ref
            if scoped:
                scope_id = ref["scope_fingerprint"]
                if (
                    not full
                    or not isinstance(scope_id, str)
                    or not scope_id
                    or scope_id in scopes
                ):
                    raise ValueError("research_market_scope_invalid")
                row = conn.execute(
                    """SELECT receipt_json FROM market_daily_scoped_receipts
                       WHERE trade_date=? AND provider_name=? AND scope_fingerprint=?""",
                    (*identity, scope_id),
                ).fetchone()
            else:
                row = conn.execute(
                    """SELECT receipt_json FROM market_daily_ingestion_receipts
                       WHERE trade_date=? AND provider_name=?""",
                    identity,
                ).fetchone()
            receipt = json.loads(row[0]) if row else None
            records = (
                read_verified_market_daily_receipt_records_on_connection(conn, receipt)
                if isinstance(receipt, dict)
                else None
            )
            if (
                not isinstance(receipt, dict)
                or any(
                    receipt.get(key) != ref.get(key)
                    for key in ("trade_date", "provider_name", "receipt_fingerprint")
                )
                or records is None
            ):
                raise ValueError("research_market_receipt_drift")
            if scoped:
                if (
                    receipt.get("scope_type") != "scoped"
                    or receipt.get("scope_fingerprint") != scope_id
                    or not compatible_stock_scope(full, receipt)
                ):
                    raise ValueError("research_market_scope_invalid")
                scopes.add(scope_id)
            else:
                if "scope_type" in receipt:
                    raise ValueError("research_market_scope_invalid")
                full = receipt
                scopes.clear()
                covered.clear()
            if not stock_receipt_uses_provider_units(receipt):
                volume_scale, amount_scale = 1, 1
            elif receipt["provider_name"] == "tushare":
                # v1/v2 TuShare batches were emitted by the old daily adapter,
                # which only renamed vol/amount (lots / thousand CNY).
                volume_scale, amount_scale = 100, 1000
            else:
                raise ValueError("research_market_legacy_units_unknown")
            members = wanted.intersection(receipt["symbols"]) - covered
            covered.update(receipt["symbols"])
            if supplements:
                receipt_members.setdefault(ref["trade_date"], set()).update(
                    receipt["symbols"]
                )
                all_receipt_symbols.update(receipt["symbols"])
            frame = pd.DataFrame.from_records(
                [record for record in records if str(record[0]) in members],
                columns=(
                    "symbol",
                    "timestamp",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "amount",
                ),
            )
            for column, scale in (("volume", volume_scale), ("amount", amount_scale)):
                frame[column] = frame[column].map(
                    lambda value: (
                        float(Decimal(str(value)) * scale) if pd.notna(value) else None
                    )
                )
            parts.append(frame)
    finally:
        conn.close()
    supplement_providers = {}
    if supplements:
        from data.dataset.model import DatasetRef
        from data.dataset.reader import read_daily_bar_dataset
        from data.storage.objects import ContentAddressedObjectStore

        objects = ContentAddressedObjectStore(Path(root) / "research" / "objects")
        bound_keys = set()
        for supplement in supplements:
            if (
                not isinstance(supplement, dict)
                or set(supplement)
                not in (
                    {"dataset_id", "symbols"},
                    {"dataset_id", "symbols", "session_memberships"},
                )
                or not isinstance(supplement["dataset_id"], str)
                or not isinstance(supplement["symbols"], list)
                or not supplement["symbols"]
                or any(not isinstance(symbol, str) for symbol in supplement["symbols"])
                or supplement["symbols"] != sorted(set(supplement["symbols"]))
            ):
                raise ValueError("research_market_supplement_binding_invalid")
            members = set(supplement["symbols"])
            selected_keys = None
            if "session_memberships" in supplement:
                sessions = supplement["session_memberships"]
                if not isinstance(sessions, list) or not sessions:
                    raise ValueError("research_market_supplement_binding_invalid")
                selected_keys = set()
                days = []
                for session in sessions:
                    if (
                        not isinstance(session, dict)
                        or set(session) != {"trade_date", "symbols"}
                        or not isinstance(session["trade_date"], str)
                        or not isinstance(session["symbols"], list)
                        or not session["symbols"]
                        or any(
                            not isinstance(symbol, str) for symbol in session["symbols"]
                        )
                        or session["symbols"] != sorted(set(session["symbols"]))
                        or not set(session["symbols"]) <= members
                    ):
                        raise ValueError("research_market_supplement_binding_invalid")
                    day = session["trade_date"]
                    if (
                        date.fromisoformat(day).isoformat() != day
                        or not start_date <= day <= end_date
                    ):
                        raise ValueError("research_market_supplement_binding_invalid")
                    days.append(day)
                    selected_keys.update((day, symbol) for symbol in session["symbols"])
                if (
                    days != sorted(set(days))
                    or {symbol for _, symbol in selected_keys} != members
                ):
                    raise ValueError("research_market_supplement_binding_invalid")
            result = read_daily_bar_dataset(
                objects, DatasetRef(objects.resolve_ref(supplement["dataset_id"]))
            )
            if (
                result.snapshot.cutoff > supplement_as_of
                or not result.snapshot.verification_bound
                or not members
                <= {
                    key.symbol
                    for key in result.snapshot.instruments
                    if key.instrument_type.value == "stock"
                }
            ):
                raise ValueError("research_market_supplement_unverified")
            providers = {part.provider for part in result.snapshot.partitions}
            actual_keys = {
                (bar.session_date.isoformat(), bar.instrument.symbol)
                for bar in result.bars
                if bar.instrument.instrument_type.value == "stock"
                and bar.instrument.symbol in members
                and start_date <= bar.session_date.isoformat() <= end_date
                and (
                    selected_keys is None
                    or (bar.session_date.isoformat(), bar.instrument.symbol)
                    in selected_keys
                )
            }
            if selected_keys is not None and selected_keys != actual_keys:
                raise ValueError("research_market_supplement_membership_mismatch")
            if actual_keys & bound_keys or any(
                symbol in receipt_members.get(day, ()) for day, symbol in actual_keys
            ):
                raise ValueError("research_market_supplement_overlap")
            bound_keys.update(actual_keys)
            provider = (
                next(iter(providers))
                if len(providers) == 1
                else "verified_multi_source"
            )
            for symbol in members:
                supplement_providers[symbol] = _merged_provider(
                    supplement_providers.get(symbol),
                    provider,
                    has_receipt=symbol in all_receipt_symbols,
                )
            for symbol, frame in verified_daily_market_frames(
                result,
                members & wanted,
                start_date,
                end_date,
                selected_keys=selected_keys,
            ).items():
                parts.append(frame.assign(symbol=symbol))
    frame = pd.concat(parts, ignore_index=True)
    frame["timestamp"] = pd.to_datetime(frame["timestamp"])
    result = {}
    for symbol, group in frame.groupby("symbol", sort=True):
        bars = (
            group.drop(columns="symbol").sort_values("timestamp").reset_index(drop=True)
        )
        bars.attrs.update(
            provider_name=supplement_providers.get(
                str(symbol), str(refs[0]["provider_name"])
            ),
            adjustment_mode="none",
            volume_unit="shares",
            amount_unit="CNY",
        )
        result[str(symbol)] = bars
    return result
