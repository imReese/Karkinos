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


def _notice(symbol, *, start=START):
    return {
        "SECURITY_CODE": symbol,
        "SECUCODE": symbol + (".SH" if symbol.startswith("6") else ".SZ"),
        "SUSPEND_START_TIME": f"{start} 09:30:00",
        "SUSPEND_START_DATE": f"{start} 00:00:00",
        "SUSPEND_EXPIRE": "连续停牌",
        "SUSPEND_END_TIME": None,
    }


@pytest.fixture
def evidence(tmp_path, monkeypatch, request):
    return _market_evidence(tmp_path, monkeypatch, getattr(request, "param", START))


def _market_evidence(
    tmp_path, monkeypatch, start, *, scheduled=False, captured=master.NOW
):
    resume = f"{DAY + timedelta(days=1)} 开市" if scheduled else ""
    notice = szse.row(
        f"{start} 开市", resume, "1天" if scheduled else "停牌", zqdm="300001"
    )
    params = szse_memo_suspension.session_request(DAY, "300001")["params"]

    def conditions(body):
        for field in body[0]["metadata"]["conditions"]:
            if field["name"] in params:
                field["defaultValue"] = params[field["name"]]

    objects, sz = szse.capture(tmp_path, [notice], body_change=conditions)
    _, sh = sse._capture(
        tmp_path,
        rows=[
            sse._row(
                startStopDate=start.strftime("%Y%m%d"), endStopDate="", endStopReason=""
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
    notices = [_notice(code[2:], start=start) for code in CODES]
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
            clock=lambda: captured,
        )

    return objects, collect, responses, notices


@pytest.mark.parametrize("evidence", [START, DAY], indirect=True)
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
@pytest.mark.parametrize("evidence", [START, DAY], indirect=True)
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


def _shanghai_page(tmp_path, monkeypatch, rows, notices):
    objects, page = sse._capture(tmp_path, rows=rows)
    response = SimpleNamespace(
        content=read_provider_raw_payload(objects, page), raise_for_status=lambda: None
    )
    monkeypatch.setattr("requests.get", lambda **kw: response)
    monkeypatch.setattr(
        eastmoney_suspension,
        "_download",
        lambda req: json.dumps(
            {
                "success": True,
                "result": {"count": len(notices), "pages": 1, "data": notices},
            }
        ).encode(),
    )
    return objects


def _closed(symbol, **fields):
    stamp = DAY.strftime("%Y%m%d")
    return sse._row(
        productCode=symbol, startStopDate=stamp, endStopDate=stamp, **fields
    )


def _full_day(symbol):
    return dict(
        _notice(symbol),
        SUSPEND_START_TIME=f"{DAY} 09:30:00",
        SUSPEND_END_TIME=f"{DAY} 15:00:00",
        SUSPEND_START_DATE=f"{DAY} 00:00:00",
    )


def test_shanghai_replay_never_expands_the_checked_stock_scope(tmp_path, monkeypatch):
    objects = _shanghai_page(
        tmp_path,
        monkeypatch,
        [_closed("600000"), _closed("600001")],
        [_full_day("600000")],
    )
    refs, errors, _ = capture_exchange_halts(
        objects, trade_date=str(DAY), symbols={"600000"}, clock=lambda: master.NOW
    )
    assert not errors and len(refs) == 1
    _, roster, _, _ = master._capture(objects, roster_only=True)
    rows, _, _ = read_official_stock_master_captures(
        objects, [*roster, *refs], trade_date=DAY
    )
    assert [r["symbol"] for r in rows if r.get("trade_status") == "0"] == ["600000"]


@pytest.mark.parametrize("other_scope", [True, False])
def test_conflict_with_partial_notice_rejects_entire_exchange_page(
    tmp_path, monkeypatch, other_scope
):
    objects = _shanghai_page(
        tmp_path,
        monkeypatch,
        [_closed("600000"), _closed("600001", type="LSTP", stopTime="AM")],
        [_full_day("600000"), _full_day("600001")],
    )
    refs, _, detail = capture_exchange_halts(
        objects,
        trade_date=str(DAY),
        symbols={"600000"} if other_scope else {"600000", "600001"},
        clock=lambda: master.NOW,
    )
    assert not refs and detail["conflicts"] == ["600001"]


def test_later_closing_batch_binds_its_own_notices_without_replacing_prior_evidence(
    tmp_path, monkeypatch
):
    # A later poll supplies new evidence for another name on the same native page.
    rows = [
        sse._row(
            productCode=s,
            startStopDate=START.strftime("%Y%m%d"),
            endStopDate="",
            endStopReason="",
        )
        for s in ("600000", "600001")
    ]
    objects = _shanghai_page(
        tmp_path, monkeypatch, rows, [_notice("600000"), _notice("600001")]
    )
    _, roster, _, _ = master._capture(objects, roster_only=True)
    refs = []
    for i, symbol in enumerate(("600000", "600001")):

        def download(request):
            assert request["url"].endswith("=sh" + symbol)
            return _quote(
                "sh" + symbol, "sina" if "sinajs" in request["url"] else "tencent"
            )

        monkeypatch.setattr(closing_status, "_download", download)
        batch, failures, detail = capture_exchange_halts(
            objects,
            trade_date=str(DAY),
            symbols={symbol},
            clock=lambda: master.NOW + timedelta(minutes=i),
        )
        assert not failures and detail["closing_confirmed_count"] == 1
        refs.extend(batch)
        replay, _, _ = read_official_stock_master_captures(
            objects, sorted([*roster, *refs]), trade_date=DAY
        )
        assert [r["symbol"] for r in replay if r.get("trade_status") == "0"] == [
            "600000",
            "600001",
        ][: i + 1]
    for missing in refs:
        with pytest.raises(ValueError):
            read_official_stock_master_captures(
                objects, [*roster, *(r for r in refs if r != missing)], trade_date=DAY
            )


def _unbound(objects, refs):
    from data.market.capture import capture_provider_payload

    legacy = []
    for ref in refs:
        c = read_provider_capture(objects, objects.resolve_ref(ref))
        request = json.loads(c.request_json)
        request.pop("stock_master_symbols", None)
        request.pop("notice_ids", None)
        native = capture_provider_payload(
            objects,
            request=request,
            provider=c.provider,
            operation=c.operation,
            raw_payload=read_provider_raw_payload(objects, c),
            payload_format=c.payload_format,
            adapter_version=c.adapter_version,
            started_at=c.started_at,
            completed_at=c.completed_at,
        )
        legacy.append(native.capture_id)
    return legacy


def test_legacy_unscoped_session_replays_without_modifying_the_capture(evidence):
    objects, collect, _, _ = evidence
    refs, _, _ = collect()
    _, roster, _, _ = master._capture(objects, roster_only=True)
    legacy = _unbound(objects, refs)
    rows, _, _ = read_official_stock_master_captures(
        objects, [*roster, *legacy], trade_date=DAY
    )
    assert {r["symbol"] for r in rows if r.get("trade_status") == "0"} == {
        "300001",
        "600000",
    }


@pytest.mark.parametrize("issue", [None, "break", "reason", "intraday", "no_close"])
@pytest.mark.parametrize("elapsed", [0, 3])
def test_adjacent_notices_need_exact_join_on_each_session(
    tmp_path, monkeypatch, issue, elapsed
):
    first_day = DAY - timedelta(days=elapsed)
    prior = first_day - timedelta(days=1)
    stamp = prior.strftime("%Y%m%d")
    previous = sse._row(
        type="LSTP", stopTime="WH", startStopDate=stamp, endStopDate=stamp
    )
    current = sse._row(
        startStopDate=first_day.strftime("%Y%m%d"), endStopDate="", endStopReason=""
    )
    if issue == "break":
        previous["startStopDate"] = previous["endStopDate"] = (
            prior - timedelta(days=1)
        ).strftime("%Y%m%d")
    if issue == "reason":
        previous["stopReason"] = "其他事项"
    if issue == "intraday":
        previous["stopTime"] = "AM"
    notice = _notice("600000", start=prior)
    objects = _shanghai_page(tmp_path, monkeypatch, [current], [notice])
    _, first = sse._capture(tmp_path, rows=[current])
    _, joined = sse._capture(tmp_path, rows=[current, previous])

    def fetch(**kwargs):
        cap = joined if kwargs["params"]["startStopDate"] == stamp else first
        return SimpleNamespace(
            content=read_provider_raw_payload(objects, cap),
            raise_for_status=lambda: None,
        )

    monkeypatch.setattr("requests.get", fetch)

    def closes(request):
        provider = "sina" if "sinajs" in request["url"] else "tencent"
        return _quote("sh600000", provider, {8: "10"} if issue == "no_close" else None)

    monkeypatch.setattr(closing_status, "_download", closes)
    refs, _, _ = capture_exchange_halts(
        objects, trade_date=str(DAY), symbols={"600000"}, clock=lambda: master.NOW
    )
    if issue:
        assert not refs
        return
    assert len(refs) == 4
    _, roster, _, _ = master._capture(objects, roster_only=True)
    starts = {}
    rows, _, _ = read_official_stock_master_captures(
        objects, [*roster, *refs], trade_date=DAY, continuous_since=starts
    )
    assert starts == {"600000": prior}
    assert [r["symbol"] for r in rows if r.get("trade_status") == "0"] == ["600000"]


@pytest.mark.parametrize("end", ["15:00:00", "14:59:59"])
def test_continuous_notice_must_cover_the_entire_final_session(evidence, end):
    objects, collect, _, notices = evidence
    for notice in notices:
        notice["SUSPEND_END_TIME"] = f"{DAY} {end}"
    refs, failures, detail = collect()
    assert not failures
    if end == "14:59:59":
        assert not refs
        return
    assert detail["closing_confirmed_count"] == 2
    _, roster, _, _ = master._capture(objects, roster_only=True)
    starts = {}
    rows, _, _ = read_official_stock_master_captures(
        objects, [*roster, *refs], trade_date=DAY, continuous_since=starts
    )
    assert starts == {"300001": START, "600000": START}
    assert {r["symbol"] for r in rows if r.get("trade_status") == "0"} == set(starts)
    for ref in refs:
        with pytest.raises(ValueError):
            read_official_stock_master_captures(
                objects, [*roster, *(r for r in refs if r != ref)], trade_date=DAY
            )


@pytest.mark.parametrize("scheduled", [False, True])
def test_shenzhen_one_day_halt_needs_both_closes_and_has_no_history_anchor(
    tmp_path, monkeypatch, scheduled
):
    objects, collect, responses, notices = _market_evidence(
        tmp_path,
        monkeypatch,
        DAY,
        scheduled=scheduled,
        captured=master.NOW.replace(day=DAY.day, hour=10),
    )
    notices[1].update(SUSPEND_EXPIRE="停牌一天", SUSPEND_END_TIME=f"{DAY} 15:00:00")
    refs, failures, details = collect()
    assert not failures and details["closing_confirmed_count"] == 2
    _, roster, _, _ = master._capture(objects, roster_only=True)
    starts = {}
    rows, _, _ = read_official_stock_master_captures(
        objects, [*roster, *refs], trade_date=DAY, continuous_since=starts
    )
    assert {r["symbol"] for r in rows if r.get("trade_status") == "0"} == {
        "300001",
        "600000",
    }
    assert starts == {"600000": DAY}
    for missing in refs:
        with pytest.raises(ValueError):
            read_official_stock_master_captures(
                objects, [*roster, *(r for r in refs if r != missing)], trade_date=DAY
            )
    with pytest.raises(ValueError, match="closing_binding_invalid"):
        read_official_stock_master_captures(
            objects, [*roster, *_unbound(objects, refs)], trade_date=DAY
        )
    responses["sina"] = _quote("sh600000", "sina") + _quote(
        "sz300001", "sina", {8: "1"}
    )
    assert not collect()[0]


@pytest.mark.parametrize(
    "changes",
    [
        {"SUSPEND_EXPIRE": "连续停牌"},
        {"SUSPEND_END_TIME": None},
        {"SUSPEND_END_TIME": f"{DAY} 14:59:59"},
        {"SUSPEND_START_DATE": f"{START} 00:00:00"},
        {"SUSPEND_START_TIME": f"{DAY} 09:29:59"},
        {"SUSPEND_START_TIME": f"{DAY} 09:30:01"},
    ],
)
def test_scheduled_reopening_requires_an_exact_one_day_comparison(
    tmp_path, monkeypatch, changes
):
    _, collect, _, notices = _market_evidence(
        tmp_path,
        monkeypatch,
        DAY,
        scheduled=True,
        captured=master.NOW.replace(day=DAY.day, hour=10),
    )
    notices[1].update(SUSPEND_EXPIRE="停牌一天", SUSPEND_END_TIME=f"{DAY} 15:00:00")
    notices[1].update(changes)
    notices[0].update(SUSPEND_EXPIRE="停牌一天", SUSPEND_END_TIME=f"{DAY} 15:00:00")
    monkeypatch.setattr(
        closing_status, "_download", lambda req: pytest.fail("unverified notice")
    )
    assert not collect()[0]


@pytest.mark.parametrize("invalid_quote", [False, True])
def test_delisting_end_needs_the_same_notice_window_and_both_closes(
    tmp_path, monkeypatch, invalid_quote
):
    last = DAY + timedelta(days=4)
    row = sse._row(
        startStopDate=START.strftime("%Y%m%d"),
        endStopDate=last.strftime("%Y%m%d"),
        endStopReason="终止上市",
    )
    notice = dict(_notice("600000"), SUSPEND_END_TIME=f"{last} 15:00:00")
    objects = _shanghai_page(tmp_path, monkeypatch, [row], [notice])

    def closes(request):
        provider = "sina" if "sinajs" in request["url"] else "tencent"
        changes = {6: "100"} if invalid_quote and provider == "tencent" else None
        return _quote("sh600000", provider, changes)

    monkeypatch.setattr(closing_status, "_download", closes)
    refs, errors, status = capture_exchange_halts(
        objects,
        trade_date=str(DAY),
        symbols={"600000"},
        clock=lambda: master.NOW.replace(day=DAY.day, hour=10),
    )
    assert not errors and status["confirmed_count"] == 0
    if invalid_quote:
        assert not refs and status["closing_confirmed_count"] == 0
        return
    assert len(refs) == 4 and status["closing_confirmed_count"] == 1
    _, roster, _, _ = master._capture(objects, roster_only=True)
    starts = {}
    rows, _, _ = read_official_stock_master_captures(
        objects, [*roster, *refs], trade_date=DAY, continuous_since=starts
    )
    assert not starts
    assert [r["symbol"] for r in rows if r.get("trade_status") == "0"] == ["600000"]
    for missing in refs:
        with pytest.raises(ValueError):
            read_official_stock_master_captures(
                objects, [*roster, *(r for r in refs if r != missing)], trade_date=DAY
            )
    with pytest.raises(ValueError, match="closing_binding_invalid"):
        read_official_stock_master_captures(
            objects, [*roster, *_unbound(objects, refs)], trade_date=DAY
        )
    with pytest.raises(ValueError):
        read_official_stock_master_captures(
            objects, [*roster, *refs], trade_date=DAY + timedelta(days=1)
        )


@pytest.mark.parametrize(
    "exchange, portal",
    [
        ({"endStopReason": ""}, {}),
        ({"endStopReason": "重要公告"}, {}),
        ({"endStopDate": ""}, {}),
        ({"stopTime": "AM"}, {}),
        ({"controlType": "GB"}, {}),
        ({"type": "LSTP"}, {}),
        (
            {},
            {
                "SUSPEND_START_TIME": f"{START - timedelta(days=1)} 09:30:00",
                "SUSPEND_START_DATE": f"{START - timedelta(days=1)} 00:00:00",
            },
        ),
        ({}, {"SUSPEND_END_TIME": None}),
        ({}, {"SUSPEND_END_TIME": f"{DAY + timedelta(days=3)} 15:00:00"}),
        ({}, {"SUSPEND_END_TIME": f"{DAY + timedelta(days=4)} 14:59:59"}),
        ({}, {"SUSPEND_EXPIRE": "停牌一天"}),
        ({}, {"SUSPEND_START_TIME": f"{START} 09:31:00"}),
        ({}, {"SUSPEND_START_DATE": f"{DAY} 00:00:00"}),
        (
            {},
            {
                "SUSPEND_START_TIME": f"{DAY} 09:30:00",
                "SUSPEND_START_DATE": f"{DAY} 00:00:00",
            },
        ),
    ],
)
def test_unmatched_delisting_does_not_trigger_closing_checks(
    tmp_path, monkeypatch, exchange, portal
):
    last = DAY + timedelta(days=4)
    row = sse._row(
        startStopDate=START.strftime("%Y%m%d"),
        endStopDate=last.strftime("%Y%m%d"),
        endStopReason="终止上市",
    )
    row.update(exchange)
    notice = dict(_notice("600000"), SUSPEND_END_TIME=f"{last} 15:00:00")
    notice.update(portal)
    objects = _shanghai_page(tmp_path, monkeypatch, [row], [notice])
    monkeypatch.setattr(
        closing_status, "_download", lambda req: pytest.fail("unverified delisting")
    )
    # A dated end is not an open continuation that can be joined to an
    # earlier one-day notice. A mismatched interval gets no second request.
    request = requests.get

    def check_day(**kwargs):
        assert kwargs["params"]["startStopDate"] == DAY.strftime("%Y%m%d")
        return request(**kwargs)

    monkeypatch.setattr(requests, "get", check_day)
    refs, _, _ = capture_exchange_halts(
        objects,
        trade_date=str(DAY),
        symbols={"600000"},
        clock=lambda: master.NOW.replace(day=DAY.day, hour=10),
    )
    assert not refs
