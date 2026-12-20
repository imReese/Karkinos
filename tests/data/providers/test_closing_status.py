"""Determine a single closed session from complete, mutually consistent records."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
import requests

from data.market.capture import read_provider_capture, read_provider_raw_payload
from data.providers import closing_status, eastmoney_suspension, szse_memo_suspension
from data.providers.eastmoney import read_official_stock_master_captures
from data.providers.exchange_status import capture_exchange_halts
from tests.data.providers import test_official_stock_master as master
from tests.data.providers import test_sse_structured_suspension as sse
from tests.data.providers import test_szse_memo_suspension as szse

DAY = master.DAYS[-1]
START = DAY - timedelta(days=3)
CODES = ("sh600000", "sz300001")


def _quote(code, provider, changes=None):
    if provider == "sina":
        row = ["0"] * 33
        row[0:4] = ["样例", "0", "10.000", "0"]
        row[30:33] = [DAY.isoformat(), "15:47:00", "03"]
        prefix, sep = "var hq_str_", ","
    else:
        row = ["0"] * 43
        row[:5] = [
            "1" if code.startswith("sh") else "51",
            "样例",
            code[2:],
            "10.00",
            "10.00",
        ]
        row[30] = DAY.strftime("%Y%m%d") + "161000"
        row[35] = "10.00/0/0"
        row[40] = "S"
        prefix, sep = "v_", "~"
    for i, value in (changes or {}).items():
        row[i] = value
    return f'{prefix}{code}="{sep.join(row)}";\n'.encode("gb18030")


def _notice(symbol):
    return {
        "SECURITY_CODE": symbol,
        "SECUCODE": symbol + (".SH" if symbol.startswith("6") else ".SZ"),
        "SUSPEND_START_TIME": f"{START} 09:30:00",
        "SUSPEND_START_DATE": f"{START} 00:00:00",
        "SUSPEND_EXPIRE": "连续停牌",
        "SUSPEND_END_TIME": None,
    }


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    params = szse_memo_suspension.session_request(DAY, "300001")["params"]

    def conditions(body):
        for field in body[0]["metadata"]["conditions"]:
            if field["name"] in params:
                field["defaultValue"] = params[field["name"]]

    objects, sz = szse.capture(
        tmp_path, [szse.row(f"{START} 开市", zqdm="300001")], body_change=conditions
    )
    _, sh = sse._capture(
        tmp_path,
        rows=[
            sse._row(
                startStopDate=START.strftime("%Y%m%d"), endStopDate="", endStopReason=""
            )
        ],
    )

    def get(**kw):
        page = sz if kw["params"] == params else sh
        return SimpleNamespace(
            content=read_provider_raw_payload(objects, page),
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr("requests.get", get)
    notices = [_notice(code[2:]) for code in CODES]
    monkeypatch.setattr(
        eastmoney_suspension,
        "_download",
        lambda req: json.dumps(
            {
                "success": True,
                "result": {"pages": 1, "count": len(notices), "data": notices},
            }
        ).encode(),
    )
    responses = {
        p: b"".join(_quote(code, p) for code in reversed(CODES))
        for p in ("sina", "tencent")
    }

    def download(request):
        provider = "sina" if "sinajs" in request["url"] else "tencent"
        assert request["url"].endswith("sz300001,sh600000")
        return responses[provider]

    monkeypatch.setattr(closing_status, "_download", download)

    def collect():
        return capture_exchange_halts(
            objects,
            trade_date=str(DAY),
            symbols={c[2:] for c in CODES},
            clock=lambda: master.NOW,
        )

    return objects, collect, responses, notices


def test_continuations_bind_both_exchange_pages_and_closing_observations(
    evidence, monkeypatch
):
    objects, collect, _, _ = evidence
    refs, failures, details = collect()
    assert not failures and len(refs) == 5
    assert details["closing_confirmed_count"] == 2 and details["confirmed_count"] == 0
    _, roster, _, _ = master._capture(objects, roster_only=True)
    roster = list(roster)

    def offline(*args, **kwargs):
        pytest.fail("cold replay requested data")

    monkeypatch.setattr("requests.get", offline)
    monkeypatch.setattr(closing_status, "_download", offline)
    rows, _, completed = read_official_stock_master_captures(
        objects, sorted(roster + refs), trade_date=DAY
    )
    assert completed == master.NOW
    assert {r["symbol"] for r in rows if r.get("trade_status") == "0"} == {
        "300001",
        "600000",
    }
    for missing in refs:
        with pytest.raises(ValueError):
            read_official_stock_master_captures(
                objects, roster + [r for r in refs if r != missing], trade_date=DAY
            )
    with pytest.raises(ValueError):
        read_official_stock_master_captures(
            objects, roster + refs, trade_date=DAY + timedelta(days=1)
        )
    for ref in refs:
        c = read_provider_capture(objects, objects.resolve_ref(ref))
        assert c.completed_at <= completed


@pytest.mark.parametrize(
    "provider,changes",
    [
        ("sina", {30: str(START)}),
        ("sina", {31: "15:29:59"}),
        ("sina", {32: "00"}),
        ("sina", {8: "1"}),
        ("sina", {4: "1"}),
        ("sina", {2: "11.00"}),
        ("tencent", {40: ""}),
        ("tencent", {30: "20260919161000"}),
        ("tencent", {2: "000001"}),
        ("tencent", {35: "10.00/1/10"}),
        ("tencent", {37: "1"}),
        ("tencent", {5: "10.00"}),
    ],
)
def test_stale_traded_or_conflicting_closes_cannot_confirm_an_open_notice(
    evidence, provider, changes
):
    _, collect, responses, _ = evidence
    responses[provider] = _quote(CODES[1], provider) + _quote(
        CODES[0], provider, changes
    )
    refs, _, details = collect()
    assert not refs and details["closing_confirmed_count"] == 0


@pytest.mark.parametrize(
    "problem",
    [
        "truncated",
        "duplicate",
        "wrong_venue",
        "offline",
        "wrong_start",
        "not_continuous",
    ],
)
def test_require_exact_batch_and_continuous_notice(evidence, monkeypatch, problem):
    _, collect, responses, notices = evidence
    if problem == "truncated":
        responses["sina"] = _quote(CODES[1], "sina")
    elif problem == "duplicate":
        responses["tencent"] += _quote(CODES[1], "tencent")
    elif problem == "wrong_venue":
        responses["sina"] = responses["sina"].replace(b"sh600000", b"sz600000")
    elif problem == "offline":

        def timeout(request):
            raise requests.Timeout()

        monkeypatch.setattr(closing_status, "_download", timeout)
    else:
        for notice in notices:
            if problem == "wrong_start":
                notice["SUSPEND_START_TIME"] = f"{START - timedelta(days=1)} 09:30:00"
                notice["SUSPEND_START_DATE"] = f"{START - timedelta(days=1)} 00:00:00"
            else:
                notice["SUSPEND_EXPIRE"] = "全天停牌"
        monkeypatch.setattr(
            closing_status, "_download", lambda req: pytest.fail("unqualified notice")
        )
    assert not collect()[0]
