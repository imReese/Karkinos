"""Read-only SQLite facts used to verify frozen candidate price outcomes."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from analytics.dataset_snapshot import verify_backtest_dataset_snapshot_replay
from data.market_daily_store import (
    read_verified_market_daily_receipt_records_on_connection,
    stock_receipt_uses_provider_units,
)
from data.meta_store_connection import connect_meta_sqlite
from server.contracts.quote_ingestion import quote_timestamp_instant
from server.persistence.connection import connect_sqlite


class CandidateOutcomeStoreUnavailable(Exception):
    """A persisted fact could not be read without losing verification."""


@contextmanager
def read_candidate_outcome_receipts(
    market_path: Path,
) -> Iterator[CandidateOutcomeReceiptReader]:
    """Hold one read transaction across receipt and bar verification."""
    try:
        with closing(connect_meta_sqlite(market_path, readonly=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            yield CandidateOutcomeReceiptReader(conn)
    except (OSError, sqlite3.Error) as exc:
        raise CandidateOutcomeStoreUnavailable from exc


def read_research_candidate_payloads(
    app_path: Path, *, run_id: str, candidate_id: str
) -> tuple[str, str] | None:
    """Read the exact candidate comparison and backtest payload as stored."""
    try:
        with closing(connect_sqlite(app_path, readonly=True)) as conn:
            row = conn.execute(
                """SELECT c.comparison_json, r.metrics_json
                   FROM ai_shadow_research_candidates AS c
                   JOIN backtest_results AS r ON r.id = c.candidate_result_id
                   WHERE c.run_id = ? AND c.candidate_id = ?""",
                (run_id, candidate_id),
            ).fetchone()
    except (OSError, sqlite3.Error) as exc:
        raise CandidateOutcomeStoreUnavailable from exc
    return (str(row[0]), str(row[1])) if row is not None else None


def replay_research_dataset_snapshot(
    snapshot: dict[str, Any], *, market_root: Path
) -> dict[str, Any]:
    """Translate storage read errors from the existing dataset verifier."""
    try:
        return verify_backtest_dataset_snapshot_replay(snapshot, store_root=market_root)
    except sqlite3.Error as exc:
        raise CandidateOutcomeStoreUnavailable from exc


def _completion_digest(
    meta: dict,
    finished: str,
    count: int,
    cached: int,
    error: str | None,
    *,
    scheduler: bool,
) -> str:
    """Recreate the completion before publication added the requested scope."""
    from server.persistence.financial_facts_quote_ingestion_uow import (
        quote_completion_fingerprint,
    )

    derived = {
        "quote_publication_completion_fingerprint",
        "valuation_snapshot_id",
        "valuation_snapshot_status",
        "requested_symbols",
        "instrument_types",
        "quote_ingestion_contract",
    }
    # The scheduler includes asset_types in its original completion.
    if not scheduler:
        derived.add("asset_types")
    return quote_completion_fingerprint(
        finished_at=finished,
        status="success",
        success_count=count,
        failure_count=0,
        cache_hit_count=cached,
        error_message=error,
        metadata={k: v for k, v in meta.items() if k not in derived},
    )


def read_frozen_stock_quotes(
    app_path: Path, day: date, valuation_id: str
) -> dict[str, dict]:
    """Bind observations to one completed decision refresh, never the latest tick."""
    try:
        with closing(connect_sqlite(app_path, readonly=True)) as conn:
            conn.execute("BEGIN")
            runs = conn.execute(
                """SELECT run_id,metadata_json,finished_at,success_count,cache_hit_count,error_message FROM quote_fetch_runs
                   WHERE trigger='daily_candidate_signal_quote_freeze'
                     AND status='success' AND failure_count=0
                     AND started_at >= ? AND started_at < ?""",
                (day.isoformat(), (day + timedelta(days=1)).isoformat()),
            ).fetchall()
            matches = []
            for run_id, raw, finished, count, cached, error in runs:
                meta = json.loads(raw)
                digest = _completion_digest(
                    meta, finished, count, cached, error, scheduler=False
                )
                if (
                    meta.get("valuation_snapshot_id") == valuation_id
                    and meta.get("decision_date") == day.isoformat()
                    and meta.get("run_id") == run_id
                    and meta.get("quote_publication_completion_fingerprint") == digest
                    and count == len(meta["symbols"]) == len(meta["raw_results"])
                    and not meta.get("prepublication_blockers")
                    and not meta.get("capture_scope")
                ):
                    matches.append((run_id, meta, finished))
            if len(matches) != 1:
                return {}
            run_id, meta, finished = matches[0]
            stamps = {
                r["symbol"]: r["quote_timestamp"]
                for r in meta["raw_results"]
                if r["status"] == "refreshed" and r["asset_class"] == "stock"
            }
            rows = conn.execute(
                """SELECT symbol,price,timestamp,provider_name FROM quote_snapshots
                   WHERE fetch_run_id=? AND asset_class='stock'
                   AND quote_status IN ('live','confirmed')""",
                (run_id,),
            ).fetchall()
            if len(rows) != len(stamps) or sorted(stamps) != sorted(meta["symbols"]):
                return {}
            result = {}
            end = datetime.fromisoformat(finished)
            if end.utcoffset() is None:
                return {}
            end = end.astimezone(ZoneInfo("Asia/Shanghai"))
            if end.date() != day or not time(9, 35) <= end.time() < time(9, 45):
                return {}
            for symbol, price, stamp, provider in rows:
                instant = datetime.fromisoformat(stamp)
                if (
                    instant.utcoffset() is None
                    or instant != datetime.fromisoformat(stamps[symbol])
                    or not 0 <= (end - instant).total_seconds() <= 300
                    or _positive_decimal(price) is None
                    or not provider
                ):
                    return {}
                local = instant.astimezone(ZoneInfo("Asia/Shanghai"))
                if local.date() != day:
                    return {}
                result[symbol] = {
                    "price": str(price),
                    "timestamp": local.isoformat(),
                    "provider": provider,
                    "run_id": run_id,
                }
            return result if len(result) == len(rows) else {}
    except (
        OSError,
        sqlite3.Error,
        KeyError,
        ValueError,
        TypeError,
        AttributeError,
        OverflowError,
    ):
        return {}


# Keep unverified rows in a range read: dropping one could manufacture a
# transition between two prices that were never consecutive observations.
_TICKET_POLLS = """
    SELECT q.price, q.timestamp, q.quote_source, q.provider_name, q.quote_instant_utc,
           q.created_at, r.finished_at, r.run_id, r.metadata_json, r.success_count,
           r.cache_hit_count, r.error_message
      FROM quote_snapshots q LEFT JOIN quote_fetch_runs r
        ON q.fetch_run_id=r.run_id AND q.asset_class='stock'
       AND q.quote_status='live' AND q.provider_status='live'
       AND q.stale_reason IS NULL AND q.captured_reason='scheduler_poll'
       AND q.provider_name=r.provider AND r.asset_type='stock'
       AND r.trigger='scheduler_poll' AND r.status='success'
       AND r.success_count>0 AND r.failure_count=0
     WHERE q.symbol=? AND q.instrument_type='stock'
"""


def _verified_poll(row: sqlite3.Row, symbol: str, cutoff: datetime) -> bool:
    if not row["run_id"] or _positive_decimal(row["price"]) is None:
        return False
    meta = json.loads(row["metadata_json"])
    count = row["success_count"]
    finished = row["finished_at"]
    instant = quote_timestamp_instant(row["timestamp"])
    return (
        isinstance(meta, dict)
        and meta.get("trigger") == "scheduler_poll"
        and isinstance(meta.get("success_symbols"), list)
        and meta["success_symbols"].count(symbol) == 1
        and count == len(meta["success_symbols"])
        and meta.get("quote_publication_completion_fingerprint")
        == _completion_digest(
            meta,
            finished,
            count,
            row["cache_hit_count"],
            row["error_message"],
            scheduler=True,
        )
        and instant.isoformat(timespec="microseconds") == row["quote_instant_utc"]
        and instant <= quote_timestamp_instant(finished) <= cutoff
    )


def verified_ticket_quote_run(
    app_path: Path,
    *,
    symbol: str,
    stamp: datetime,
    source: str,
    price: Decimal,
    published: datetime,
) -> str | None:
    """Match a later ticket quote to one completed stock poll before publication."""
    instant = quote_timestamp_instant(stamp)
    try:
        with closing(connect_sqlite(app_path, readonly=True)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                _TICKET_POLLS + " AND q.quote_instant_utc=? AND r.run_id IS NOT NULL",
                (symbol, instant.isoformat(timespec="microseconds")),
            ).fetchall()
        if len(rows) != 1:
            return None
        row = rows[0]
        if (
            row["quote_source"] == source
            and _positive_decimal(row["price"]) == price
            and _verified_poll(row, symbol, published)
        ):
            return str(row["run_id"])
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return None
    return None


def recent_ticket_polls(
    app_path: Path, *, symbol: str, after: datetime, as_of: datetime
) -> list[dict[str, Any]]:
    """Return the contiguous verified tail within a bounded alert window, newest first."""
    try:
        with closing(connect_sqlite(app_path, readonly=True)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                _TICKET_POLLS
                + """
                AND q.quote_instant_utc>? AND q.quote_instant_utc<=?
                ORDER BY q.quote_instant_utc DESC, q.id DESC""",
                (
                    symbol,
                    quote_timestamp_instant(after).isoformat(timespec="microseconds"),
                    quote_timestamp_instant(as_of).isoformat(timespec="microseconds"),
                ),
            ).fetchall()
        # A later write may carry an earlier exchange timestamp. Exclude
        # rows still invisible at the cutoff before checking adjacency, even
        # if the delayed tick would have invalidated the crossing.
        visible = []
        for row in rows:
            created = quote_timestamp_instant(row["created_at"])
            if created == quote_timestamp_instant(None):
                return []
            if (
                created <= as_of
                and quote_timestamp_instant(row["finished_at"]) <= as_of
            ):
                visible.append(row)
        verified = []
        for index, row in enumerate(visible):
            if (
                index + 1 < len(visible)
                and visible[index + 1]["quote_instant_utc"] == row["quote_instant_utc"]
            ):
                break
            if not _verified_poll(row, symbol, as_of):
                break
            verified.append(
                {
                    key: row[key]
                    for key in ("timestamp", "price", "quote_source", "provider_name")
                }
            )
        return verified
    except (OSError, sqlite3.Error, ValueError, TypeError):
        return []


class CandidateOutcomeReceiptReader:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._conn = connection
        self._receipts: dict[
            tuple[str, str], tuple[dict[str, Any] | None, str | None]
        ] = {}
        self._anchors: dict[date, dict[str, list[str]]] = {}
        self._records: dict[tuple[str, str], dict[str, tuple]] = {}
        self._comparisons: dict[tuple[date, date, str], dict[str, Any]] = {}

    def market_comparison(
        self, first: date, last: date, provider: str
    ) -> dict[str, Any]:
        """Descriptive matched-stock mean, not a tradable index or net benchmark."""
        key = (first, last, provider)
        if key not in self._comparisons:
            entry = self._records.get((first.isoformat(), provider), {})
            end = self._records.get((last.isoformat(), provider), {})
            moves = [
                end[s][5] / row[2] - 1
                for s, row in entry.items()
                if s in end
                and row[2] > 0
                and end[s][5] > 0
                and row[6] > 0
                and end[s][6] > 0
            ]
            self._comparisons[key] = {
                "matched_count": len(moves),
                "entry_count": len(entry),
                "mean_move_pct": 100 * sum(moves) / len(moves)
                if len(moves) > 1
                else None,
            }
        return self._comparisons[key]

    def anchor(
        self,
        day: date,
        *,
        symbol: str,
        allowed_fingerprints: set[str],
    ) -> tuple[dict[str, Any] | None, str | None]:
        if day not in self._anchors:
            sources: dict[str, list[str]] = {}
            for row in self._conn.execute(
                "SELECT provider_name,receipt_json FROM market_daily_ingestion_receipts WHERE trade_date=?",
                (day.isoformat(),),
            ):
                try:
                    key = json.loads(str(row["receipt_json"])).get(
                        "receipt_fingerprint"
                    )
                except (AttributeError, TypeError, ValueError):
                    continue
                if isinstance(key, str):
                    sources.setdefault(key, []).append(str(row["provider_name"]))
            self._anchors[day] = sources
        matches = [
            provider
            for key, providers in self._anchors[day].items()
            if key in allowed_fingerprints
            for provider in providers
        ]
        if len(matches) != 1:
            return None, "anchor_receipt_missing_or_ambiguous"
        return self.bar(day, symbol=symbol, provider=matches[0])

    def bar(
        self, day: date, *, symbol: str, provider: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        receipt, reason = self._receipt(day, provider)
        if receipt is None:
            return None, reason
        row = self._records[(day.isoformat(), provider)].get(symbol)
        if row is None:
            return None, "symbol_absent_from_verified_receipt"
        if _positive_decimal(row[6]) is None:
            return None, "symbol_session_not_traded"
        return {
            "session_date": day.isoformat(),
            "symbol": symbol,
            "provider": provider,
            "open": str(row[2]),
            "close": str(row[5]),
            "receipt_fingerprint": receipt["receipt_fingerprint"],
            "ingested_at_local": receipt["ingested_at_local"],
            "available_at": None,
            "available_at_verified": False,
        }, None

    def _receipt(
        self, day: date, provider: str
    ) -> tuple[dict[str, Any] | None, str | None]:
        key = (day.isoformat(), provider)
        if key in self._receipts:
            return self._receipts[key]
        row = self._conn.execute(
            """SELECT receipt_json, created_at
               FROM market_daily_ingestion_receipts
               WHERE trade_date=? AND provider_name=?""",
            key,
        ).fetchone()
        result: tuple[dict[str, Any] | None, str | None]
        if row is None:
            result = (None, "horizon_receipt_missing")
        else:
            records = None
            try:
                receipt = json.loads(str(row["receipt_json"]))
                valid = (
                    isinstance(receipt, dict)
                    and receipt.get("provider_name") == provider
                    and receipt.get("trade_date") == day.isoformat()
                    and (
                        records
                        := read_verified_market_daily_receipt_records_on_connection(
                            self._conn, receipt
                        )
                    )
                    is not None
                    and len({row[0] for row in records}) == len(records)
                )
            except (KeyError, TypeError, ValueError, sqlite3.Error):
                valid = False
            if not valid or records is None:
                result = (None, "daily_receipt_unverified")
            elif stock_receipt_uses_provider_units(receipt):
                result = (None, "historical_price_basis_unverified")
            else:
                self._records[key] = {bar[0]: bar for bar in records}
                result = (
                    {
                        **receipt,
                        "ingested_at_local": str(row["created_at"]),
                    },
                    None,
                )
        self._receipts[key] = result
        return result


def _positive_decimal(value: Any) -> Decimal | None:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return result if result.is_finite() and result > 0 else None
