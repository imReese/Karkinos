from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from server.services.strategy_scan.daily_candidate_quote_freeze import (
    DailyCandidateQuoteFreezeService,
)


class _QuoteDb:
    def __init__(self) -> None:
        self.runs: dict[str, dict] = {}
        self.quotes: dict[str, dict] = {}

    def get_quote_fetch_run(self, run_id: str):
        return self.runs.get(run_id)

    def create_quote_fetch_run(self, **payload):
        self.runs[payload["run_id"]] = dict(payload)
        return 1

    def finish_quote_fetch_run(self, *, run_id: str, **payload):
        self.runs[run_id] = {**self.runs[run_id], **payload, "run_id": run_id}
        return self.runs[run_id]

    def get_latest_quote_sync(self, symbol: str, asset_type: str):
        row = self.quotes.get(symbol)
        if row is None or row.get("asset_type") != asset_type:
            return None
        return dict(row)


def _prepared_scan() -> dict:
    return {
        "status": "prepared",
        "decision_date": "2026-08-24",
        "input_fingerprint": "sha256:prepared",
        "signal_selection_fingerprint": "sha256:signals",
        "selected_signals": [
            {"symbol": "600001", "direction": "buy"},
            {"symbol": "000001", "direction": "sell"},
        ],
    }


def test_quote_freeze_refreshes_only_selected_buys_and_reuses_audit() -> None:
    db = _QuoteDb()
    calls: list[str] = []

    async def refresh(_state, symbol, asset_class, *, fetch_run_id):
        calls.append(symbol)
        db.quotes[symbol] = {
            "symbol": symbol,
            "asset_type": asset_class.value,
            "price": 12.34,
            "quote_timestamp": "2026-08-24T09:36:00+08:00",
            "quote_status": "live",
            "provider_name": "fixture",
            "fetch_run_id": fetch_run_id,
        }
        return {
            "symbol": symbol,
            "status": "refreshed",
            "quote_timestamp": "2026-08-24T09:36:00+08:00",
        }

    service = DailyCandidateQuoteFreezeService(
        db=db,
        state=SimpleNamespace(config=SimpleNamespace(data_source="akshare")),
        quote_refresher=refresh,
        clock=lambda: datetime(2026, 8, 24, 9, 36, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    first = asyncio.run(service.run_once(_prepared_scan()))
    second = asyncio.run(service.run_once(_prepared_scan()))

    assert first["status"] == "complete"
    assert first["blockers"] == []
    assert first["symbols"] == ["000001", "600001"]
    assert first["provider_contact_performed"] is True
    assert second["status"] == "complete"
    assert second["reused"] is True
    assert calls == ["000001", "600001"]
    assert db.runs[first["run_id"]]["trigger"] == (
        "daily_candidate_signal_quote_freeze"
    )


def test_quote_freeze_refreshes_sell_candidates_when_scan_blocked() -> None:
    db = _QuoteDb()
    calls: list[str] = []

    async def refresh(_state, symbol, asset_class, *, fetch_run_id):
        calls.append(symbol)
        db.quotes[symbol] = {
            "symbol": symbol,
            "asset_type": asset_class.value,
            "price": 9.98,
            "quote_timestamp": "2026-11-23T09:36:00+08:00",
            "quote_status": "live",
            "provider_name": "fixture",
            "fetch_run_id": fetch_run_id,
        }
        return {
            "symbol": symbol,
            "status": "refreshed",
            "quote_timestamp": "2026-11-23T09:36:00+08:00",
        }

    service = DailyCandidateQuoteFreezeService(
        db=db,
        state=SimpleNamespace(config=SimpleNamespace(data_source="akshare")),
        quote_refresher=refresh,
        clock=lambda: datetime(2026, 11, 23, 9, 36, tzinfo=ZoneInfo("Asia/Shanghai")),
    )

    blocked_prepared = {
        "status": "blocked",
        "decision_date": "2026-11-23",
        "input_fingerprint": "sha256:prepared_blocked",
        "signal_selection_fingerprint": "sha256:signals_blocked",
        "selected_signals": [
            {"symbol": "601985", "direction": "sell"},
            {"symbol": "603659", "direction": "sell"},
        ],
    }

    result = asyncio.run(service.run_once(blocked_prepared))
    assert result["status"] == "complete"
    assert result["blockers"] == []
    assert result["symbols"] == ["601985", "603659"]
    assert calls == ["601985", "603659"]


def test_quote_freeze_returns_not_run_when_scan_blocked_and_no_signals() -> None:
    db = _QuoteDb()
    service = DailyCandidateQuoteFreezeService(
        db=db,
        state=SimpleNamespace(config=SimpleNamespace(data_source="akshare")),
        quote_refresher=lambda *args, **kwargs: None,
    )
    blocked_empty = {
        "status": "blocked",
        "decision_date": "2026-11-23",
        "selected_signals": [],
    }
    result = asyncio.run(service.run_once(blocked_empty))
    assert result["status"] == "not_run"
    assert result["blockers"] == ["prepared_strategy_scan_blocked"]
    assert result["symbols"] == []


def test_quote_freeze_fails_closed_on_wrong_day_quote() -> None:
    db = _QuoteDb()

    async def refresh(_state, symbol, asset_class, *, fetch_run_id):
        db.quotes[symbol] = {
            "symbol": symbol,
            "asset_type": asset_class.value,
            "price": 12.34,
            "quote_timestamp": "2026-08-21T15:00:00+08:00",
            "quote_status": "live",
            "provider_name": "fixture",
            "fetch_run_id": fetch_run_id,
        }
        return {
            "symbol": symbol,
            "status": "refreshed",
            "quote_timestamp": "2026-08-21T15:00:00+08:00",
        }

    service = DailyCandidateQuoteFreezeService(
        db=db,
        state=SimpleNamespace(config=SimpleNamespace(data_source="akshare")),
        quote_refresher=refresh,
    )

    result = asyncio.run(service.run_once(_prepared_scan()))

    assert result["status"] == "blocked"
    assert "selected_quote_date_mismatch:600001" in result["blockers"]
    assert "selected_quote_fetch_run_not_successful" in result["blockers"]


def test_active_action_blockers_preserves_quote_freeze_for_sell_candidates() -> None:
    from server.services.strategy_scan.universe.evaluation import active_action_blockers

    sell_signals = [{"symbol": "601985", "direction": "sell"}]
    buy_signals = [{"symbol": "600001", "direction": "buy"}]

    # 1. Quote freeze for the exact sell symbol must NOT be swallowed
    symbol_blocker = "daily_candidate_quote_freeze:selected_quote_run_mismatch:601985"
    assert active_action_blockers([symbol_blocker], sell_signals) == [symbol_blocker]

    # 2. Quote freeze for a different symbol is ignored
    other_blocker = "daily_candidate_quote_freeze:selected_quote_run_mismatch:600001"
    assert active_action_blockers([other_blocker], sell_signals) == []

    # 3. General quote freeze failure blocks sell candidates
    general_blocker = (
        "daily_candidate_quote_freeze:selected_quote_fetch_run_not_successful"
    )
    assert active_action_blockers([general_blocker], sell_signals) == [general_blocker]

    # 4. Buy-only blockers do NOT block sell candidates
    buy_only_blockers = [
        "market:full_market_evidence_incomplete",
        "market:full_market_eligible_stock_pool_too_small",
        "insufficient_cash_for_one_lot",
    ]
    assert active_action_blockers(buy_only_blockers, sell_signals) == []
    for selection in (buy_signals, sell_signals + buy_signals, []):
        assert active_action_blockers(buy_only_blockers, selection) == buy_only_blockers

    # 5. Buy candidates also respect symbol-specific quote freeze
    assert active_action_blockers([other_blocker], buy_signals) == [other_blocker]
    assert active_action_blockers([symbol_blocker], buy_signals) == []


def test_failed_quote_capture_is_terminal_and_new_scope_is_independent(tmp_path):
    from server.db import AppDatabase

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    calls = []

    async def timeout(_state, symbol, asset_class, *, fetch_run_id):
        calls.append(fetch_run_id)
        raise TimeoutError

    freezer = DailyCandidateQuoteFreezeService(
        db=db,
        state=SimpleNamespace(config=SimpleNamespace(data_source="akshare")),
        quote_refresher=timeout,
    )
    first = asyncio.run(freezer.run_once(_prepared_scan()))
    prior = db.get_quote_fetch_run(first["run_id"])
    repeated = asyncio.run(freezer.run_once(_prepared_scan()))
    assert repeated["status"] == first["status"] == "blocked"
    assert calls == [first["run_id"]] * 2
    assert prior == db.get_quote_fetch_run(first["run_id"])
    separate = asyncio.run(
        freezer.run_once(_prepared_scan(), capture_scope="supplement")
    )
    assert separate["run_id"] != first["run_id"]
    assert len(calls) == 4
