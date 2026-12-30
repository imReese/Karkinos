"""The official roster survives status outages. Only dated proofs can fill gaps."""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from data.market.capture import read_provider_raw_payload
from data.providers import eastmoney
from data.providers.akshare import AKShareSource
from data.providers.baostock import _login
from data.store import (
    DataStore,
    require_stock_master_capture_evidence,
    stock_master_nontrading_instruments,
)
from server.db import AppDatabase
from server.services.market import market_universe_automation as automation
from server.services.market.market_universe_truth import MarketUniversePolicy
from tests.data.providers import test_official_stock_master as master
from tests.data.providers import test_sse_structured_suspension as sse
from tests.server.test_deployment_scope_datasets import _composed

DAY = master.DAYS[-1].isoformat()


def _sse_page(tmp_path, *, closed=True, symbol="600000"):
    stamp = DAY.replace("-", "")
    obj, c = sse._capture(
        tmp_path,
        rows=[
            sse._row(
                productCode=symbol,
                startStopDate=stamp,
                endStopDate=stamp if closed else "",
            )
        ],
    )
    return SimpleNamespace(
        content=read_provider_raw_payload(obj, c), raise_for_status=lambda: None
    )


@pytest.fixture
def market(tmp_path, monkeypatch, request):
    objects, _ = _composed(tmp_path)
    store = DataStore(tmp_path)
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    roster = master._capture(
        objects, roster_only=True, names=getattr(request, "param", None)
    )
    source = AKShareSource()
    calls = []

    def lists(*args, **kwargs):
        calls.append("lists")
        return roster

    def denied(*args, **kwargs):
        calls.append("primary")
        assert store.get_market_universe_snapshot(trade_date=DAY) is not None
        _login(
            SimpleNamespace(
                login=lambda: SimpleNamespace(
                    error_code="10001011", error_msg="private"
                )
            )
        )

    def exchange(**kwargs):
        calls.append("exchange")
        assert kwargs["params"]["startStopDate"] == DAY.replace("-", "")
        return _sse_page(tmp_path, closed=False)

    def bars(day):
        symbols = [
            r["symbol"] for r in roster[0] if day != DAY or r["symbol"] != "600000"
        ]
        return pd.DataFrame(
            {
                "symbol": symbols,
                "timestamp": pd.Timestamp(day),
                "open": 10.0,
                "high": 10.1,
                "low": 9.9,
                "close": 10.0,
                "volume": 1000,
                "amount": 10000.0,
            }
        )

    monkeypatch.setattr(source, "capture_symbol_metadata", lists)
    monkeypatch.setattr(eastmoney, "capture_baostock_stock_status", denied)
    from data.providers.exchange_status import capture_exchange_halts

    monkeypatch.setattr(
        source,
        "capture_exchange_halts",
        lambda *a, **kw: capture_exchange_halts(
            *a, **kw, clock=lambda: master.NOW + timedelta(hours=1)
        ),
    )
    monkeypatch.setattr("requests.get", exchange)
    monkeypatch.setattr(
        "data.providers.eastmoney_suspension._download",
        lambda req: json.dumps(
            {
                "success": True,
                "result": {
                    "pages": 1,
                    "count": 1,
                    "data": [
                        {
                            "SECURITY_CODE": "600000",
                            "SECUCODE": "600000.SH",
                            "SUSPEND_START_TIME": DAY + " 09:30:00",
                            "SUSPEND_END_TIME": DAY + " 15:00:00",
                        }
                    ],
                },
            }
        ).encode(),
    )
    monkeypatch.setattr(source, "fetch_market_daily_bars", bars, raising=False)
    monkeypatch.setattr(
        automation, "latest_verified_closed_trading_date", lambda *_: DAY
    )
    monkeypatch.setattr(
        automation,
        "verified_trading_dates",
        lambda *a, **kw: [d.isoformat() for d in master.DAYS],
    )
    for d in master.DAYS:
        store.ingest_market_daily_batch(
            trade_date=d.isoformat(), provider_name="akshare", bars=bars(d.isoformat())
        )

    def service():
        return automation.MarketUniverseAutomationService(
            db=db,
            data_store=store,
            source=source,
            config=SimpleNamespace(
                data_source="akshare", start_date=master.DAYS[0].isoformat()
            ),
            policy=MarketUniversePolicy(
                minimum_master_member_count=8, minimum_history_rows=2
            ),
            throttle_seconds=0,
        )

    return SimpleNamespace(
        store=store, db=db, source=source, calls=calls, objects=objects, service=service
    )


def test_denied_status_preserves_membership_and_recovers_from_exchange_after_restart(
    market, monkeypatch, tmp_path
):
    first = market.service().run_due(now=master.NOW)
    payload = json.loads(first["payload_json"])
    assert first["status"] == "failed"
    assert market.calls == ["lists", "primary", "exchange"]
    assert "private" not in first["payload_json"]
    detail = payload["session_status"]
    assert detail["code"] == "10001011" and detail["primary"] == "access_denied"
    assert detail["unresolved_symbols"] == ["600000"]
    assert payload["full_market_uncovered_symbol_session_count"] == 1
    initial = market.store.get_market_universe_snapshot(trade_date=DAY)
    require_stock_master_capture_evidence(market.objects, initial)
    assert not stock_master_nontrading_instruments(initial, session_date=DAY)
    monkeypatch.setattr("requests.get", lambda **kwargs: _sse_page(tmp_path))
    later = market.service().run_due(now=master.NOW + timedelta(hours=2))
    detail = json.loads(later["payload_json"])["session_status"]
    assert detail["cooling_down"] and detail["unresolved_count"] == 0
    assert (
        json.loads(later["payload_json"])["full_market_uncovered_symbol_session_count"]
        == 0
    )
    assert detail["exchange_resolved_count"] == 1
    assert detail["eastmoney"]["confirmed_count"] == 1
    assert (
        detail["eastmoney"]["capture_id"]
        not in market.store.get_market_universe_snapshot(trade_date=DAY)[
            "source_capture_ids"
        ]
    )
    assert market.calls.count("primary") == market.calls.count("lists") == 1
    assert len(market.db.list_automation_alerts_sync()) == 1
    recovered = market.store.get_market_universe_snapshot(trade_date=DAY)
    assert initial["members"] == recovered["members"]
    assert initial["snapshot_id"] != recovered["snapshot_id"]
    assert (
        market.store.get_market_universe_snapshot(trade_date=DAY, as_of=master.NOW)
        == initial
    )
    require_stock_master_capture_evidence(market.objects, recovered)
    assert [
        i.symbol
        for i in stock_master_nontrading_instruments(recovered, session_date=DAY)
    ] == ["600000"]
    assert not market.db.get_action_tasks_sync()


@pytest.mark.parametrize("market", [{"600000": "*ST样例"}], indirect=True)
def test_excluded_stock_still_needs_dated_market_evidence(
    market, monkeypatch, tmp_path
):
    first = market.service().run_due(now=master.NOW)
    payload = json.loads(first["payload_json"])
    status = payload["session_status"]
    assert "exchange" in market.calls
    assert status["unresolved_count"] == 0 and not status["unresolved_symbols"]
    assert status["market_unresolved_symbols"] == ["600000"]
    from server.services.decision.daily_diagnostics import _coverage

    session = _coverage(market.db, DAY)["session_status"]
    assert session["verification"] == "degraded"
    assert session["market_unresolved_count"] == 1 and session["unresolved_count"] == 0
    assert payload["full_market_uncovered_symbol_session_count"] == 1

    monkeypatch.setattr("requests.get", lambda **kwargs: _sse_page(tmp_path))
    later = market.service().run_due(now=master.NOW + timedelta(hours=2))
    payload = json.loads(later["payload_json"])
    assert payload["session_status"]["market_unresolved_count"] == 0
    assert payload["full_market_uncovered_symbol_session_count"] == 0
    assert payload["verified_halt_session_count"] == 1
    current = market.store.get_market_universe_snapshot(trade_date=DAY)
    require_stock_master_capture_evidence(market.objects, current)
    assert [
        k.symbol for k in stock_master_nontrading_instruments(current, session_date=DAY)
    ] == ["600000"]


def test_conflicting_active_status_cannot_be_replaced_with_exchange_halt(
    market, tmp_path, monkeypatch
):
    monkeypatch.setattr("requests.get", lambda **kwargs: _sse_page(tmp_path))
    from data.market.capture import capture_provider_payload

    raw = json.dumps(
        {
            "fields": ["code", "tradeStatus"],
            "rows": [{"code": "sh.600000", "tradeStatus": "1"}],
        }
    ).encode()
    c = capture_provider_payload(
        market.objects,
        provider="baostock",
        operation="query_all_stock",
        request={"day": DAY},
        raw_payload=raw,
        record_count=1,
        payload_format="baostock.daily_roster.public_response.v1",
        adapter_version="karkinos.official_stock_master.v1",
        started_at=master.NOW,
        completed_at=master.NOW + timedelta(seconds=1),
    )
    monkeypatch.setattr(
        eastmoney, "capture_baostock_stock_status", lambda *a, **kw: c.capture_id
    )
    result = market.service().run_due(now=master.NOW)
    assert result["status"] == "failed"
    assert (
        json.loads(result["payload_json"])["error"]["message"]
        == "stock_master_trading_status_conflict"
    )
    saved = market.store.get_market_universe_snapshot(trade_date=DAY)
    assert not stock_master_nontrading_instruments(saved, session_date=DAY)


def test_unavailable_status_backs_off_without_accumulating_pending_delays(
    market, monkeypatch
):
    def disconnected(*args, **kwargs):
        market.calls.append("offline")
        raise TimeoutError("private provider response")

    monkeypatch.setattr(eastmoney, "capture_baostock_stock_status", disconnected)

    def poll(hours):
        result = market.service().run_due(now=master.NOW + timedelta(hours=hours))
        assert "private" not in result["payload_json"]
        return json.loads(result["payload_json"])["session_status"]

    assert poll(0)["failures"] == 1
    assert poll(1)["failures"] == 2
    assert poll(2)["cooling_down"]
    assert market.calls.count("offline") == 2
    assert poll(3)["failures"] == 3
    assert market.calls.count("lists") == 1


def test_history_measurement_does_not_mix_dates_or_disclose_provider_errors():
    from server.services.decision.daily_diagnostics import _coverage

    def run(day, stamp, **payload):
        return {
            "status": "failed",
            "finished_at": stamp,
            "payload_json": json.dumps(
                {
                    "trade_date": day,
                    "security_master_provider": "akshare",
                    "daily_bar_provider": "tushare",
                    **payload,
                }
            ),
        }

    rows = [
        run(
            DAY,
            "latest",
            error={"message": "baostock_login_rejected", "detail": "secret"},
        ),
        run("2026-09-17", "unrelated", full_market_uncovered_symbol_session_count=40),
        run(DAY, "measured", full_market_uncovered_symbol_session_count=2),
    ]
    result = _coverage(
        SimpleNamespace(list_automation_runs_sync=lambda **kwargs: rows), DAY
    )
    assert result["as_of"] == "latest" and result["measured_at"] == "measured"
    assert result["status"] == "blocked" and result["uncovered"] == 2
    assert result["session_status"] == {
        "primary": "login_rejected",
        "verification": "unavailable",
    }
    assert "secret" not in str(result)


def test_intraday_counterevidence_withholds_the_conflicting_exchange_capture(
    market, tmp_path, monkeypatch
):
    from server.services.decision.daily_diagnostics import _coverage

    monkeypatch.setattr("requests.get", lambda **kwargs: _sse_page(tmp_path))

    def partial(request):
        assert DAY in request["params"]["filter"]
        return json.dumps(
            {
                "success": True,
                "result": {
                    "pages": 1,
                    "count": 1,
                    "data": [
                        {
                            "SECURITY_CODE": "600000",
                            "SECUCODE": "600000.SH",
                            "SUSPEND_START_TIME": DAY + " 10:30:00",
                            "SUSPEND_END_TIME": DAY + " 11:00:00",
                        }
                    ],
                },
            }
        ).encode()

    monkeypatch.setattr("data.providers.eastmoney_suspension._download", partial)
    result = market.service().run_due(now=master.NOW)
    assert result["status"] == "failed"
    details = _coverage(market.db, DAY)["session_status"]
    assert details["unresolved_count"] == 1
    assert details["eastmoney"] == {
        "status": "conflict",
        "listed_count": 1,
        "overlap_count": 1,
        "confirmed_count": 0,
        "conflicts": ["600000"],
    }
    assert not stock_master_nontrading_instruments(
        market.store.get_market_universe_snapshot(trade_date=DAY), session_date=DAY
    )


def test_closing_checks_resolve_a_prior_continuation_after_primary_denial(
    market, tmp_path, monkeypatch
):
    from data.providers import closing_status, eastmoney_suspension
    from server.services.decision.daily_diagnostics import _coverage
    from tests.data.providers.test_closing_status import START, _notice, _quote

    initial = market.service().run_due(now=master.NOW)
    assert (
        json.loads(initial["payload_json"])[
            "full_market_uncovered_symbol_session_count"
        ]
        == 1
    )
    obj, cap = sse._capture(
        tmp_path,
        rows=[
            sse._row(
                startStopDate=START.strftime("%Y%m%d"), endStopDate="", endStopReason=""
            )
        ],
    )
    monkeypatch.setattr(
        "requests.get",
        lambda **kw: SimpleNamespace(
            content=read_provider_raw_payload(obj, cap), raise_for_status=lambda: None
        ),
    )
    monkeypatch.setattr(
        eastmoney_suspension,
        "_download",
        lambda req: json.dumps(
            {
                "success": True,
                "result": {"count": 1, "pages": 1, "data": [_notice("600000")]},
            }
        ).encode(),
    )

    def closing(request):
        return _quote("sh600000", "sina" if "sinajs" in request["url"] else "tencent")

    monkeypatch.setattr(closing_status, "_download", closing)
    result = market.service().run_due(now=master.NOW + timedelta(hours=2))
    payload = json.loads(result["payload_json"])
    assert payload["full_market_uncovered_symbol_session_count"] == 0
    status = _coverage(market.db, DAY)["session_status"]
    assert status["cooling_down"] and market.calls.count("primary") == 1
    assert status["primary"] == "access_denied" and status["unresolved_count"] == 0
    assert status["eastmoney"]["closing_confirmed_count"] == 1
    assert "capture_id" not in status["eastmoney"]
    new = market.store.get_market_universe_snapshot(trade_date=DAY)
    old = market.store.get_market_universe_snapshot(trade_date=DAY, as_of=master.NOW)
    assert old["members"] == new["members"]
    assert not stock_master_nontrading_instruments(old, session_date=DAY)
    require_stock_master_capture_evidence(market.objects, new)
    assert [
        k.symbol for k in stock_master_nontrading_instruments(new, session_date=DAY)
    ] == ["600000"]
    assert not stock_master_nontrading_instruments(new, session_date=master.DAYS[0])
    assert not market.db.get_action_tasks_sync()


@pytest.mark.parametrize("delisting", [False, True])
def test_partial_recovery_rechecks_only_the_remaining_stock(
    market, tmp_path, monkeypatch, delisting
):
    import requests

    from data.providers import closing_status
    from server.services.market import stock_session_status
    from tests.data.providers.test_closing_status import (
        START,
        _closed,
        _full_day,
        _notice,
        _quote,
        _shanghai_page,
    )

    # Two gaps on one native page. The second proof arrives on a later pass.
    original = stock_session_status._observed_symbols
    monkeypatch.setattr(
        stock_session_status,
        "_observed_symbols",
        lambda *args: original(*args) - {"600001"},
    )
    last = master.NOW.date() + timedelta(days=2)
    second_notice = _notice("600001")
    if delisting:
        second_notice["SUSPEND_END_TIME"] = f"{last} 15:00:00"
    _shanghai_page(
        tmp_path,
        monkeypatch,
        [
            _closed("600000"),
            sse._row(
                productCode="600001",
                startStopDate=START.strftime("%Y%m%d"),
                endStopDate=last.strftime("%Y%m%d") if delisting else "",
                endStopReason="终止上市" if delisting else "",
            ),
        ],
        [_full_day("600000"), second_notice],
    )

    def timeout(request):
        raise requests.Timeout()

    monkeypatch.setattr(closing_status, "_download", timeout)
    first = market.service().run_due(now=master.NOW + timedelta(hours=1))
    assert json.loads(first["payload_json"])["session_status"][
        "unresolved_symbols"
    ] == ["600001"]
    before = market.store.get_market_universe_snapshot(trade_date=DAY)

    def restored(request):
        assert request["url"].endswith("=sh600001")
        return _quote("sh600001", "sina" if "sinajs" in request["url"] else "tencent")

    monkeypatch.setattr(closing_status, "_download", restored)
    from data.providers.exchange_status import capture_exchange_halts

    monkeypatch.setattr(
        market.source,
        "capture_exchange_halts",
        lambda *a, **kw: capture_exchange_halts(
            *a, **kw, clock=lambda: master.NOW + timedelta(hours=3)
        ),
    )
    second = market.service().run_due(now=master.NOW + timedelta(hours=4))
    assert json.loads(second["payload_json"])["session_status"]["unresolved_count"] == 0
    after = market.store.get_market_universe_snapshot(trade_date=DAY)
    assert set(before["source_capture_ids"]) < set(after["source_capture_ids"])
    for snap, count in [(before, 1), (after, 2)]:
        require_stock_master_capture_evidence(market.objects, snap)
        assert len(stock_master_nontrading_instruments(snap, session_date=DAY)) == count
    assert (
        market.store.get_market_universe_snapshot(
            trade_date=DAY, as_of=master.NOW + timedelta(hours=2)
        )
        == before
    )


def test_live_sync_finishes_after_its_last_observation(market, monkeypatch):
    start = automation.get_shanghai_now(master.NOW)
    end = start + timedelta(hours=1, seconds=10)
    clock = iter([start, end])
    convert = automation.get_shanghai_now
    monkeypatch.setattr(
        automation,
        "get_shanghai_now",
        lambda now=None: convert(now) if now else next(clock, end),
    )
    row = market.service().run_due()
    assert row["started_at"] == start.isoformat()
    assert row["finished_at"] == end.isoformat()


@pytest.mark.parametrize(
    "expected,status", [(DAY, "ready"), ("2026-09-21", "stale"), (None, "unavailable")]
)
def test_daily_verification_is_independent_of_provider_and_research_history(
    expected, status
):
    from server.services.decision.daily_diagnostics import _coverage

    def run(snapshot, stamp, resolved):
        return {
            "finished_at": stamp,
            "status": "failed",
            "payload_json": json.dumps(
                {
                    "trade_date": DAY,
                    "market_universe_snapshot_id": snapshot,
                    "security_master_provider": "akshare",
                    "daily_bar_provider": "tushare",
                    "full_market_uncovered_symbol_session_count": 120,
                    "session_status": {
                        "primary": "access_denied",
                        "unresolved_count": 0,
                        "exchange_resolved_count": resolved,
                        "private_detail": "excluded",
                    },
                }
            ),
        }

    rows = [
        run("bound", "current", None),
        run("unrelated", "wrong", 9),
        run("bound", "recovered", 3),
    ]
    result = _coverage(
        SimpleNamespace(list_automation_runs_sync=lambda **_: rows), expected
    )
    assert result["status"] == "blocked" and result["uncovered"] == 120
    session = result["session_status"]
    assert session["primary"] == "access_denied" and session["verification"] == status
    assert session["last_recovery"] == {"resolved": 3, "as_of": "recovered"}
    assert "private_detail" not in str(result)
    rows.pop()
    assert (
        "last_recovery"
        not in _coverage(
            SimpleNamespace(list_automation_runs_sync=lambda **_: rows), expected
        )["session_status"]
    )
