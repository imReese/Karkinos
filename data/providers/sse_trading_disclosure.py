"""Parse the SSE main-board daily gain-deviation disclosure for offline research.

The exchange lists trading units on each side separately. These are amounts
on the published lists, not the market's total institutional purchases/sales.
A report date is not a publication or capture timestamp.

Source: https://www.sse.com.cn/disclosure/diclosure/public/dailydata/
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, localcontext
from zoneinfo import ZoneInfo

from data.market.capture import read_provider_capture, read_provider_raw_payload
from data.storage.objects import ContentAddressedObjectStore, ObjectRef
from domain.instrument import a_share_identity

SSE_DISCLOSURE_URL = (
    "https://query.sse.com.cn/marketdata/tradedata/queryAllTradeOpenDate.do"
)
_SHANGHAI = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True, slots=True)
class SSEGainDisclosure:
    trade_date: date
    symbol: str
    deviation_pct: Decimal
    turnover_cny: Decimal
    listed_institution_buy_cny: Decimal
    listed_institution_sell_cny: Decimal


def _unique_fields(items: list[tuple[str, object]]) -> dict[str, object]:
    fields = dict(items)
    if len(fields) != len(items):
        raise ValueError("sse_disclosure_duplicate_field")
    return fields


def _positive(value: object) -> Decimal:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{1,16}(?:\.[0-9]{1,2})?", value
    ):
        raise ValueError("sse_disclosure_invalid_number")
    amount = Decimal(value)
    if amount <= 0:
        raise ValueError("sse_disclosure_invalid_number")
    return amount


def _listed_amount(row: dict[str, object], side: str, turnover: Decimal) -> Decimal:
    names = row.get("branchName" + side)
    values = row.get("branchTxAmt" + side)
    if not isinstance(names, str) or not isinstance(values, str):
        raise ValueError("sse_disclosure_missing_side")
    units = [name.strip() for name in names.split(",")]
    amounts = [_positive(text.strip()) for text in values.split(",")]
    if not 1 <= len(units) <= 5 or not all(units) or len(units) != len(amounts):
        raise ValueError("sse_disclosure_unpaired_rows")
    # The SSE reports total turnover rounded to yuan, but seats to fen.
    # A shorter list is usable only when it accounts for the entire side.
    if amounts != sorted(amounts, reverse=True):
        raise ValueError("sse_disclosure_unordered_side")
    with localcontext(prec=20):
        gap = turnover - sum(amounts)
        if gap < Decimal("-0.50") or (len(units) < 5 and gap > Decimal("0.50")):
            raise ValueError("sse_disclosure_inconsistent_turnover")
        # The same anonymous label can occur multiple times. Do not deduplicate.
        return sum(
            (v for name, v in zip(units, amounts, strict=True) if name == "机构专用"),
            Decimal(0),
        )


def parse_sse_gain_disclosures(
    payload: bytes, *, trade_date: date, expected_rows: int | None = None
) -> tuple[SSEGainDisclosure, ...]:
    """Read one unpaginated queryAllTradeOpenDate response, without provider I/O.

    A valid day may contain only other disclosure categories. An empty response
    or an inconsistent gain list is a data gap, never evidence of no buying.
    """
    if type(trade_date) is not date:
        raise ValueError("sse_disclosure_invalid_trade_date")
    stamp = trade_date.strftime("%Y%m%d")
    body = json.loads(payload, object_pairs_hook=_unique_fields)
    if (
        not isinstance(body, dict)
        or body.get("tradeDate") != stamp
        or body.get("flag") != "1"
        or body.get("isPagination") != "false"
        or body.get("actionErrors") != []
        or body.get("fieldErrors") != {}
        or any(
            body.get(k) not in (None, "")
            for k in ("secCode", "securityCode", "refType")
        )
    ):
        raise ValueError("sse_disclosure_invalid_response")
    page = body.get("pageHelp")
    rows = page.get("data") if isinstance(page, dict) else None
    if not isinstance(rows, list) or not rows:
        raise ValueError("sse_disclosure_missing_rows")
    if expected_rows is not None and (
        type(expected_rows) is not int or expected_rows != len(rows)
    ):
        raise ValueError("sse_disclosure_incomplete_day")

    result = []
    seen = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or row.get("tradeDate") != stamp
            or not isinstance(row.get("refType"), str)
            or not row["refType"]
        ):
            raise ValueError("sse_disclosure_invalid_row")
        if row["refType"] != "11":
            continue
        symbol = row.get("secCode")
        if not isinstance(symbol, str) or not re.fullmatch(r"[0-9]{6}", symbol):
            raise ValueError("sse_disclosure_invalid_symbol")
        if (row.get("secType") == "B" and symbol.startswith("900")) or (
            row.get("secType") == "F" and symbol.startswith("5")
        ):
            continue
        identity = a_share_identity(symbol)
        if not identity or identity["board"] != "sse_main" or row.get("secType") != "A":
            raise ValueError("sse_disclosure_unexpected_security")
        if row.get("abnormalStart") != stamp or row.get("abnormalEnd") != stamp:
            raise ValueError("sse_disclosure_not_single_session")
        if symbol in seen:
            raise ValueError("sse_disclosure_duplicate_symbol")
        seen.add(symbol)
        turnover = _positive(row.get("secTxAmount"))
        deviation = _positive(row.get("secValue"))
        if deviation < 7:
            raise ValueError("sse_disclosure_inconsistent_deviation")
        result.append(
            SSEGainDisclosure(
                trade_date=trade_date,
                symbol=symbol,
                deviation_pct=deviation,
                turnover_cny=turnover,
                listed_institution_buy_cny=_listed_amount(row, "B", turnover),
                listed_institution_sell_cny=_listed_amount(row, "S", turnover),
            )
        )
    # In the exchange's daily report the main board changed from three to
    # five stocks on 2021-10-08. Never truncate a mismatched list.
    if len(result) > (3 if trade_date < date(2021, 10, 8) else 5):
        raise ValueError("sse_disclosure_excess_symbols")
    return tuple(result)


def read_sse_gain_disclosures(
    store: ContentAddressedObjectStore,
    capture_ref: ObjectRef,
    *,
    trade_date: date,
    as_of: datetime,
) -> tuple[SSEGainDisclosure, ...]:
    """Replay a whole-market daily report visible by the supplied cutoff.

    Historical backfills can only be read at or after capture completion.
    Passing a later cutoff does not establish the original publication time.
    """
    if (
        type(trade_date) is not date
        or not isinstance(as_of, datetime)
        or as_of.utcoffset() is None
    ):
        raise ValueError("sse_disclosure_invalid_clock")
    capture = read_provider_capture(store, capture_ref)
    request = {
        "url": SSE_DISCLOSURE_URL,
        "params": {"tradeDate": trade_date.strftime("%Y%m%d"), "flag": "1"},
    }
    if (
        capture.provider != "sse"
        or capture.operation != "queryAllTradeOpenDate"
        or capture.payload_format != "json"
        or capture.adapter_version != "sse.daily_disclosure"
        or json.loads(capture.request_json) != request
    ):
        raise ValueError("sse_disclosure_source_mismatch")
    close = datetime.combine(trade_date, time(15), _SHANGHAI)
    if capture.started_at < close or capture.completed_at > as_of:
        raise ValueError("sse_disclosure_unavailable_at_cutoff")
    return parse_sse_gain_disclosures(
        read_provider_raw_payload(store, capture),
        trade_date=trade_date,
        expected_rows=capture.record_count,
    )
