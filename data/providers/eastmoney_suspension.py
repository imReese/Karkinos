"""Single-page Eastmoney suspension comparison. Never grants a halt on its own."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import requests

from data.market.capture import capture_provider_payload, read_provider_raw_payload
from data.market.provider_requests import ProviderRequestDeferred, provider_call
from data.providers.akshare_sdk import provider_network_env
from domain.instrument import a_share_identity

_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _request(day: date) -> dict:
    return {
        "url": _URL,
        "params": {
            "sortColumns": "SUSPEND_START_DATE",
            "sortTypes": "-1",
            "pageSize": "500",
            "pageNumber": "1",
            "reportName": "RPT_CUSTOM_SUSPEND_DATA_INTERFACE",
            "columns": "ALL",
            "source": "WEB",
            "client": "WEB",
            "filter": f"""(MARKET="全部")(DATETIME='{day.isoformat()}')""",
        },
    }


def _download(request):
    with provider_network_env():
        response = requests.get(
            **request,
            headers={"Referer": "https://data.eastmoney.com/tfpxx/index.html"},
            timeout=8,
        )
        response.raise_for_status()
        return response.content


def _instant(value):
    return datetime.strptime(value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_SHANGHAI)


def _observations(body, day, symbols, captured_at):
    opening = datetime.combine(day, time(9, 30), _SHANGHAI)
    close = datetime.combine(day, time(15), _SHANGHAI)
    if captured_at < close or body.get("success") is not True:
        raise ValueError("eastmoney_status_unavailable")
    result = body["result"]
    rows = result["data"]
    if (
        result["pages"] != 1
        or not isinstance(rows, list)
        or not 0 < len(rows) <= 500
        or result["count"] != len(rows)
    ):
        raise ValueError("eastmoney_status_page_incomplete")
    observations = {}
    continuing = {}
    scheduled = {}
    seen = set()
    for row in rows:
        symbol = row["SECURITY_CODE"]
        if symbol not in symbols:
            continue
        if symbol in seen:
            raise ValueError("eastmoney_status_duplicate")
        seen.add(symbol)
        identity = a_share_identity(symbol)
        exchange = {"SSE": "SH", "SZSE": "SZ"}.get((identity or {}).get("exchange", ""))
        if not exchange or row["SECUCODE"] != f"{symbol}.{exchange}":
            raise ValueError("eastmoney_status_identity_invalid")
        start = _instant(row["SUSPEND_START_TIME"])
        end = (
            _instant(row["SUSPEND_END_TIME"])
            if row["SUSPEND_END_TIME"] is not None
            else None
        )
        if end is not None and end <= start:
            raise ValueError("eastmoney_status_interval_invalid")
        # The dated endpoint can also list next-session announcements.
        if start >= close or (end and end <= opening):
            continue
        if start > opening or (end and end < close):
            observations[symbol] = "partial"
            continue
        open_notice = end is None or end > captured_at
        observations[symbol] = "open" if open_notice else "full"
        # A continuous halt may end at today's close. Its start still needs
        # an exchange match and both dated closing proofs for this session.
        if (
            row.get("SUSPEND_EXPIRE") == "连续停牌"
            and start.time() == time(9, 30)
            and row.get("SUSPEND_START_DATE") == f"{start.date()} 00:00:00"
            and (
                end is None or end == close or (end > captured_at and end.date() > day)
            )
        ):
            continuing[symbol] = start.date()
            if (
                exchange == "SH"
                and end is not None
                and end > captured_at
                and end.date() > day
                and end.time() == time(15)
            ):
                scheduled[symbol] = (start.date(), end.date())
        elif (
            exchange == "SZ"
            and row.get("SUSPEND_EXPIRE") == "停牌一天"
            and row.get("SUSPEND_START_DATE") == f"{day} 00:00:00"
            and start == opening
            and end == close
        ):
            scheduled[symbol] = (day, day)
    return observations, continuing, scheduled


def read_suspensions(store, capture, day, symbols):
    if (
        capture.provider != "eastmoney"
        or capture.operation != "stock_tfp_em"
        or capture.adapter_version != "karkinos.eastmoney.suspension.v1"
        or capture.payload_format != "http.response.body.v1"
        or capture.record_count is not None
        or json.loads(capture.request_json) != _request(day)
    ):
        raise ValueError("eastmoney_status_source_invalid")

    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("eastmoney_status_duplicate_key")
        return result

    try:
        body = json.loads(
            read_provider_raw_payload(store, capture), object_pairs_hook=unique
        )
        return _observations(body, day, symbols, capture.started_at)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("eastmoney_status_invalid") from exc


def compare_suspensions(store, *, day, symbols, exchange_status, clock):
    """Record agreement and explicit contradictions separately from missing evidence."""
    request = _request(day)
    started = clock()
    try:
        raw = provider_call("eastmoney.stock_tfp_em", _download, request)
    except (requests.RequestException, ProviderRequestDeferred):
        return {"status": "unavailable"}
    capture = capture_provider_payload(
        store,
        provider="eastmoney",
        operation="stock_tfp_em",
        request=request,
        raw_payload=raw,
        payload_format="http.response.body.v1",
        adapter_version="karkinos.eastmoney.suspension.v1",
        started_at=started,
        completed_at=clock(),
    )
    detail = {"capture_id": capture.capture_id}
    try:
        observations, _, _ = read_suspensions(store, capture, day, symbols)
    except ValueError:
        return {**detail, "status": "invalid"}
    shared = observations.keys() & exchange_status.keys()
    conflicts = conflicting_symbols(observations, exchange_status)
    return {
        **detail,
        "status": "conflict" if conflicts else "checked",
        "listed_count": len(observations),
        "overlap_count": len(shared),
        "confirmed_count": sum(
            observations[s] == "full" and exchange_status[s] == "0" for s in shared
        ),
        "conflicts": conflicts,
    }


def conflicting_symbols(observations, exchange_status):
    shared = observations.keys() & exchange_status.keys()
    return sorted(
        s
        for s in shared
        if (observations[s], exchange_status[s])
        in {("partial", "0"), ("full", "not_full_day")}
    )
