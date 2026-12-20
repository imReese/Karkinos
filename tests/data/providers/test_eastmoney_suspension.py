"""Comparison uses the target session, not a future announcement or expected resumption."""

import json
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pytest

from data.providers.eastmoney_suspension import compare_suspensions
from data.storage.objects import ContentAddressedObjectStore

DAY = date(2026, 9, 18)
NOW = datetime(2026, 9, 18, 18, tzinfo=ZoneInfo("Asia/Shanghai"))


def _notice(symbol, start, end):
    return {
        "SECURITY_CODE": symbol,
        "SECUCODE": symbol + (".SH" if symbol.startswith("6") else ".SZ"),
        "SUSPEND_START_TIME": start,
        "SUSPEND_END_TIME": end,
        "PREDICT_RESUME_DATE": "2026-09-21 00:00:00",
    }


def _compare(tmp_path, monkeypatch, records, **overrides):
    def download(request):
        assert (
            request["params"]["filter"] == """(MARKET="全部")(DATETIME='2026-09-18')"""
        )
        return json.dumps(
            {
                "success": True,
                "result": {
                    "pages": 1,
                    "count": len(records),
                    "data": records,
                    **overrides,
                },
            }
        ).encode()

    monkeypatch.setattr("data.providers.eastmoney_suspension._download", download)
    return compare_suspensions(
        ContentAddressedObjectStore(tmp_path),
        day=DAY,
        symbols={"600001", "000001", "600002", "300001"},
        exchange_status={
            "600001": "0",
            "000001": "unknown",
            "600002": "0",
            "300001": "0",
        },
        clock=lambda: NOW,
    )


def test_future_rows_open_intervals_and_expected_end_are_not_confirmed(
    tmp_path, monkeypatch
):
    at = "2026-09-18 09:30:00"
    result = _compare(
        tmp_path,
        monkeypatch,
        [
            _notice("600001", at, "2026-09-18 15:00:00"),
            _notice("000001", at, None),
            _notice("600002", at, "2026-09-21 15:00:00"),
            _notice("300001", "2026-09-21 09:30:00", None),
        ],
    )
    assert result["status"] == "checked"
    assert result["listed_count"] == result["overlap_count"] == 3
    assert result["confirmed_count"] == 1
    assert result["conflicts"] == []


@pytest.mark.parametrize(
    "case", ["duplicate", "wrong_exchange", "truncated", "reversed"]
)
def test_ambiguous_response_never_confirms_a_halt(tmp_path, monkeypatch, case):
    row = _notice("600001", "2026-09-18 09:30:00", "2026-09-18 15:00:00")
    if case == "wrong_exchange":
        row["SECUCODE"] = "600001.SZ"
    if case == "reversed":
        row["SUSPEND_END_TIME"] = "2026-09-18 08:00:00"
    result = _compare(
        tmp_path,
        monkeypatch,
        [row, row] if case == "duplicate" else [row],
        pages=2 if case == "truncated" else 1,
    )
    assert result["status"] == "invalid"
    assert "confirmed_count" not in result
