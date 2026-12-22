"""Fund NAV quote synchronization for scheduler-owned watchlists."""

from __future__ import annotations

import json
import logging
import math
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from core.types import AssetClass, InstrumentType, Symbol
from data.manager import build_sources
from data.market_data import (
    PUBLISHED_FUND_NAV_QUOTE_SOURCES,
    PUBLISHED_FUND_NAV_STATUSES,
    fund_nav_quote_status,
    has_unverified_fund_confirmation,
    is_fund_estimate_quote_source,
    is_healthy_published_fund_nav,
    is_supersedable_fund_nav,
)
from data.source_policy import MarketDataUseCase, source_policy_for_config
from data.source_routing import preferred_legacy_provider
from server.contracts.quote_ingestion import (
    fund_nav_pricing_date,
    quote_authority_conflict_fields,
    quote_timestamp_instant,
)
from server.persistence.financial_fact_event_payloads import quote_instant_storage_key
from server.projections.quote_status import quote_pricing_semantics
from server.services.market.hours import get_shanghai_now
from server.services.market.quotes import (
    build_quote_ingestion_command,
    persist_quote_ingestion,
)

logger = logging.getLogger(__name__)

FUND_NAV_SYNC_TTL_SECONDS = 15 * 60
_CONFIRMED_FUND_NAV_SOURCES = PUBLISHED_FUND_NAV_QUOTE_SOURCES
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_UNRESOLVABLE_SOURCE_TOKENS = frozenset({"", "unknown", "none", "null"})


@dataclass(slots=True)
class FundNavSyncResult:
    refreshed: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)
    quotes: dict[str, dict[str, Any]] = field(default_factory=dict)
    skipped_details: dict[str, dict[str, Any]] = field(default_factory=dict)
    run_id: str | None = None
    request_id: str | None = None
    idempotent_replay: bool = False


class FundNavSyncIdempotencyConflict(ValueError):
    """Raised when one request id is reused with a different ingestion scope."""


def _request_run_id(request_id: str | None) -> tuple[str | None, str | None]:
    value = str(request_id or "").strip()
    if not value:
        return None, None
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,127}", value):
        raise ValueError("invalid fund NAV ingestion request id")
    return value, f"fund_nav_sync:request:{value}"


def _run_metadata(row: dict[str, Any]) -> dict[str, Any]:
    metadata = row.get("metadata")
    if isinstance(metadata, dict):
        return metadata
    raw = row.get("metadata_json")
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if str(item).strip()]


def _replay_fund_nav_result(
    row: dict[str, Any],
    *,
    request_id: str,
    expected_symbols: list[str],
    confirmation_only: bool,
    expected_target_date: str | None,
    manual_explicit_trigger: bool,
) -> FundNavSyncResult:
    metadata = _run_metadata(row)
    persisted_symbols = _string_list(
        metadata.get("request_scope_symbols") or metadata.get("requested_symbols")
    )
    if (
        persisted_symbols != expected_symbols
        or bool(metadata.get("confirmation_only")) is not confirmation_only
        or str(metadata.get("target_date") or "") != str(expected_target_date or "")
        or bool(metadata.get("manual_explicit_trigger")) is not manual_explicit_trigger
    ):
        raise FundNavSyncIdempotencyConflict(
            "fund NAV ingestion request id was reused with a different payload"
        )

    failed_details = metadata.get("failed_details")
    failed = (
        {str(key): str(value) for key, value in failed_details.items()}
        if isinstance(failed_details, dict)
        else {
            symbol: str(row.get("error_message") or "previous ingestion failed")
            for symbol in _string_list(metadata.get("failed_symbols"))
        }
    )
    refreshed = _string_list(metadata.get("refreshed_symbols"))
    publication_ready = bool(
        str(row.get("status") or "") in {"success", "partial", "partial_success"}
        and str(metadata.get("valuation_snapshot_id") or "").strip()
    )
    if refreshed and not publication_ready:
        refreshed = []
        failed.setdefault("__publication__", "quote_batch_publication_failed")
    raw_skipped_details = metadata.get("skipped_details")
    skipped_details = (
        {
            str(key): dict(value)
            for key, value in raw_skipped_details.items()
            if isinstance(value, dict)
        }
        if isinstance(raw_skipped_details, dict)
        else {}
    )
    return FundNavSyncResult(
        refreshed=refreshed,
        skipped=_string_list(metadata.get("skipped_symbols")),
        failed=failed,
        skipped_details=skipped_details,
        run_id=str(row["run_id"]),
        request_id=request_id,
        idempotent_replay=True,
    )


def _open_end_fund_symbols(
    watchlist: list[tuple[Symbol, InstrumentType | AssetClass | str]],
) -> list[str]:
    """Select only explicit open-end funds; broad FUND is not authoritative."""

    symbols: list[str] = []
    for symbol, raw_identity in watchlist:
        if isinstance(raw_identity, InstrumentType):
            instrument_type = raw_identity
        elif isinstance(raw_identity, AssetClass):
            if raw_identity is AssetClass.FUND:
                raise ValueError(
                    f"canonical fund instrument type is required for {symbol}"
                )
            instrument_type = InstrumentType.from_persisted(raw_identity.value)
        else:
            instrument_type = InstrumentType.from_persisted(raw_identity)
        if instrument_type is InstrumentType.OPEN_END_FUND:
            symbols.append(str(symbol))
    return symbols


def _parse_timestamp(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None


def _fund_quote_due(
    quote: dict[str, Any] | None,
    *,
    now: datetime,
    ttl_seconds: int,
) -> bool:
    if ttl_seconds <= 0 or not quote:
        return True
    timestamp = _parse_timestamp(
        quote.get("timestamp")
        or quote.get("quote_timestamp")
        or quote.get("captured_at")
    )
    if timestamp is None:
        return True
    if timestamp.tzinfo is not None and now.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=None)
    return (now - timestamp).total_seconds() >= ttl_seconds


def is_confirmed_fund_nav_quote(
    quote: dict[str, Any] | None,
    *,
    target_date: str,
) -> bool:
    """Return whether one persisted fund fact is a usable confirmed NAV."""

    if not isinstance(quote, dict):
        return False
    quote_source = (
        str(quote.get("quote_source") or quote.get("source") or "").strip().lower()
    )
    if quote_source not in _CONFIRMED_FUND_NAV_SOURCES:
        return False
    if str(quote.get("nav_date") or "").strip() != target_date:
        return False
    try:
        price = float(quote.get("price"))
    except (TypeError, ValueError):
        return False
    return bool(
        math.isfinite(price)
        and price > 0
        and str(quote.get("provider_status") or "").strip().lower() == "live"
        and str(quote.get("quote_status") or "").strip().lower()
        in {"confirmed", "live"}
        and quote.get("stale_reason") in {None, ""}
    )


def _fund_nav_sources(config: Any) -> dict[str, Any]:
    """Build configured FUND_NAV adapters through the injectable legacy seam."""
    return build_sources(
        data_source=getattr(config, "data_source", None),
        tushare_token=str(getattr(config, "tushare_token", "") or ""),
    )


def _fund_nav_candidate_names(
    config: Any,
    sources: dict[str, Any],
) -> tuple[str, ...]:
    try:
        return (
            source_policy_for_config(config)
            .route(MarketDataUseCase.FUND_NAV)
            .candidates
        )
    except ValueError as exc:
        if not str(exc).startswith("legacy_market_source_provider_unsupported:"):
            raise
        configured = str(getattr(config, "data_source", "") or "").strip().lower()
        if configured and configured in sources:
            return (configured,) + tuple(name for name in sources if name != configured)
        raise


def _preferred_fund_nav_provider(config: Any) -> str:
    try:
        return preferred_legacy_provider(
            config,
            MarketDataUseCase.FUND_NAV,
        )
    except ValueError as exc:
        if not str(exc).startswith("legacy_market_source_provider_unsupported:"):
            raise
        sources = _fund_nav_sources(config)
        names = _fund_nav_candidate_names(config, sources)
        if not names:
            raise
        return names[0]


def _source_chain(
    config: Any,
    *,
    confirmation_only: bool = False,
) -> list[tuple[str, Any]]:
    # confirmation_only intentionally shares the same policy ordering. Provider
    # output semantics decide whether a returned value is confirmed.
    del confirmation_only
    sources = _fund_nav_sources(config)
    names = _fund_nav_candidate_names(config, sources)
    return [(name, sources[name]) for name in names if name in sources]


def normalize_fund_nav_snapshot(
    *,
    symbol: str,
    snapshot: dict[str, Any],
    source_name: str,
    now: datetime,
) -> dict[str, Any]:
    price = snapshot.get("price")
    if price is None or str(price).strip() == "":
        raise ValueError("fund snapshot missing price")
    quote_source = str(
        snapshot.get("quote_source") or snapshot.get("source") or source_name
    )
    provider_name = str(
        snapshot.get("provider_name") or snapshot.get("provider") or source_name
    )
    timestamp = str(
        snapshot.get("timestamp") or snapshot.get("quote_timestamp") or ""
    ).strip()
    if not timestamp:
        raise ValueError(
            str(
                snapshot.get("stale_reason") or "fund snapshot missing source timestamp"
            )
        )
    nav_date = snapshot.get("nav_date")
    if not nav_date and quote_source.strip().lower() in _CONFIRMED_FUND_NAV_SOURCES:
        nav_date = fund_nav_pricing_date(None, timestamp)
        if not nav_date:
            raise ValueError("missing_nav_date")
    is_estimate = is_fund_estimate_quote_source(quote_source)
    provider_status = str(snapshot.get("provider_status") or "live").strip().lower()
    stale_reason = snapshot.get("stale_reason") or None
    quote_status = fund_nav_quote_status(
        quote_source, snapshot.get("quote_status"), provider_status, stale_reason
    )
    previous_close = (
        float(snapshot["previous_close"])
        if snapshot.get("previous_close") not in {None, ""}
        else None
    )
    change = (
        float(snapshot["change"])
        if snapshot.get("change") not in {None, ""}
        else (
            float(snapshot["day_change_value"])
            if snapshot.get("day_change_value") not in {None, ""}
            else None
        )
    )
    change_percent = (
        float(snapshot["change_percent"])
        if snapshot.get("change_percent") not in {None, ""}
        else (
            float(snapshot["day_change_pct"])
            if snapshot.get("day_change_pct") not in {None, ""}
            else None
        )
    )
    turnover = (
        float(snapshot["turnover"])
        if snapshot.get("turnover") not in {None, ""}
        else (
            float(snapshot["amount"])
            if snapshot.get("amount") not in {None, ""}
            else None
        )
    )
    volume = (
        0.0
        if (is_estimate and snapshot.get("volume") in {None, ""})
        else (
            float(snapshot["volume"])
            if snapshot.get("volume") not in {None, ""}
            else None
        )
    )
    return {
        "symbol": symbol,
        "asset_class": AssetClass.FUND.value,
        "instrument_type": InstrumentType.OPEN_END_FUND.value,
        "price": float(price),
        "previous_close": previous_close,
        "previous_close_date": snapshot.get("previous_close_date"),
        "change": change,
        "change_percent": change_percent,
        "turnover": turnover,
        "volume": volume,
        "timestamp": timestamp,
        "quote_source": quote_source,
        "provider_name": provider_name,
        "provider_status": provider_status,
        "quote_status": quote_status,
        "stale_reason": stale_reason,
        "captured_reason": "fund_nav_sync",
        "nav_date": nav_date,
        "display_name": snapshot.get("display_name")
        or snapshot.get("name")
        or snapshot.get("asset_name"),
        "provider_symbol": snapshot.get("provider_symbol") or symbol,
        "source": snapshot.get("source") or quote_source,
    }


def _effective_fund_nav_date(quote: dict[str, Any]) -> str:
    return fund_nav_pricing_date(
        quote.get("nav_date"), quote.get("timestamp") or quote.get("quote_timestamp")
    )


def _is_healthy_published_nav_fact(row: dict[str, Any]) -> bool:
    quote_source = str(row.get("quote_source") or "").strip().lower()
    if quote_source not in PUBLISHED_FUND_NAV_QUOTE_SOURCES:
        return False
    semantics = quote_pricing_semantics({**row, "asset_type": "open_end_fund"})
    if (
        semantics.get("pricing_kind") != "published_nav"
        or semantics.get("pricing_authority") != "authoritative"
    ):
        return False
    status = fund_nav_quote_status(
        quote_source,
        row.get("quote_status"),
        row.get("provider_status"),
        row.get("stale_reason"),
    )
    return status in PUBLISHED_FUND_NAV_STATUSES


def _read_fund_precedence_facts(
    db: Any,
    symbol: str,
    *,
    quote_timestamp: str | None,
    nav_date: str,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[dict[str, Any]]]:
    if db is None:
        return None, [], []
    precedence_reader = getattr(db, "list_fund_quote_precedence_facts_sync", None)
    if callable(precedence_reader):
        context = (
            precedence_reader(
                symbol, quote_timestamp=quote_timestamp, nav_date=nav_date
            )
            or {}
        )
        return (
            context.get("latest_quote"),
            list(context.get("published_nav_rows") or ()),
            list(context.get("same_instant_rows") or ()),
        )
    latest_reader = getattr(db, "get_latest_quote_sync", None)
    if not callable(latest_reader):
        return None, [], []
    latest = latest_reader(symbol, asset_type=InstrumentType.OPEN_END_FUND.value)
    if latest is None:
        latest = latest_reader(symbol, asset_type="fund")
    if latest is None:
        return None, [], []
    published_rows = [latest] if _is_healthy_published_nav_fact(latest) else []
    if quote_timestamp is None:
        return latest, published_rows, []
    same_instant_rows = (
        [latest]
        if quote_instant_storage_key(
            latest.get("timestamp") or latest.get("quote_timestamp")
        )
        == quote_instant_storage_key(quote_timestamp)
        else []
    )
    return latest, published_rows, same_instant_rows


def has_confirmed_fund_nav(db: Any, symbol: str, *, target_date: str) -> bool:
    """A newer intraday estimate must not hide a published NAV for an earlier day."""
    latest, published, _ = _read_fund_precedence_facts(
        db, symbol, quote_timestamp=None, nav_date=target_date
    )
    if latest:
        published.append(latest)
    peers = [
        row
        for row in published
        if _effective_fund_nav_date(row) == target_date
        and _is_healthy_published_nav_fact(row)
    ]
    confirmed = next(
        (
            row
            for row in peers
            if is_confirmed_fund_nav_quote(row, target_date=target_date)
        ),
        None,
    )
    return confirmed is not None and all(
        "price" not in quote_authority_conflict_fields(confirmed, row) for row in peers
    )


def _has_conflicting_published_navs(rows: list[dict[str, Any]]) -> bool:
    for idx, left in enumerate(rows):
        left_instant = quote_instant_storage_key(
            left.get("timestamp") or left.get("quote_timestamp")
        )
        left_date = _effective_fund_nav_date(left)
        for right in rows[idx + 1 :]:
            right_instant = quote_instant_storage_key(
                right.get("timestamp") or right.get("quote_timestamp")
            )
            right_date = _effective_fund_nav_date(right)
            if left_instant != right_instant and (
                not left_date or left_date != right_date
            ):
                continue
            if left_date != right_date or "price" in quote_authority_conflict_fields(
                left, right
            ):
                return True
    return False


def _dedupe_snapshot_facts(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    deduped: dict[tuple[Any, str, str, Any], dict[str, Any]] = {}
    for row in rows:
        key = (
            row.get("id"),
            str(row.get("quote_source") or "").strip().lower(),
            str(row.get("timestamp") or row.get("quote_timestamp") or ""),
            row.get("price"),
        )
        deduped.setdefault(key, row)
    return list(deduped.values())


def _evaluate_fund_quote_precedence(
    db: Any,
    symbol: str,
    quote: dict[str, Any],
) -> tuple[str, Any]:
    """Classify one incoming fund snapshot against persisted published NAV facts."""

    incoming_source = str(quote.get("quote_source") or "").strip().lower()
    if (
        incoming_source in _UNRESOLVABLE_SOURCE_TOKENS
        or has_unverified_fund_confirmation(incoming_source, quote.get("quote_status"))
    ):
        return "block", "fund_quote_source_unresolvable"
    incoming_quote_status = quote.get("quote_status")
    source_is_confirmed = is_healthy_published_fund_nav(
        incoming_source,
        incoming_quote_status,
        quote.get("provider_status"),
        quote.get("stale_reason"),
    )
    supersedable = is_supersedable_fund_nav(incoming_source, incoming_quote_status)
    if incoming_source in PUBLISHED_FUND_NAV_QUOTE_SOURCES and not (
        source_is_confirmed or supersedable
    ):
        # An explicitly degraded observation has no authority to challenge a published price.
        return "stage", None

    incoming_nav_date = _effective_fund_nav_date(quote)
    latest_quote, published_nav_rows, same_instant_rows = _read_fund_precedence_facts(
        db,
        symbol,
        quote_timestamp=str(quote["timestamp"]),
        nav_date=incoming_nav_date,
    )
    healthy_published = _dedupe_snapshot_facts(
        [
            row
            for row in [
                *published_nav_rows,
                *same_instant_rows,
                *([latest_quote] if latest_quote else []),
            ]
            if _is_healthy_published_nav_fact(row)
        ]
    )
    if _has_conflicting_published_navs(healthy_published):
        return "block", "conflicting_published_nav_facts"

    if not source_is_confirmed and not supersedable:
        if healthy_published or same_instant_rows:
            return "block", "fund_quote_source_unresolvable"
        if latest_quote is not None and (
            set(quote_authority_conflict_fields(latest_quote, quote))
            & {"price", "nav_date", "quote_source"}
        ):
            return "block", "fund_quote_source_unresolvable"
        return "stage", None

    incoming_instant_key = quote_instant_storage_key(quote["timestamp"])

    if source_is_confirmed:
        for prior in healthy_published:
            prior_instant_key = quote_instant_storage_key(
                prior.get("timestamp") or prior.get("quote_timestamp")
            )
            prior_nav_date = _effective_fund_nav_date(prior)
            if prior_instant_key != incoming_instant_key and (
                not incoming_nav_date or incoming_nav_date != prior_nav_date
            ):
                continue
            if (
                prior_nav_date != incoming_nav_date
                or "price" in quote_authority_conflict_fields(prior, quote)
            ):
                return "block", "confirmed_fund_nav_conflict"
        return "stage", None

    # Earlier or same-session estimates and stale observations yield to a published NAV.
    incoming_instant = quote_timestamp_instant(quote["timestamp"])
    covering_navs: list[dict[str, Any]] = []
    for prior in healthy_published:
        prior_ts = str(prior.get("timestamp") or prior.get("quote_timestamp") or "")
        prior_instant = quote_timestamp_instant(prior_ts)
        prior_nav_date = _effective_fund_nav_date(prior)
        if incoming_instant <= prior_instant or (
            prior_nav_date and incoming_obs_date_lte(quote, prior_nav_date)
        ):
            covering_navs.append(prior)
    if not covering_navs:
        return "stage", None

    authoritative = max(
        covering_navs,
        key=lambda row: (
            _effective_fund_nav_date(row),
            quote_timestamp_instant(
                str(row.get("timestamp") or row.get("quote_timestamp") or "")
            ),
            int(row.get("id") or 0),
        ),
    )
    authoritative_ts = str(
        authoritative.get("timestamp") or authoritative.get("quote_timestamp") or ""
    )
    return (
        "superseded",
        {
            "disposition": "superseded_by_published_nav",
            "reason": "superseded_by_published_nav",
            "incoming_quote_source": quote["quote_source"],
            "incoming_quote_status": incoming_quote_status,
            "incoming_provider_status": quote.get("provider_status"),
            "incoming_stale_reason": quote.get("stale_reason"),
            "incoming_quote_timestamp": quote["timestamp"],
            "incoming_nav_date": quote.get("nav_date"),
            "incoming_price": quote["price"],
            "authoritative_quote_source": authoritative.get("quote_source"),
            "authoritative_quote_timestamp": authoritative_ts,
            "authoritative_nav_date": authoritative.get("nav_date"),
            "authoritative_price": authoritative.get("price"),
            "latest_quote_untouched": True,
        },
    )


def incoming_obs_date_lte(quote: dict[str, Any], prior_nav_date: str) -> bool:
    obs_date = (
        quote_timestamp_instant(str(quote["timestamp"]))
        .astimezone(_SHANGHAI_TZ)
        .date()
        .isoformat()
    )
    return obs_date <= prior_nav_date


def _persist_fund_quote(
    db: Any,
    quote: dict[str, Any],
    *,
    now: datetime,
    fetch_run_id: str,
) -> None:
    command = build_quote_ingestion_command(
        symbol=str(quote["symbol"]),
        asset_type=InstrumentType.OPEN_END_FUND.value,
        snapshot=quote,
        quote_source=str(quote["quote_source"]),
        provider_name=str(quote["provider_name"]),
        provider_status=str(quote["provider_status"]),
        quote_status=str(quote["quote_status"]),
        captured_reason=str(quote["captured_reason"]),
        captured_at=now.isoformat(),
        nav_date=str(quote["nav_date"]) if quote.get("nav_date") else None,
        fetch_run_id=fetch_run_id,
    )
    persist_quote_ingestion(db, command)


def refresh_fund_nav_quotes(
    config: Any,
    db: Any,
    watchlist: list[tuple[Symbol, InstrumentType | AssetClass | str]],
    latest_quotes: dict[str, dict[str, Any]],
    *,
    now: datetime | None = None,
    ttl_seconds: int = FUND_NAV_SYNC_TTL_SECONDS,
    confirmation_only: bool = False,
    target_date: str | None = None,
    request_id: str | None = None,
    manual_explicit_trigger: bool = False,
) -> FundNavSyncResult:
    """Refresh open-end fund NAV/estimate quotes and materialize latest prices."""
    current = now or datetime.now()
    confirmation_target_date = (
        str(target_date).strip()
        if target_date is not None
        else get_shanghai_now(current).date().isoformat()
    )
    if confirmation_only:
        try:
            date.fromisoformat(confirmation_target_date)
        except ValueError as exc:
            raise ValueError("invalid confirmed fund NAV target date") from exc
    normalized_request_id, request_run_id = _request_run_id(request_id)
    result = FundNavSyncResult(request_id=normalized_request_id)
    fund_symbols = _open_end_fund_symbols(watchlist)
    if not fund_symbols:
        return result

    get_run = getattr(db, "get_quote_fetch_run", None)
    if request_run_id is not None and not callable(get_run):
        raise RuntimeError("fund NAV idempotency storage unavailable")
    if request_run_id is not None:
        existing_run = get_run(request_run_id)
        if existing_run is not None:
            return _replay_fund_nav_result(
                existing_run,
                request_id=normalized_request_id or "",
                expected_symbols=fund_symbols,
                confirmation_only=confirmation_only,
                expected_target_date=(
                    confirmation_target_date if confirmation_only else None
                ),
                manual_explicit_trigger=manual_explicit_trigger,
            )

    due_symbols = []
    for symbol in fund_symbols:
        if confirmation_only:
            due = ttl_seconds <= 0 or not has_confirmed_fund_nav(
                db, symbol, target_date=confirmation_target_date
            )
        else:
            due = _fund_quote_due(
                latest_quotes.get(symbol), now=current, ttl_seconds=ttl_seconds
            )
        if due:
            due_symbols.append(symbol)
        else:
            result.skipped.append(symbol)
    if not due_symbols:
        return result

    run_id = request_run_id or f"fund_nav_sync:{current.isoformat()}:{uuid.uuid4().hex}"
    result.run_id = run_id
    create_run = getattr(db, "create_quote_fetch_run", None)
    finish_run = getattr(db, "finish_quote_fetch_run", None)
    if request_run_id is not None and not callable(create_run):
        raise RuntimeError("fund NAV idempotency storage unavailable")
    if callable(create_run):
        try:
            create_run(
                run_id=run_id,
                started_at=current.isoformat(),
                trigger="fund_nav_sync",
                provider=_preferred_fund_nav_provider(config),
                asset_type=InstrumentType.OPEN_END_FUND.value,
                symbol_count=len(due_symbols),
                status="running",
                metadata={
                    "request_id": normalized_request_id,
                    "request_scope_symbols": fund_symbols,
                    "requested_symbols": due_symbols,
                    "confirmation_only": confirmation_only,
                    "target_date": (
                        confirmation_target_date if confirmation_only else None
                    ),
                    "manual_explicit_trigger": manual_explicit_trigger,
                },
            )
        except Exception:
            existing_run = get_run(run_id) if callable(get_run) else None
            if normalized_request_id and existing_run is not None:
                return _replay_fund_nav_result(
                    existing_run,
                    request_id=normalized_request_id,
                    expected_symbols=fund_symbols,
                    confirmation_only=confirmation_only,
                    expected_target_date=(
                        confirmation_target_date if confirmation_only else None
                    ),
                    manual_explicit_trigger=manual_explicit_trigger,
                )
            raise

    sources = _source_chain(config, confirmation_only=confirmation_only)
    if not sources:
        for symbol in due_symbols:
            result.failed[symbol] = "no fund quote source configured"
        if callable(finish_run):
            finish_run(
                run_id=run_id,
                finished_at=current.isoformat(),
                status="failed",
                failure_count=len(due_symbols),
                error_message="no fund quote source configured",
                metadata={
                    "request_id": normalized_request_id,
                    "request_scope_symbols": fund_symbols,
                    "requested_symbols": due_symbols,
                    "refreshed_symbols": [],
                    "skipped_symbols": result.skipped,
                    "failed_symbols": sorted(result.failed),
                    "failed_details": result.failed,
                    "confirmation_only": confirmation_only,
                    "target_date": (
                        confirmation_target_date if confirmation_only else None
                    ),
                    "manual_explicit_trigger": manual_explicit_trigger,
                },
            )
        return result

    pending_quotes: dict[str, dict[str, Any]] = {}
    for symbol in due_symbols:
        last_error: str | None = None
        for source_name, source in sources:
            try:
                fetch_confirmed = getattr(source, "fetch_confirmed_fund_nav", None)
                snapshot = (
                    fetch_confirmed(Symbol(symbol))
                    if confirmation_only and callable(fetch_confirmed)
                    else source.fetch_latest(Symbol(symbol), AssetClass.FUND)
                )
                if snapshot is None:
                    raise ValueError("fund source returned no snapshot")
                quote_source = (
                    str(snapshot.get("quote_source") or snapshot.get("source") or "")
                    .strip()
                    .lower()
                )
                if (
                    confirmation_only
                    and quote_source not in _CONFIRMED_FUND_NAV_SOURCES
                ):
                    raise ValueError("fund source returned an unconfirmed NAV estimate")
                quote = normalize_fund_nav_snapshot(
                    symbol=symbol,
                    snapshot=dict(snapshot),
                    source_name=source_name,
                    now=current,
                )
                if quote["quote_status"] == "error":
                    raise ValueError(
                        str(quote.get("stale_reason") or "fund source provider error")
                    )
                if confirmation_only and not is_confirmed_fund_nav_quote(
                    quote, target_date=confirmation_target_date
                ):
                    raise ValueError(
                        "confirmed fund NAV is not published for the target date"
                    )
                pending_quotes[symbol] = quote
                last_error = None
                break
            except Exception as exc:
                last_error = str(exc)
                logger.debug(
                    "Fund NAV refresh failed for %s via %s",
                    symbol,
                    source_name,
                    exc_info=True,
                )
        if last_error is not None:
            result.failed[symbol] = last_error

    # External provider I/O completes before any account valuation input is
    # changed. This keeps a slow or partially fetched batch from exposing a
    # long-lived, unpublished quote set to financial reads.
    staged_quotes: dict[str, dict[str, Any]] = {}
    superseded_symbols: list[str] = []
    for symbol, quote in pending_quotes.items():
        disposition_kind, disposition_payload = _evaluate_fund_quote_precedence(
            db,
            symbol,
            quote,
        )
        if disposition_kind == "superseded":
            result.skipped.append(symbol)
            superseded_symbols.append(symbol)
            result.skipped_details[symbol] = dict(disposition_payload)
            logger.info(
                "Skipped fund NAV observation for %s: superseded_by_published_nav",
                symbol,
            )
            continue
        if disposition_kind == "block":
            if has_unverified_fund_confirmation(
                quote["quote_source"], quote["quote_status"]
            ) or not callable(getattr(db, "finish_quote_fetch_run", None)):
                result.failed[symbol] = str(disposition_payload)
                logger.warning(
                    "Rejected fund NAV quote for %s: %s",
                    symbol,
                    disposition_payload,
                )
                continue
            logger.warning(
                "Routing conflicted/unresolved fund NAV quote for %s to publication failure lane: %s",
                symbol,
                disposition_payload,
            )
        try:
            if db is not None:
                _persist_fund_quote(
                    db,
                    quote,
                    now=current,
                    fetch_run_id=run_id,
                )
            staged_quotes[symbol] = quote
            result.refreshed.append(symbol)
        except Exception as exc:
            result.failed[symbol] = str(exc)
            logger.exception("Failed to persist fund NAV quote for %s", symbol)

    finished: dict[str, Any] | None = None
    if callable(finish_run):
        success_count = len(result.refreshed)
        symbol_failure_count = sum(
            1 for symbol in due_symbols if symbol in result.failed
        )
        failure_count = symbol_failure_count
        if failure_count and not success_count:
            status = "failed"
        elif failure_count:
            status = "partial_success"
        else:
            status = "success"
        try:
            finished = finish_run(
                run_id=run_id,
                finished_at=datetime.now().isoformat(),
                status=status,
                success_count=success_count,
                failure_count=failure_count,
                error_message=None,
                metadata={
                    "request_id": normalized_request_id,
                    "request_scope_symbols": fund_symbols,
                    "requested_symbols": due_symbols,
                    "refreshed_symbols": result.refreshed,
                    "skipped_symbols": result.skipped,
                    "superseded_symbols": superseded_symbols,
                    "skipped_details": result.skipped_details,
                    "failed_symbols": sorted(
                        symbol
                        for symbol in result.failed
                        if not symbol.startswith("__")
                    ),
                    "failed_details": result.failed,
                    "confirmation_only": confirmation_only,
                    "target_date": (
                        confirmation_target_date if confirmation_only else None
                    ),
                    "manual_explicit_trigger": manual_explicit_trigger,
                },
            )
        except Exception:
            logger.exception("Failed to publish staged fund NAV quote batch")
            result.failed["__publication__"] = "quote_batch_publication_failed"
            result.refreshed.clear()
            return result
    metadata = _run_metadata(finished) if isinstance(finished, dict) else {}
    terminal_success = isinstance(finished, dict) and finished.get("status") in {
        "success",
        "partial",
        "partial_success",
    }
    if staged_quotes:
        completion_verified = terminal_success and bool(
            metadata.get("valuation_snapshot_id")
        )
    elif callable(finish_run) and superseded_symbols and not result.failed:
        completion_verified = (
            terminal_success
            and metadata.get("valuation_snapshot_publication")
            == "not_required_superseded"
        )
    else:
        completion_verified = True
    if not completion_verified:
        result.failed["__publication__"] = "quote_batch_publication_failed"
        result.refreshed.clear()
        return result
    current_reader = getattr(db, "get_latest_quote_sync", None)
    for symbol, quote in staged_quotes.items():
        if callable(current_reader):
            # A historical observation may have been accepted without advancing the current row.
            persisted = current_reader(
                symbol, asset_type=InstrumentType.OPEN_END_FUND.value
            )
            if persisted is None:
                continue
            quote = {
                **persisted,
                "timestamp": persisted["quote_timestamp"],
                "asset_class": AssetClass.FUND.value,
                "instrument_type": InstrumentType.OPEN_END_FUND.value,
            }
        cached_quote = {
            "price": quote["price"],
            "volume": quote["volume"],
            "timestamp": quote["timestamp"],
            "asset_class": quote["asset_class"],
            "instrument_type": quote["instrument_type"],
            "quote_source": quote["quote_source"],
            "provider_name": quote["provider_name"],
            "quote_status": quote["quote_status"],
            "provider_status": quote["provider_status"],
            "stale_reason": quote.get("stale_reason"),
            "captured_reason": quote["captured_reason"],
            "nav_date": quote["nav_date"],
        }
        latest_quotes[symbol] = cached_quote
        result.quotes[symbol] = cached_quote
    return result


__all__ = [
    "FUND_NAV_SYNC_TTL_SECONDS",
    "FundNavSyncIdempotencyConflict",
    "FundNavSyncResult",
    "has_confirmed_fund_nav",
    "is_confirmed_fund_nav_quote",
    "refresh_fund_nav_quotes",
]
