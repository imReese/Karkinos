"""BSE fallback must replay both native sources and keep conflicts terminal."""

import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

from core.types import InstrumentKey, InstrumentType
from data.dataset.reader import read_daily_bar_dataset
from data.market.contracts import DailyBarProviderUnavailableError, DailyBarRequest
from data.market.provider_requests import (
    ProviderRequestDeferred,
    bind_provider_requests,
)
from data.provider_registry import ProviderRegistration, ProviderRegistry
from data.providers.bse import BseDailyBarProvider
from data.providers.eastmoney import AKSHARE_DAILY_BAR_DESCRIPTOR
from data.providers.tushare import TushareDailyBarProvider
from data.source_policy import FREE_CN_RESEARCH_V1
from data.storage.objects import ContentAddressedObjectStore
from server.services.market.range_progress import range_job_progress
from server.services.market.verified_daily_market_data import (
    VerifiedDailyMarketDataNotPublishable,
    VerifiedDailyMarketDataService,
    VerifiedDailyMarketDataUnavailable,
    VerifiedDailyMarketJobRequest,
)
from server.services.market.verified_daily_market_jobs import (
    verified_daily_instrument_batches,
)

DAYS = (date(2026, 9, 17), date(2026, 9, 18))
NOW = datetime(2026, 9, 19, 8, tzinfo=timezone.utc)
KEY = InstrumentKey("920001", InstrumentType.STOCK)


def _body(*, volume=12345, amount=123456.78, price=10):
    return (
        "karkinosHistoricalKlineRead("
        + json.dumps(
            {
                "status": 0,
                "msg": "",
                "data": [
                    {
                        "jrkp": 10,
                        "drzd": 11,
                        "drzx": 9,
                        "jrsp": price,
                        "cjl": volume,
                        "cjje": amount,
                        "jsrq": day.strftime("%Y%m%d"),
                        "zrsp": 10,
                    }
                    for day in (*DAYS, date(2026, 9, 21))
                ],
            }
        )
        + ");"
    )


def _payload(historical, keys=(KEY,)):
    days = DAYS if historical else DAYS[-1:]
    fields = {}
    refs = ("calendar:fixture",)
    if historical:
        fields = dict(
            range_start_date=days[0],
            range_end_date=days[-1],
            session_memberships=tuple((day, keys, refs) for day in days),
        )
    return VerifiedDailyMarketJobRequest(
        trade_date=days[-1],
        instruments=keys,
        source_policy_id=FREE_CN_RESEARCH_V1.policy_id,
        calendar_evidence_refs=refs,
        **fields,
    ).to_payload()


def _service(tmp_path, monkeypatch, *, body, tu_amount=123.456):
    calls = []

    class Local:
        def daily(self, ts_code, start_date, end_date):
            calls.append("tushare")
            return pd.DataFrame(
                [
                    {
                        "ts_code": ts_code,
                        "trade_date": d.strftime("%Y%m%d"),
                        "open": 10.0,
                        "high": 11.0,
                        "low": 9.0,
                        "close": 10.0,
                        "vol": 123.45,
                        "amount": tu_amount,
                    }
                    for d in DAYS
                    if start_date <= d.strftime("%Y%m%d") <= end_date
                ]
            )

    class Unavailable:
        descriptor = AKSHARE_DAILY_BAR_DESCRIPTOR

        def fetch_daily_bars(self, request):
            calls.append("akshare")
            raise DailyBarProviderUnavailableError("offline")

    def fetch(request):
        calls.append("bse_official")
        assert request["url"].endswith(("/920001.do", "/920002.do"))
        return body

    providers = [
        TushareDailyBarProvider(client=Local(), clock=lambda: NOW),
        Unavailable(),
        BseDailyBarProvider(fetch=fetch, clock=lambda: NOW),
    ]
    registry = ProviderRegistry(
        tuple(
            ProviderRegistration(
                name=p.descriptor.provider,
                upstream_group=p.descriptor.upstream_group,
                daily_bar_factory=lambda p=p: p,
            )
            for p in providers
        )
    )
    monkeypatch.setattr(
        "server.services.market.verified_daily_market_data.provider_registry_for_config",
        lambda *a, **kw: registry,
    )
    return VerifiedDailyMarketDataService(tmp_path, SimpleNamespace()), calls


@pytest.mark.parametrize("historical", [False, True])
def test_outage_can_use_exchange_with_verified_raw_precision(
    tmp_path, monkeypatch, historical
):
    service, calls = _service(tmp_path, monkeypatch, body=_body())
    result = service.run(_payload(historical), checked_at=NOW)
    assert calls == ["tushare", "akshare", "bse_official"]
    assert result.source_resolution.selected_pair == ("tushare", "bse_official")
    assert result.source_resolution.unavailable_providers == ("akshare",)
    dataset = read_daily_bar_dataset(
        ContentAddressedObjectStore(tmp_path / "objects"), result.dataset_ref
    )
    assert dataset.snapshot.verification_bound
    assert dataset.row_count == (2 if historical else 1)


@pytest.mark.parametrize(
    "changed",
    [{"amount": 123455.99}, {"amount": 123457}, {"volume": 12346}, {"price": 10.01}],
)
def test_exchange_route_rejects_amount_direction_price_and_share_conflicts(
    tmp_path, monkeypatch, changed
):
    service, _ = _service(tmp_path, monkeypatch, body=_body(**changed))
    with pytest.raises(VerifiedDailyMarketDataNotPublishable, match="conflict"):
        service.run(_payload(True), checked_at=NOW)


def test_exchange_never_accepts_fractional_source_difference(tmp_path, monkeypatch):
    service, _ = _service(tmp_path, monkeypatch, body=_body(), tu_amount=123.45677)
    with pytest.raises(VerifiedDailyMarketDataNotPublishable, match="conflict"):
        service.run(_payload(False), checked_at=NOW)


def test_health_reorders_pairs_before_io_but_never_retries_disagreement(
    tmp_path, monkeypatch
):
    service, calls = _service(tmp_path, monkeypatch, body=_body(price=10.01))

    class Health:
        def deprioritized(self, endpoints):
            assert "eastmoney.stock_zh_a_hist" in endpoints
            return {"eastmoney.stock_zh_a_hist"}

        def __call__(self, name, call):
            return call()

    with (
        bind_provider_requests(Health()),
        pytest.raises(VerifiedDailyMarketDataNotPublishable, match="conflict"),
    ):
        service.run(_payload(True), checked_at=NOW)
    assert calls == ["tushare", "bse_official"]


def test_exchange_provider_preflights_entire_batch_and_rejects_active_day():
    provider = BseDailyBarProvider(
        fetch=lambda _: pytest.fail("unexpected provider request"), clock=lambda: NOW
    )
    for other in ("600001", "830001", "921001"):
        with pytest.raises(ValueError):
            provider.fetch_daily_bars(
                DailyBarRequest(
                    (KEY, InstrumentKey(other, InstrumentType.STOCK)), *DAYS
                )
            )
    with pytest.raises(ValueError, match="session_not_closed"):
        provider.fetch_daily_bars(DailyBarRequest((KEY,), DAYS[0], date(2026, 9, 21)))


def _exchange_http(monkeypatch, *, location=None, repeat=False, cookie=True):
    calls = []

    def get(session, url, *, params, headers, timeout, allow_redirects):
        assert allow_redirects is False
        address = requests.Request("GET", url, params=params).prepare().url
        calls.append((session, address))
        response = requests.Response()
        response.url = address
        if len(calls) == 1 or repeat:
            response.status_code = 302
            response.headers["Location"] = location or address
            if cookie:
                response.cookies.set("session", "private-session-value")
        else:
            response.status_code = 200
            response._content = _body().encode()
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    return calls


def test_exchange_session_start_is_metered_once_and_reused_only_within_batch(
    monkeypatch,
):
    calls = _exchange_http(monkeypatch)
    admitted = []

    def budget(endpoint, call):
        admitted.append(endpoint)
        return call()

    keys = (KEY, InstrumentKey("920002", InstrumentType.STOCK))
    provider = BseDailyBarProvider(clock=lambda: NOW)
    with bind_provider_requests(budget):
        batch = provider.fetch_daily_bars(DailyBarRequest(keys, *DAYS))
    assert admitted == ["bse_official.dayKline"] * 3
    assert len(calls) == 3 and calls[0] == calls[1]
    assert calls[2][0] is calls[0][0] and calls[2][1] != calls[0][1]
    assert len(batch.rows) == 4
    assert b"private-session-value" not in batch.raw_payload
    provider.fetch_daily_bars(DailyBarRequest((KEY,), *DAYS))
    assert calls[3][0] is not calls[0][0]


@pytest.mark.parametrize(
    "options, expected",
    [
        ({"location": "https://example.org/"}, 1),
        ({"location": "https://www.bse.cn/other"}, 1),
        ({"cookie": False}, 1),
        ({"repeat": True}, 2),
    ],
)
def test_exchange_rejects_other_destinations_and_redirect_loops(
    monkeypatch, options, expected
):
    calls = _exchange_http(monkeypatch, **options)
    with pytest.raises(DailyBarProviderUnavailableError, match="http_unavailable"):
        BseDailyBarProvider(clock=lambda: NOW).fetch_daily_bars(
            DailyBarRequest((KEY,), *DAYS)
        )
    assert len(calls) == expected


def test_exchange_deferral_between_session_start_and_data_prevents_second_get(
    monkeypatch,
):
    calls = _exchange_http(monkeypatch)

    def budget(endpoint, call):
        if calls:
            raise ProviderRequestDeferred(endpoint, "sdk_minute_limit", NOW)
        return call()

    with (
        bind_provider_requests(budget),
        pytest.raises(DailyBarProviderUnavailableError) as failure,
    ):
        BseDailyBarProvider(clock=lambda: NOW).fetch_daily_bars(
            DailyBarRequest((KEY,), *DAYS)
        )
    assert isinstance(failure.value.__cause__, ProviderRequestDeferred)
    assert len(calls) == 1


def test_transport_groups_keep_all_original_members_and_do_not_mix_bse():
    keys = tuple(
        InstrumentKey(f"{prefix}{i:03}", InstrumentType.STOCK)
        for prefix in ("688", "920", "830", "600")
        for i in range(45)
    )
    for historical in (False, True):
        batches = verified_daily_instrument_batches(keys, historical_range=historical)
        assert {instrument for batch in batches for instrument in batch} == set(keys)
        assert sum(map(len, batches)) == len(keys)
        for batch in batches:
            assert len(batch) <= (40 if historical else 100)
            assert len({key.symbol.startswith(("8", "92")) for key in batch}) == 1
            assert len({key.symbol.startswith("920") for key in batch}) == 1
        native = [batch for batch in batches if batch[0].symbol.startswith("920")]
        assert list(map(len, native)) == ([40, 5] if historical else [20, 20, 5])
    old = verified_daily_instrument_batches(keys, separate_native_bse=False)
    assert sorted(map(len, old)) == [90, 90]


def test_range_exchange_limit_resumes_remaining_symbols_without_repeating_primary(
    tmp_path, monkeypatch
):
    service, calls = _service(tmp_path, monkeypatch, body=_body())
    payload = _payload(True, (KEY, InstrumentKey("920002", InstrumentType.STOCK)))
    objects = ContentAddressedObjectStore(tmp_path / "objects")
    job = SimpleNamespace(
        job_id="local", input_fingerprint="fixed", failure_evidence_ref=None
    )
    checkpoints = []
    retry = NOW + timedelta(minutes=1)

    def limited(endpoint, call):
        if endpoint == "bse_official.dayKline" and "bse_official" in calls:
            raise ProviderRequestDeferred(endpoint, "sdk_minute_limit", retry)
        return call()

    with (
        range_job_progress(objects, job, checkpoints.append),
        bind_provider_requests(limited),
        pytest.raises(VerifiedDailyMarketDataUnavailable) as result,
    ):
        service.run(payload, checked_at=NOW)
    assert result.value.retry_at == retry
    assert result.value.source_resolution.outcome == "unavailable"
    assert calls.count("bse_official") == 1
    job.failure_evidence_ref = checkpoints[-1]
    with range_job_progress(objects, job, checkpoints.append):
        publication = service.run(payload, checked_at=NOW)
    assert calls.count("tushare") == calls.count("bse_official") == 2
    assert publication.source_resolution.selected_pair == ("tushare", "bse_official")
    assert read_daily_bar_dataset(objects, publication.dataset_ref).row_count == 4
