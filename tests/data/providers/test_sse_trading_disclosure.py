import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext

import pytest

from data.market.capture import capture_provider_payload
from data.providers.sse_trading_disclosure import (
    SSE_DISCLOSURE_URL,
    parse_sse_gain_disclosures,
    read_sse_gain_disclosures,
)
from data.storage.objects import ContentAddressedObjectStore

DAY = date(2022, 3, 10)


def row(**changes):
    return {
        "secCode": "600001",
        "secType": "A",
        "refType": "11",
        "tradeDate": "20220310",
        "abnormalStart": "20220310",
        "abnormalEnd": "20220310",
        "secValue": "8.20",
        "secTxAmount": "500.00",
        "branchNameB": "机构专用,机构专用,某机构客户总部,示例营业部甲,示例营业部乙",
        "branchTxAmtB": "120.20,110.01,101.00,60,50",
        "branchNameS": "沪股通专用,机构专用,示例营业部甲,示例营业部乙,示例营业部丙",
        "branchTxAmtS": "130,99.39,92.11,35,24",
        **changes,
    }


def raw(*rows, **changes):
    return json.dumps(
        {
            "flag": "1",
            "isPagination": "false",
            "tradeDate": "20220310",
            "fieldErrors": {},
            "actionErrors": [],
            "pageHelp": {"data": list(rows)},
            **changes,
        }
    ).encode()


def test_repeated_institution_names_count_separately_on_each_published_side():
    (result,) = parse_sse_gain_disclosures(
        raw(
            row(),
            row(refType="1"),
            row(secCode="900901", secType="B"),
            row(secCode="508001", secType="F"),
        ),
        trade_date=DAY,
    )
    assert result.symbol == "600001" and result.trade_date == DAY
    assert result.deviation_pct == Decimal("8.20")
    assert result.turnover_cny == 500
    assert result.listed_institution_buy_cny == Decimal("230.21")
    assert result.listed_institution_sell_cny == Decimal("99.39")


def test_fewer_than_five_buyers_can_account_for_full_rounded_turnover():
    (item,) = parse_sse_gain_disclosures(
        raw(row(branchNameB="示例席位", branchTxAmtB="500.49")), trade_date=DAY
    )
    assert item.listed_institution_buy_cny == 0
    assert item.listed_institution_sell_cny == Decimal("99.39")


def test_seat_totals_retain_fen_under_low_ambient_decimal_precision():
    with localcontext(prec=3):
        (item,) = parse_sse_gain_disclosures(raw(row()), trade_date=DAY)
    assert item.listed_institution_buy_cny == Decimal("230.21")


def test_only_other_categories_is_not_a_failed_or_empty_response():
    assert parse_sse_gain_disclosures(raw(row(refType="12")), trade_date=DAY) == ()
    with pytest.raises(ValueError, match="missing_rows"):
        parse_sse_gain_disclosures(raw(), trade_date=DAY)


@pytest.mark.parametrize(
    "changes",
    [
        {"actionErrors": ["unavailable"]},
        {"fieldErrors": {"tradeDate": "invalid"}},
        {"tradeDate": "20220309"},
        {"flag": "2"},
        {"refType": "12"},
        {"securityCode": "600001"},
        {"secCode": "600001"},
        {"isPagination": "true"},
        {"pageHelp": None},
        {"pageHelp": {"data": "invalid"}},
    ],
)
def test_other_dates_partial_pages_and_source_errors_cannot_supply_a_pool(changes):
    with pytest.raises(ValueError):
        parse_sse_gain_disclosures(raw(row(), **changes), trade_date=DAY)


@pytest.mark.parametrize(
    "changes",
    [
        {"secType": "B"},
        {"secCode": "688001"},
        {"secCode": None},
        {"refType": 11},
        {"abnormalStart": "20220309"},
        {"abnormalEnd": "20220311"},
        {"tradeDate": "20220309", "refType": "1"},
        {"branchNameB": None},
        {"branchNameS": "甲,乙,丙,,丁"},
        {"branchTxAmtS": "1,2,3,4,5"},
        {"branchNameB": "甲,乙,丙,丁"},
        {"branchNameB": "机构专用", "branchTxAmtB": "499.49"},
        {"branchNameS": "机构专用", "branchTxAmtS": "500.51"},
        {"secTxAmount": "NaN"},
        {"secValue": "0.0"},
        {"secValue": "6.99"},
        {"branchTxAmtB": "120,110,100,-5,0"},
        {"branchTxAmtS": "130,100,99,33,NaN"},
    ],
)
def test_bad_row_invalidates_whole_day_instead_of_rematching(changes):
    with pytest.raises(ValueError):
        parse_sse_gain_disclosures(
            raw(row(secCode="600002"), row(**changes)), trade_date=DAY
        )


def test_reject_duplicate_stock_or_json_key():
    with pytest.raises(ValueError, match="duplicate_symbol"):
        parse_sse_gain_disclosures(raw(row(), row()), trade_date=DAY)
    payload = raw(row()).replace(b'"refType":', b'"refType":"12", "refType":')
    with pytest.raises(ValueError, match="duplicate_field"):
        parse_sse_gain_disclosures(payload, trade_date=DAY)


@pytest.mark.parametrize(("stamp", "limit"), [("20211007", 3), ("20211008", 5)])
def test_disclosure_limit_is_bound_to_session(stamp, limit):
    items = [row(secCode=f"600{i:03d}") for i in range(limit + 1)]
    day = date.fromisoformat(stamp)

    def parse(series):
        return parse_sse_gain_disclosures(
            raw(*series).replace(b"20220310", stamp.encode()), trade_date=day
        )

    assert len(parse(items[:-1])) == limit
    with pytest.raises(ValueError, match="excess_symbols"):
        parse(items)


CAPTURED = datetime(2026, 1, 6, 2, tzinfo=UTC)


def stored_report(tmp_path, **overrides):
    store = ContentAddressedObjectStore(tmp_path / "objects")
    params = dict(
        provider="sse",
        operation="queryAllTradeOpenDate",
        request={
            "url": SSE_DISCLOSURE_URL,
            "params": {"tradeDate": "20220310", "flag": "1"},
        },
        raw_payload=raw(row(), row(refType="12")),
        payload_format="json",
        adapter_version="sse.daily_disclosure",
        started_at=CAPTURED - timedelta(seconds=1),
        completed_at=CAPTURED,
        record_count=2,
    )
    return store, capture_provider_payload(store, **(params | overrides)).capture_ref


def test_backfill_is_available_at_capture_completion_not_session_close(tmp_path):
    store, ref = stored_report(tmp_path)
    for cutoff in (
        datetime(2022, 3, 10, 7, tzinfo=UTC),
        CAPTURED - timedelta(microseconds=1),
    ):
        with pytest.raises(ValueError, match="unavailable_at_cutoff"):
            read_sse_gain_disclosures(store, ref, trade_date=DAY, as_of=cutoff)
    (result,) = read_sse_gain_disclosures(store, ref, trade_date=DAY, as_of=CAPTURED)
    assert result.symbol == "600001"
    with pytest.raises(ValueError, match="invalid_clock"):
        read_sse_gain_disclosures(
            store, ref, trade_date=DAY, as_of=CAPTURED.replace(tzinfo=None)
        )


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        (
            {
                "request": {
                    "url": SSE_DISCLOSURE_URL,
                    "params": {"flag": "1", "tradeDate": "20220311"},
                }
            },
            "source_mismatch",
        ),
        (
            {
                "request": {
                    "url": SSE_DISCLOSURE_URL,
                    "params": {
                        "flag": "1",
                        "tradeDate": "20220310",
                        "secCode": "600001",
                    },
                }
            },
            "source_mismatch",
        ),
        ({"record_count": 1}, "incomplete_day"),
        ({"provider": "other"}, "source_mismatch"),
        (
            {"started_at": datetime(2022, 3, 10, 6, 59, tzinfo=UTC)},
            "unavailable_at_cutoff",
        ),
    ],
)
def test_replay_rejects_wrong_scope_or_early_capture(tmp_path, overrides, message):
    store, ref = stored_report(tmp_path, **overrides)
    with pytest.raises(ValueError, match=message):
        read_sse_gain_disclosures(store, ref, trade_date=DAY, as_of=CAPTURED)
