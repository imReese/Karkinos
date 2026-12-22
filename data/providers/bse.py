"""Native Beijing exchange daily bars for independent checks of 920 stocks."""

from __future__ import annotations

import json
from datetime import date, datetime, time, timezone
from decimal import Decimal
from types import MappingProxyType
from zoneinfo import ZoneInfo

import requests

from core.types import InstrumentType
from data.market.capture import read_provider_capture, read_provider_raw_payload
from data.market.contracts import (
    DailyBarCapability,
    DailyBarProviderUnavailableError,
    DailyBarRequest,
    MarketDataProviderDescriptor,
    ProviderDailyBarBatch,
    ProviderDailyBarRow,
)
from data.market.provider_requests import (
    BatchProgress,
    ProviderRequestDeferred,
    provider_call,
)
from data.providers.akshare_sdk import provider_network_env
from data.providers.bse_sina_history import (
    FIELDS,
    _cached_native,
    _store_native,
    invalid_constant,
    number,
    parse_official_rows,
    request_for,
    unique_pairs,
)

BSE_DAILY_DESCRIPTOR = MarketDataProviderDescriptor(
    provider="bse_official",
    upstream_group="bse_official",
    adapter_version="karkinos.bse.official_daily",
    daily_bar_capabilities=(
        DailyBarCapability(
            endpoint="dayKline",
            instrument_types=(InstrumentType.STOCK,),
        ),
    ),
    supported_stock_prefixes=("920",),
)
_FORMAT = "bse.companyEcharts.original_jsonp"
_ENDPOINT = "bse_official.dayKline"
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _close(day: date) -> datetime:
    return datetime.combine(day, time(15), _SHANGHAI).astimezone(timezone.utc)


def _read_http(session, request, *, initial):
    with provider_network_env():
        response = session.get(
            request["url"],
            params=request["params"],
            headers=request["headers"],
            timeout=15,
            allow_redirects=False,
        )
        response.raise_for_status()
        # The exchange can set a session cookie and redirect to the exact
        # same URL. Never follow a server-supplied destination.
        if (
            initial
            and response.status_code == 302
            and response.cookies
            and response.headers.get("Location") == response.url
        ):
            return None
        if response.status_code != 200:
            raise DailyBarProviderUnavailableError("bse_history_http_unavailable")
        return response.content.decode("utf-8")


def _observations(call, symbol, start, end):
    if call["request"] != request_for("bse_official", symbol):
        raise ValueError("bse_daily_request_mismatch")
    rows, _ = parse_official_rows(call["body"].encode("utf-8"))
    for day, row in sorted(rows.items()):
        # The response includes the entire listing history and can include an
        # unfinished session. Only closed dates in the requested interval enter.
        if not start <= day <= end:
            continue
        values = tuple(number(row[k], k) for k in FIELDS)
        volume, amount = values[-2:]
        if volume == amount == 0:
            continue  # raw zero activity is not a verified suspension
        if volume <= 0 or amount <= 0 or volume % 1 or amount % Decimal("0.01"):
            raise ValueError("bse_daily_invalid_activity")
        yield day, values


class BseDailyBarProvider:
    descriptor = BSE_DAILY_DESCRIPTOR

    def __init__(self, *, fetch=None, clock=None):
        self._fetch = fetch
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def request_official(self, session, params):
        if self._fetch is not None:
            return provider_call(_ENDPOINT, self._fetch, params)
        body = provider_call(_ENDPOINT, _read_http, session, params, initial=True)
        if body is None:
            # Admission and lease checks apply to each HTTP request.
            return provider_call(_ENDPOINT, _read_http, session, params, initial=False)
        return body

    def fetch_daily_bars(self, request: DailyBarRequest) -> ProviderDailyBarBatch:
        now = self._clock()
        if now < _close(request.end_date):
            raise ValueError("bse_daily_session_not_closed")
        for key in request.instruments:
            if not self.descriptor.supports_daily_bar_instrument(key):
                raise ValueError("bse_daily_instrument_unsupported")
            request_for("bse_official", key.symbol)
        with requests.Session() as session:
            return self._fetch_batch(request, now, session)

    def _fetch_batch(self, request, now, session):
        progress = BatchProgress(self.descriptor, now)
        calls, bars = {}, []
        for key in request.instruments:
            symbol = key.symbol
            call = progress.read(symbol)
            fetched = call is None
            if call is None:
                params = request_for("bse_official", symbol)
                try:
                    body = self.request_official(session, params)
                except (OSError, ProviderRequestDeferred) as exc:
                    raise DailyBarProviderUnavailableError(
                        "bse_daily_fetch_failed"
                    ) from exc
                call = {"request": params, "body": body}
            for day, values in _observations(
                call, symbol, request.start_date, request.end_date
            ):
                bars.append(
                    ProviderDailyBarRow(
                        instrument=key,
                        session_date=day,
                        event_time=_close(day),
                        available_at=None,
                        open_value=values[0],
                        high_value=values[1],
                        low_value=values[2],
                        close_value=values[3],
                        volume=values[4],
                        amount=values[5],
                        suspended=False,
                    )
                )
            calls[symbol] = call
            if fetched:
                progress.save(symbol, call)
        return ProviderDailyBarBatch(
            provider=self.descriptor.provider,
            adapter_version=self.descriptor.adapter_version,
            payload_format=_FORMAT,
            started_at=progress.started_at,
            completed_at=self._clock(),
            raw_payload=json.dumps(
                calls, sort_keys=True, separators=(",", ":")
            ).encode(),
            rows=tuple(bars),
        )


def require_exchange_rows(store, materialization, bars, request_json):
    """Replay the exact raw requests and reported shares/CNY for a partition."""
    cap = read_provider_capture(store, materialization.capture_ref)
    if (
        cap.provider != "bse_official"
        or cap.operation != "daily_bars"
        or cap.adapter_version != BSE_DAILY_DESCRIPTOR.adapter_version
        or cap.payload_format != _FORMAT
        or cap.request_json != request_json
    ):
        raise ValueError("bse_daily_capture_mismatch")
    body = read_provider_raw_payload(store, cap)
    original = _cached_native(store, cap)
    if original is None:
        payload = json.loads(
            body, object_pairs_hook=unique_pairs, parse_constant=invalid_constant
        )
        request = json.loads(request_json)
        start, end = (
            date.fromisoformat(request[k]) for k in ("start_date", "end_date")
        )
        if (
            start > end
            or cap.started_at < _close(end)
            or sorted(payload)
            != sorted(
                k["symbol"]
                for k in request["instruments"]
                if k["instrument_type"] == "stock"
            )
        ):
            raise ValueError("bse_daily_scope_mismatch")
        original = {
            (symbol, day): values
            for symbol, call in payload.items()
            for day, values in _observations(call, symbol, start, end)
        }
        _store_native(store, cap, MappingProxyType(original))
    for bar in bars:
        if (
            bar.instrument.instrument_type is not InstrumentType.STOCK
            or bar.suspended
            or bar.event_time != _close(bar.session_date)
            or bar.available_at != cap.completed_at
            or bar.captured_at != cap.completed_at
            or original.get((bar.instrument.symbol, bar.session_date))
            != tuple(getattr(bar, k) for k in FIELDS)
        ):
            raise ValueError("bse_daily_native_row_mismatch")
