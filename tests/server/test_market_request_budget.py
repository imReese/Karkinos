"""SDK limits are independent of the existing daily job-attempt ledger."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from data.market.provider_requests import (
    ProviderRequestDeferred,
    bind_provider_requests,
    provider_call,
)
from data.providers.tushare import (
    TUSHARE_DAILY_BAR_DESCRIPTOR,
    fetch_tushare_pro_market_daily,
)
from server.config import ServerConfig
from server.db import AppDatabase
from server.persistence.jobs import SQLiteJobStore
from server.persistence.market_daily_call_budget import (
    MarketDailyProviderBudgetExhausted,
    reserve_market_daily_provider_call,
)
from server.persistence.market_request_budget import MarketRequestBudget, request_job

NOW = datetime(2026, 12, 14, 15, 59, 45, tzinfo=timezone.utc)
DAILY = "tushare.daily"


@pytest.fixture
def db(tmp_path):
    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    return db


def budget(db, now=NOW, *, mode="enforce", **limits):
    config = SimpleNamespace(market_request_limits={"mode": mode, DAILY: limits})
    return MarketRequestBudget(db.path, config, clock=lambda: now)


def test_shared_rolling_window_fences_last_slot_even_after_midnight(db):
    def dispatch(_):
        try:
            return budget(db, minute=3)(DAILY, lambda: 1)
        except ProviderRequestDeferred as exc:
            assert exc.retry_at == NOW + timedelta(minutes=1)
            return 0

    with ThreadPoolExecutor(8) as pool:
        assert sum(pool.map(dispatch, range(16))) == 3
    after = NOW + timedelta(seconds=16)
    quota = budget(db, after, minute=3)
    assert quota.status(after)["endpoints"][DAILY]["used"] == 0
    with pytest.raises(ProviderRequestDeferred):
        quota(
            DAILY, lambda: pytest.fail("wall clock rollover must not erase 60s window")
        )
    assert budget(db, NOW + timedelta(minutes=1), minute=3)(DAILY, lambda: True)


def test_priority_capacity_shared_by_direct_and_worker_calls(db):
    sdk = budget(db, daily=3, background_daily=2)
    client = SimpleNamespace(daily=lambda **kwargs: kwargs["trade_date"])
    with bind_provider_requests(sdk):
        with request_job(background=True, guard=lambda *_: None):
            for _ in range(2):
                assert provider_call(DAILY, lambda: 42) == 42
            with pytest.raises(ProviderRequestDeferred) as deferred:
                provider_call(
                    DAILY, lambda: pytest.fail("history invaded protected capacity")
                )
            assert deferred.value.retry_at == NOW + timedelta(seconds=15)
        assert (
            fetch_tushare_pro_market_daily(client, trade_date="20261214") == "20261214"
        )
        with pytest.raises(ProviderRequestDeferred):
            fetch_tushare_pro_market_daily(client, trade_date="20261214")
    status = sdk.status(NOW)["endpoints"][DAILY]
    assert (status["used"], status["deferred"], status["completed"]) == (3, 2, 3)


def test_start_in_observation_mode_then_enforce_on_first_full_shanghai_day(db):
    sdk = budget(db, mode="next_day", daily=1)
    for _ in range(2):
        sdk(DAILY, lambda: None)
    assert not sdk.status(NOW)["enforcing"]
    after = NOW + timedelta(seconds=16)
    other = budget(db, after, mode="next_day", daily=1)
    assert other.status(after)["enforcing"]
    other(DAILY, lambda: None)
    with pytest.raises(ProviderRequestDeferred):
        other(DAILY, lambda: None)


def test_failed_calls_are_spent_and_provider_cooldowns_are_endpoint_scoped(db):
    sdk = budget(db)

    def limited():
        raise RuntimeError("token=SECRET 频率超限 1次/小时")

    with pytest.raises(ProviderRequestDeferred) as deferred:
        sdk("tushare.dividend", limited)
    assert deferred.value.retry_at == NOW + timedelta(hours=1)
    other = budget(db, NOW + timedelta(seconds=20))
    with pytest.raises(ProviderRequestDeferred):
        other("tushare.dividend", lambda: pytest.fail("cooldown was lost"))
    assert other(DAILY, lambda: 3) == 3
    status = sdk.status(NOW + timedelta(seconds=20))
    assert "SECRET" not in json.dumps(status)
    with pytest.raises(TimeoutError):
        other(DAILY, lambda: (_ for _ in ()).throw(TimeoutError()))
    status = other.status(NOW + timedelta(seconds=20))["endpoints"][DAILY]
    assert (status["used"], status["failed"]) == (2, 1)


def test_config_rejects_unknown_endpoint_and_invalid_background_ceiling(tmp_path):
    path = tmp_path / "config.json"
    for override in (
        {"tushare.dialy": {}},
        {DAILY: {"daily": True}},
        {DAILY: {"minute": 2, "background_minute": 3}},
    ):
        path.write_text(json.dumps({"market_data": {"request_limits": override}}))
        with pytest.raises(ValueError):
            ServerConfig.from_json(path)
    path.write_text(
        json.dumps(
            {"market_data": {"request_limits": {"tushare.dividend": {"hour": 1}}}}
        )
    )
    assert ServerConfig.from_json(path).market_request_limits["tushare.dividend"] == {
        "hour": 1
    }


def test_forward_queue_and_bound_dividend_demand_reduce_remaining_backfill_slots(db):
    store = SQLiteJobStore(db.path)
    for index in range(5):
        store.enqueue(
            "market_daily_verified",
            {"trade_date": "2026-12-14", "index": index},
            now=NOW,
        )
    store.enqueue("research_corporate_action_day", {"date": "2026-12-14"}, now=NOW)
    store.enqueue("fixture", {"task": True}, now=NOW)
    job = store.claim("fixture", "owner", now=NOW)

    def reserve(history):
        reserve_market_daily_provider_call(
            db.path,
            job.lease,
            TUSHARE_DAILY_BAR_DESCRIPTOR,
            now=NOW,
            daily_limit=10,
            background_history=history,
            defer_job=False,
        )

    reserve(True)
    with pytest.raises(MarketDailyProviderBudgetExhausted):
        reserve(True)
    reserve(False)


def test_explicit_account_cooldown_respects_retry_after_without_affecting_other_groups(
    db,
):
    sdk = budget(db)

    class Throttle(Exception):
        response = SimpleNamespace(status_code=429, headers={"Retry-After": "130"})

    def limit():
        raise Throttle("account-wide rate limit")

    with pytest.raises(ProviderRequestDeferred):
        sdk("tushare.daily", limit)
    with pytest.raises(ProviderRequestDeferred) as blocked:
        budget(db).check("tushare.fund_nav")
    assert blocked.value.reason == "provider_account_limited"
    assert blocked.value.retry_at == NOW + timedelta(seconds=130)
    assert sdk("eastmoney.dividend", lambda: True)
    budget(db, NOW + timedelta(seconds=130)).check("tushare.daily")


def test_quiet_rollout_day_and_guard_rejection_do_not_spend_requests(db):
    sdk = budget(db, mode="next_day")
    sdk.start()
    after = NOW + timedelta(seconds=20)
    active = budget(db, after, mode="next_day")
    active.start()
    assert active.status(after)["enforcing"]

    def revoked(*args):
        raise ValueError("observation_revoked")

    with (
        request_job(background=True, guard=revoked),
        pytest.raises(ValueError, match="observation_revoked"),
    ):
        active(DAILY, lambda: pytest.fail("revoked request escaped"))
    assert active.status(after)["endpoints"][DAILY]["used"] == 0


def test_history_classification_protects_the_latest_close_and_forward_jobs():
    from server.workers.data_worker import _background_history

    latest = NOW.date()

    def check(payload):
        return _background_history(SimpleNamespace(payload=payload), latest)

    assert not check({"trade_date": latest.isoformat()})
    prior = {"trade_date": (latest - timedelta(days=1)).isoformat()}
    assert check(prior)
    assert not check({**prior, "observation_automation": {"observation_id": "fixture"}})


def test_repeated_history_transport_errors_pause_only_that_endpoint_and_resume(db):
    def offline():
        raise ConnectionError("do not store private URL")

    with request_job(background=True, guard=lambda *_: None):
        for _ in range(3):
            with pytest.raises(ConnectionError):
                budget(db)(DAILY, offline)
        with pytest.raises(ProviderRequestDeferred) as pause:
            budget(db, NOW + timedelta(seconds=40)).check(DAILY)
        assert pause.value.reason == "history_transport_backoff"
        assert pause.value.retry_at == NOW + timedelta(minutes=5)
        budget(db).check("tushare.fund_daily")
    # No foreground cooldown, even across Shanghai midnight. Success clears it.
    later = budget(db, NOW + timedelta(seconds=45))
    assert later(DAILY, lambda: True)
    with request_job(background=True, guard=lambda *_: None):
        later.check(DAILY)
        for _ in range(4):
            with pytest.raises(ValueError):
                later(DAILY, lambda: int("bad payload"))
        later.check(DAILY)


def test_delayed_history_counts_one_job_even_if_two_sources_hit_their_caps(db):
    from data.providers.baostock import BAOSTOCK_DAILY_BAR_DESCRIPTOR
    from server.persistence.market_daily_call_budget import (
        BUDGET_DEFERRED_CODE,
        market_daily_provider_call_budget_status,
    )

    queue = SQLiteJobStore(db.path)
    queue.enqueue("market_daily_verified", {"range_start_date": "2026-01-05"}, now=NOW)
    job = queue.claim("market_daily_verified", "test-worker", now=NOW)
    for provider in [TUSHARE_DAILY_BAR_DESCRIPTOR, BAOSTOCK_DAILY_BAR_DESCRIPTOR]:
        for _ in range(3):
            reserve_market_daily_provider_call(
                db.path,
                job.lease,
                provider,
                now=NOW,
                background_history=True,
                defer_job=False,
            )
    queue.fail(
        job.lease,
        now=NOW,
        error=BUDGET_DEFERRED_CODE,
        retry_seconds=90,
        preserve_retry_allowance=True,
    )
    status = market_daily_provider_call_budget_status(db.path, now=NOW)
    assert status["delayed"]["history_jobs_at_provider_limit"] == 1
    assert status["groups"]["tushare"]["remaining"] == 97
    reset = market_daily_provider_call_budget_status(
        db.path, now=NOW + timedelta(seconds=20)
    )
    assert reset["delayed"]["history_jobs_at_provider_limit"] == 0

    queue.set_queue_paused(
        "older_batch",
        paused=True,
        expected_revision=0,
        now=NOW,
        actor="operator",
        reason="Overlapping inputs",
        job_ids=[job.job_id],
    )
    paused = market_daily_provider_call_budget_status(db.path, now=NOW)
    assert paused["delayed"]["count"] == 0
    assert paused["delayed"]["next_at"] is None
    assert paused["delayed"]["history_jobs_at_provider_limit"] == 0
    assert paused["groups"] == status["groups"]

    queue.set_queue_paused(
        "older_batch",
        paused=False,
        expected_revision=1,
        now=NOW,
        actor="operator",
        reason="Resume",
    )
    assert (
        market_daily_provider_call_budget_status(db.path, now=NOW)["delayed"]
        == status["delayed"]
    )
    queue.enqueue_successor(
        queue.get(job.job_id),
        {**job.payload, "observation_round": "replacement"},
        now=NOW,
        actor="operator",
        reason="Replace original",
    )
    after = market_daily_provider_call_budget_status(db.path, now=NOW)
    assert after["delayed"] == paused["delayed"]
    assert after["groups"] == status["groups"]


def test_transport_suppression_is_shared_temporary_and_not_a_quota(db):
    from data.market.provider_requests import deprioritized_endpoints

    index = "eastmoney.index_zh_a_hist"
    endpoints = {index, "sina.stock_zh_index_daily", "eastmoney.stock_zh_a_hist"}
    sdk = budget(db)

    def failed():
        raise ConnectionError("temporary network failure")

    for _ in range(3):
        with pytest.raises(ConnectionError):
            sdk(index, failed)
    other = budget(db, NOW + timedelta(minutes=1))
    with bind_provider_requests(other):
        assert deprioritized_endpoints(endpoints) == {index}
        assert (
            other.status(NOW + timedelta(minutes=1))["endpoints"][index][
                "transport_failures"
            ]
            == 3
        )
        other.check(index)
    with bind_provider_requests(budget(db, NOW + timedelta(minutes=5))):
        assert not deprioritized_endpoints(endpoints)
    assert other(index, lambda: "ok") == "ok"
    assert not other.deprioritized(endpoints)


def test_exchange_api_has_its_own_background_and_total_budgets(db):
    endpoint = "bse_official.dayKline"
    sdk = budget(db)
    with request_job(background=True, guard=lambda *_: None):
        for _ in range(20):
            sdk(endpoint, lambda: True)
        with pytest.raises(ProviderRequestDeferred):
            sdk.check(endpoint)
        sdk.check("eastmoney.stock_zh_a_hist")
    sdk.check(endpoint)
    assert sdk.status(NOW)["endpoints"][endpoint]["used"] == 20


def test_baostock_login_denial_is_shared_by_roster_and_daily_requests(db):
    from data.market.contracts import DailyBarRequest
    from data.market.provider_requests import check_daily_requests
    from data.providers.baostock import (
        BAOSTOCK_DAILY_BAR_DESCRIPTOR,
        BaoStockDailyBarUnavailableError,
        baostock_session,
    )
    from data.providers.eastmoney import capture_baostock_stock_status
    from server.services.market.stock_session_status import _primary_capture
    from tests.server.test_verified_interval_dataset import STOCK

    calls = []

    def login():
        calls.append(True)
        return SimpleNamespace(error_code="10001011", error_msg="private")

    client = SimpleNamespace(login=login)
    source = SimpleNamespace(
        refresh_symbol_status=lambda store, trade_date: capture_baostock_stock_status(
            store, trade_date=trade_date, bao_client=client
        )
    )
    details = {}
    with bind_provider_requests(budget(db)):
        assert _primary_capture(db, source, None, str(NOW.date()), NOW, details) is None
    assert details["primary"] == "access_denied" and details["code"] == "10001011"
    assert not details["cooling_down"]
    retry = NOW + timedelta(days=1)
    # A new worker in the next Shanghai day checks before spending a job attempt.
    later = NOW + timedelta(minutes=1)
    restarted = budget(db, later)
    restarted.start()
    with bind_provider_requests(restarted):
        with pytest.raises(ProviderRequestDeferred) as blocked:
            check_daily_requests(
                BAOSTOCK_DAILY_BAR_DESCRIPTOR,
                DailyBarRequest((STOCK,), NOW.date(), NOW.date()),
            )
        assert blocked.value.retry_at == retry
        with pytest.raises(BaoStockDailyBarUnavailableError), baostock_session(client):
            pytest.fail("login was not blocked")
        details = {}
        assert (
            _primary_capture(db, source, None, str(NOW.date()), later, details) is None
        )
        assert (
            details["cooling_down"]
            and datetime.fromisoformat(details["retry_at"]) == retry
        )
        assert provider_call(DAILY, lambda: True)
    assert len(calls) == 1
    assert "private" not in json.dumps(restarted.status(later))
    budget(db, retry).check("baostock.login")


def test_workspace_start_preserves_roster_denial_without_extending_deadline(db):
    until = NOW + timedelta(minutes=20)
    db.upsert_automation_run_sync(
        {
            "run_id": "roster-denied",
            "run_type": "market_universe_sync",
            "run_date": str(NOW.date()),
            "status": "failed",
            "execution_mode": "market_data_ingestion",
            "started_at": NOW.isoformat(),
            "finished_at": NOW.isoformat(),
            "payload": {
                "session_status": {
                    "primary": "access_denied",
                    "code": "10001011",
                    "retry_at": until.isoformat(),
                }
            },
        }
    )
    for at in (NOW, NOW + timedelta(minutes=5)):
        shared = budget(db, at)
        shared.start()
        with pytest.raises(ProviderRequestDeferred) as blocked:
            shared.check("baostock.login")
        assert blocked.value.retry_at == until
    budget(db, until).check("baostock.login")
