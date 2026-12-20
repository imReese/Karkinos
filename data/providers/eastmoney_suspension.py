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
    for row in rows:
        symbol = row["SECURITY_CODE"]
        if symbol not in symbols:
            continue
        identity = a_share_identity(symbol)
        exchange = {"SSE": "SH", "SZSE": "SZ"}.get((identity or {}).get("exchange", ""))
        if not exchange or row["SECUCODE"] != f"{symbol}.{exchange}":
            raise ValueError("eastmoney_status_identity_invalid")
        start = _instant(row["SUSPEND_START_TIME"])
        end = _instant(row["SUSPEND_END_TIME"]) if row["SUSPEND_END_TIME"] else None
        if end is not None and end <= start:
            raise ValueError("eastmoney_status_interval_invalid")
        # The dated endpoint can also list next-session announcements.
        if start >= close or (end and end <= opening):
            continue
        if symbol in observations:
            raise ValueError("eastmoney_status_duplicate")
        if start > opening or (end and end < close):
            observations[symbol] = "partial"
        elif end is None or end > captured_at:
            observations[symbol] = "open"
        else:
            observations[symbol] = "full"
    return observations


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
        observations = _observations(
            json.loads(read_provider_raw_payload(store, capture)), day, symbols, started
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        return {**detail, "status": "invalid"}
    shared = observations.keys() & exchange_status.keys()
    conflicts = sorted(
        s
        for s in shared
        if (observations[s], exchange_status[s])
        in {("partial", "0"), ("full", "not_full_day")}
    )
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
