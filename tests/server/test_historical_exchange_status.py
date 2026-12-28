"""Exchange backfill can explain dated absences, never manufacture prices."""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from data.market.capture import read_provider_raw_payload
from data.providers import exchange_status
from data.providers.historical_status import (
    capture_historical_status,
    read_historical_status,
)
from data.storage.objects import ContentAddressedObjectStore
from server.services.market.history_status import (
    historical_batches,
    historical_observations,
    record_historical_status,
)
from server.services.market.market_universe_coverage import (
    compute_market_coverage_evidence_fingerprint,
)
from tests.data.dataset import test_bse_official_activity as bse
from tests.data.providers import test_sse_structured_suspension as sh
from tests.data.providers import test_szse_memo_suspension as sz
from tests.server.test_market_history_status import _service

DAY = "2020-01-16"
END = "2020-01-17"
NOW = datetime.now(timezone.utc) + timedelta(days=1)


def test_venue_groups_are_bounded_to_exact_required_stock_sessions():
    assert historical_batches(
        {
            DAY: {"600001", "600000", "300000", "920123", "830000"},
            END: {"600000", "300000"},
            "2020-02-03": {"600000"},
        }
    ) == [
        {DAY: ["600000", "600001"], END: ["600000"]},
        {DAY: ["300000"], END: ["300000"]},
        {DAY: ["920123"]},
        {"2020-02-03": ["600000"]},
    ]


def test_shanghai_page_set_must_be_complete_consistent_and_nonoverlapping(tmp_path):
    def page(n, rows, total=26):
        def set_number(req):
            req["params"]["pageHelp.pageNo"] = str(n)

        def set_total(body):
            body["pageHelp"].update(pageNo=n, total=total, pageCount=2)

        return sh._capture(
            tmp_path, rows=rows, mutate_request=set_number, mutate_body=set_total
        )

    rows = [sh._row(productCode=str(600000 + i)) for i in range(26)]
    objects, first = page(1, rows[:25])
    _, last = page(2, rows[25:])
    _, duplicate = page(2, rows[:1])
    _, changed = page(2, rows[24:], 27)

    def read(*pages):
        return read_historical_status(
            objects, {DAY: ["600000", "600025"]}, [p.capture_id for p in pages]
        )[1]

    assert read(first, last) == {(DAY, "600000"): "0", (DAY, "600025"): "0"}
    for group in ((first,), (last, first), (first, duplicate), (first, changed)):
        with pytest.raises(ValueError):
            read(*group)


def test_only_a_completed_shenzhen_interval_exempts_a_bar(tmp_path):
    symbol = sz.KEY.symbol
    objects, cap = sz.capture(
        tmp_path,
        [sz.row(f"{DAY} 开市"), sz.row(resume=f"{END} 开市", period="取消停牌")],
    )
    sessions = {DAY: [symbol], END: [symbol]}
    _, facts = read_historical_status(objects, sessions, [cap.capture_id])
    assert facts == {(DAY, symbol): "0", (END, symbol): "not_full_day"}
    _, open_only = sz.capture(tmp_path, [sz.row(f"{DAY} 开市")])
    assert (
        read_historical_status(objects, sessions, [open_only.capture_id])[1][
            DAY, symbol
        ]
        == "unknown"
    )
    with pytest.raises(ValueError):
        read_historical_status(objects, {DAY: ["300001"]}, [cap.capture_id])


def test_beijing_no_transaction_requires_raw_replay_and_cannot_hide_activity(tmp_path):
    svc = _service(tmp_path)
    objects = ContentAddressedObjectStore(tmp_path / "research" / "objects")
    cap = bse._capture(objects)
    symbol = bse.KEYS[0].symbol
    keys = {DAY: [symbol]}
    days = [DAY, END]
    before = datetime.now(timezone.utc)
    rid = record_historical_status(
        svc._db, objects, keys, [cap.capture_id], through=END
    )
    assert (
        record_historical_status(svc._db, objects, keys, [cap.capture_id], through=END)
        == rid
    )
    assert not historical_observations(svc._db, objects, set(days), as_of=before)
    as_of = datetime.now(timezone.utc)
    data = [dict(trade_date=d, symbols=["920123"], row_count=1) for d in days]

    def replay():
        return svc._verified_session_halts(
            days, data, [], [symbol, "920123"], [], as_of=as_of
        )

    result = replay()
    assert result[DAY].no_transactions == {symbol} and not result[DAY].halted
    assert result[DAY].exchange_runs == (rid,) and END not in result
    data[0]["symbols"].append(symbol)
    assert replay()[DAY].conflicts == {symbol}
    assert (
        compute_market_coverage_evidence_fingerprint(
            snapshot_id="master",
            trading_dates=days,
            receipts=data,
            members=[symbol, "920123"],
            verified_halts=replay(),
        )
        is None
    )
    objects._path_for(cap.raw_object_ref.object_id).unlink()
    broken = replay()[DAY]
    assert broken.unavailable == {symbol} and not broken.nontrading


def test_status_recovery_precedes_price_retry_even_during_backoff(
    tmp_path, monkeypatch
):
    svc = _service(tmp_path)
    objects, cap = sh._capture(tmp_path / "research")
    calls = []

    def download(request, referer):
        calls.append(request["params"]["endStopDate"])
        return read_provider_raw_payload(objects, cap)

    monkeypatch.setattr(exchange_status, "_download", download)
    svc._security_master_source = SimpleNamespace(
        capture_historical_status=capture_historical_status
    )
    svc._recover_missing_symbols = lambda *a, **kw: pytest.fail("price should wait")
    svc._db.list_automation_runs_sync = lambda **kw: [
        {
            "payload_json": json.dumps(
                {
                    "daily_bar_provider": "test",
                    "history_recovery": {
                        "last_day": DAY,
                        "retry_at": (NOW + timedelta(hours=1)).isoformat(),
                    },
                }
            )
        }
    ]
    receipt = dict(trade_date=DAY, provider_name="test", symbols=["600001"])

    def run(status):
        return svc._recover_history(
            current=NOW,
            trade_date=END,
            provider="test",
            members=["600000", "600001"],
            metadata=[],
            receipts=[receipt],
            scoped=[],
            halts=status,
            sessions=[DAY, END],
        )

    assert run({})["status_run_id"]
    assert calls == ["20200117"]
    states = svc._verified_session_halts(
        [DAY, END], [receipt], [], ["600000", "600001"], [], as_of=NOW
    )
    assert states[DAY].halted == {"600000"}
    run(states)
    assert len(calls) == 1


@pytest.mark.parametrize(
    "problem", ["none", "wrong_start", "hole", "not_halted", "other_snapshot"]
)
def test_continuous_halt_needs_a_bound_close_and_unbroken_session_evidence(
    tmp_path, problem
):
    from datetime import date

    from server.services.market.history_status import reconcile_continuations
    from server.services.market.market_universe_coverage import StockSessionStatus

    target = date.fromisoformat(DAY)
    symbol = "600000"
    through = "2020-01-20"

    def query(req):
        req["params"]["endStopDate"] = "20200120"

    objects, capture = sh._capture(
        tmp_path, rows=[sh._row(endStopDate="", endStopReason="")], mutate_request=query
    )
    _, states = read_historical_status(
        objects, {DAY: [symbol]}, [capture.capture_id], through=through
    )
    start = states[DAY, symbol]
    assert start == target
    statuses = {
        DAY: StockSessionStatus(exchange_runs=("capture",)),
        END: StockSessionStatus(master_id="middle", master_halts=frozenset({symbol})),
        through: StockSessionStatus(
            master_id="close", master_halts=frozenset({symbol})
        ),
    }
    anchors = {through: ("close", {symbol: start})}
    if problem == "wrong_start":
        anchors[through][1][symbol] = start - timedelta(days=1)
    if problem == "hole":
        del statuses[END]
    if problem == "not_halted":
        statuses[through] = StockSessionStatus(master_id="close")
    if problem == "other_snapshot":
        anchors[through] = ("other", {symbol: start})
    reconcile_continuations(
        statuses, {DAY, END, through}, anchors, {(through, symbol, start): {DAY}}
    )
    if problem == "none":
        assert statuses[DAY].exchange_halts == {symbol}
        assert statuses[DAY].closing_snapshots == {"close"}
    else:
        assert not statuses[DAY].halted


def test_bad_exchange_page_does_not_starve_another_venue(tmp_path):
    from server.services.market.history_status import collect_historical_status

    attempts = []

    def unavailable(objects, scope, *, through):
        attempts.append(scope)
        raise ValueError("page not complete")

    gaps = {DAY: {"600000", "600001", "300001"}}
    failed = collect_historical_status(None, None, unavailable, gaps, through=END)
    assert failed["status_failed"] and not failed.get("status_run_id")
    collect_historical_status(
        None, None, unavailable, gaps, through=END, cursor=failed["status_cursor"]
    )
    assert attempts == [{DAY: ["600000", "600001"]}, {DAY: ["300001"]}]


@pytest.mark.parametrize("lost_trade", [True, False])
def test_lost_counterevidence_never_turns_a_conflict_into_coverage(
    tmp_path, lost_trade
):
    svc = _service(tmp_path)
    objects = ContentAddressedObjectStore(tmp_path / "research" / "objects")
    symbol = bse.KEYS[0].symbol
    days = [DAY, END]
    full = [
        dict(trade_date=DAY, symbols=["920123"], row_count=1),
        dict(trade_date=END, symbols=["920123", symbol], row_count=2),
    ]
    captures = {}
    for traded in (False, True):
        cap = bse._capture(objects, rows=[bse._row(bse.DAYS[1], traded=traded)])
        captures[traded] = cap
        record_historical_status(
            svc._db, objects, {DAY: [symbol]}, [cap.capture_id], through=END
        )

    def replay():
        states = svc._verified_session_halts(
            days, full, [], [symbol, "920123"], [], as_of=NOW
        )
        assert (
            compute_market_coverage_evidence_fingerprint(
                snapshot_id="master",
                trading_dates=days,
                receipts=full,
                members=[symbol, "920123"],
                verified_halts=states,
            )
            is None
        )
        return states[DAY]

    assert replay().conflicts == {symbol}
    raw = objects._path_for(captures[lost_trade].raw_object_ref.object_id)
    backup = raw.with_suffix(".missing")
    raw.rename(backup)
    broken = replay()
    assert broken.unavailable == {symbol} and not broken.nontrading
    full[0].update(symbols=[symbol, "920123"], row_count=2)
    assert replay().unavailable == {symbol}
    backup.rename(raw)
    assert replay().conflicts == {symbol}


def test_one_roster_check_does_not_delay_another_stocks_price(tmp_path, monkeypatch):
    from server.services.market.market_universe_coverage import StockSessionStatus

    svc = _service(tmp_path)
    objects, cap = sh._capture(tmp_path / "research")
    monkeypatch.setattr(
        exchange_status, "_download", lambda *a: read_provider_raw_payload(objects, cap)
    )
    svc._security_master_source = SimpleNamespace(
        capture_historical_status=capture_historical_status
    )
    calls = []

    def recover(day, provider, missing, *, known):
        calls.append((day, missing))
        return len(missing)

    svc._recover_missing_symbols = recover
    result = svc._recover_history(
        current=NOW,
        trade_date=END,
        provider="test",
        members=["600000", "600001", "600002"],
        metadata=[],
        receipts=[dict(trade_date=DAY, provider_name="test", symbols=["600002"])],
        scoped=[],
        halts={DAY: StockSessionStatus(active=frozenset({"600001"}))},
        sessions=[DAY, END],
    )
    assert result["status_run_id"]
    assert calls == [(DAY, {"600001"})]
    assert result["recovered_rows"] == 1


def test_historical_join_uses_same_start_as_verified_closing_notices(tmp_path):
    from datetime import date

    def query(req):
        req["params"]["endStopDate"] = "20200120"

    prior = sh._row(
        type="LSTP", stopTime="WH", startStopDate="20200114", endStopDate="20200114"
    )
    current = sh._row(startStopDate="20200115", endStopDate="", endStopReason="")
    objects, capture = sh._capture(
        tmp_path, rows=[current, prior], mutate_request=query
    )
    _, states = read_historical_status(
        objects, {DAY: ["600000"]}, [capture.capture_id], through="2020-01-20"
    )
    # This is only a possible start. A later close and every intermediate
    # session still need to be verified by reconcile_continuations.
    assert states[DAY, "600000"] == date(2020, 1, 14)
