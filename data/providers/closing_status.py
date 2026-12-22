"""Dated closing observations for continuous suspensions effective by the open.

Neither a missing bar nor a zero-volume quote proves a halt. Both closing
feeds must explicitly flag suspension for the same instrument and session.
Only the stock master can combine this with verified exchange notices.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, time
from decimal import Decimal
from zoneinfo import ZoneInfo

import requests

from data.market.capture import capture_provider_payload, read_provider_raw_payload
from data.market.provider_requests import ProviderRequestDeferred, provider_call
from data.providers.akshare_sdk import provider_network_env

_ZONE = ZoneInfo("Asia/Shanghai")
_URLS = {"sina": "https://hq.sinajs.cn/list=", "tencent": "https://qt.gtimg.cn/q="}
_FORMAT = "http.response.body.v1"
_ADAPTER = "karkinos.stock.close_status.v1"
MAX_CLOSING_SYMBOLS = 8


def _request(provider, symbols):
    codes = [("sh" if s.startswith("6") else "sz") + s for s in sorted(symbols)]
    return {"url": _URLS[provider] + ",".join(codes)}


def _download(request):
    headers = (
        {"Referer": "https://finance.sina.com.cn/"}
        if request["url"].startswith(_URLS["sina"])
        else {}
    )
    with provider_network_env():
        response = requests.get(
            **request, headers=headers, timeout=6, allow_redirects=False
        )
        response.raise_for_status()
        return response.content


def _suspended(provider: str, fields: list[str], day: date, captured: datetime) -> bool:
    # Require the explicit status, no opening/high/low, no volume or turnover,
    # and a valid previous close. Reject absent values rather than filling zeros.
    zeros: tuple[int, ...]
    if provider == "sina":
        if len(fields) < 33 or fields[32] != "03" or not fields[0].strip():
            return False
        stamp = datetime.strptime(fields[30] + " " + fields[31], "%Y-%m-%d %H:%M:%S")
        if stamp.strftime("%Y-%m-%d %H:%M:%S") != fields[30] + " " + fields[31]:
            return False
        zeros = (1, 4, 5, 8, 9)
        previous, current = fields[2:4]
    else:
        if (
            len(fields) < 43
            or fields[40] != "S"
            or not fields[1].strip()
            or fields[35] != fields[3] + "/0/0"
        ):
            return False
        stamp = datetime.strptime(fields[30], "%Y%m%d%H%M%S")
        if stamp.strftime("%Y%m%d%H%M%S") != fields[30]:
            return False
        zeros = (5, 6, 7, 8, 33, 34, 36, 37, 41, 42)
        current, previous = fields[3:5]
    return (
        datetime.combine(day, time(15, 30), _ZONE)
        <= stamp.replace(tzinfo=_ZONE)
        <= captured
        and stamp.date() == day
        and all(re.fullmatch(r"0(?:\.0+)?", fields[i]) for i in zeros)
        and bool(re.fullmatch(r"\d{1,6}(?:\.\d{1,6})?", previous))
        and Decimal(previous) > 0
        and (current == previous or bool(re.fullmatch(r"0(?:\.0+)?", current)))
    )


def _read(store, capture, day, eligible):
    provider = capture.provider
    if (
        provider not in _URLS
        or capture.operation != "closing_status"
        or capture.payload_format != _FORMAT
        or capture.adapter_version != _ADAPTER
        or capture.record_count is not None
        or capture.started_at < datetime.combine(day, time(15, 30), _ZONE)
    ):
        raise ValueError("stock_master_closing_source_invalid")
    raw = read_provider_raw_payload(store, capture)
    if not 0 < len(raw) <= 65536:
        raise ValueError("stock_master_closing_payload_invalid")
    prefix, sep = ("var hq_str_", ",") if provider == "sina" else ("v_", "~")
    found: dict[str, Decimal] = {}
    for line in raw.decode("gb18030").splitlines():
        match = re.fullmatch(prefix + r'((?:sh6|sz[03])[0-9]{5})="([^"]+)";', line)
        if not match:
            raise ValueError("stock_master_closing_row_invalid")
        code, body = match.groups()
        symbol = code[2:]
        fields = body.split(sep)
        if (
            symbol in found
            or symbol not in eligible
            or (
                provider == "tencent"
                and (
                    fields[2:3] != [symbol]
                    or fields[0] != ("1" if code.startswith("sh") else "51")
                )
            )
            or not _suspended(provider, fields, day, capture.completed_at)
        ):
            raise ValueError("stock_master_closing_status_unverified")
        found[symbol] = Decimal(fields[2 if provider == "sina" else 4])
    request = json.loads(capture.request_json)
    if not isinstance(request, dict):
        raise ValueError("stock_master_closing_scope_invalid")
    # The stock master verifies the linked evidence group separately.
    request.pop("notice_ids", None)
    if not 0 < len(found) <= MAX_CLOSING_SYMBOLS or request != _request(
        provider, found
    ):
        raise ValueError("stock_master_closing_scope_invalid")
    return found


def read_closing_status(store, captures, day, eligible):
    if len(captures) != 2 or {c.provider for c in captures} != set(_URLS):
        raise ValueError("stock_master_closing_pair_required")
    left, right = (_read(store, c, day, eligible) for c in captures)
    if left != right:
        raise ValueError("stock_master_closing_scope_mismatch")
    return set(left)


def capture_closing_status(store, day: date, symbols, clock, *, notice_ids):
    """One bounded batch per source, only after the closing session."""
    if not 0 < len(symbols) <= MAX_CLOSING_SYMBOLS or clock() < datetime.combine(
        day, time(15, 30), _ZONE
    ):
        return []
    captures = []
    for provider in _URLS:
        request = _request(provider, symbols)
        started = clock()
        try:
            raw = provider_call(f"{provider}.closing_status", _download, request)
        except (requests.RequestException, ProviderRequestDeferred):
            return []
        capture = capture_provider_payload(
            store,
            provider=provider,
            operation="closing_status",
            request={**request, "notice_ids": sorted(notice_ids)},
            raw_payload=raw,
            payload_format=_FORMAT,
            adapter_version=_ADAPTER,
            started_at=started,
            completed_at=clock(),
        )
        captures.append(capture)
    try:
        read_closing_status(store, captures, day, symbols)
    except ValueError:
        return []
    return [c.capture_id for c in captures]
