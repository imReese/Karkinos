"""Receipt-bound, read-only observations for frozen candidate reports."""

from __future__ import annotations

import asyncio
import copy
import json
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pandas as pd
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from analytics.dataset_snapshot import build_backtest_dataset_snapshot
from core.types import AssetClass, Symbol
from data.handler import DataHandler
from data.market_daily_store import verify_market_daily_receipt_on_connection
from data.research_market_data import (
    load_research_market_frames,
    research_market_binding,
)
from data.store import DataStore
from server.contracts.content_identity import content_fingerprint
from server.routes import decision as decision_routes
from server.services.decision import daily_decision_report
from server.services.strategy_scan.daily_candidate_outcomes import (
    evaluate_daily_candidate_outcomes,
)


class _DB:
    def __init__(self, path: Path) -> None:
        self.path = path

    def get_market_calendar_snapshot_sync(
        self, *, exchange: str, year: int
    ) -> dict[str, Any]:
        assert exchange == "SSE"
        day = date(year, 1, 1)
        days = []
        while day.year == year:
            days.append({"date": day.isoformat(), "is_trading_day": day.weekday() < 5})
            day += timedelta(days=1)
        return {
            "exchange": exchange,
            "year": year,
            "days_json": json.dumps(days),
            "trading_day_count": sum(item["is_trading_day"] for item in days),
            "closed_day_count": sum(not item["is_trading_day"] for item in days),
            "source_fingerprint": "a" * 64,
            "verification_source_fingerprint": "a" * 64,
            "official_source_fingerprint": "b" * 64,
            "official_source_url": "https://example.test/calendar",
            "official_verified_at": f"{year}-01-01T00:00:00+08:00",
            "official_verified_by": "fixture",
            "official_verification_status": "verified",
        }


def _bar(day: str, *, open_price: float, close: float) -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "symbol": "600869",
                "timestamp": datetime.fromisoformat(day + "T15:00:00"),
                "open": open_price,
                "high": max(open_price, close),
                "low": min(open_price, close),
                "close": close,
                "volume": 1000,
                "amount": 10000,
            }
        ]
    )


def _formal_report(anchor_receipt: dict[str, Any]) -> dict[str, Any]:
    return {
        "report_date": "2026-09-23",
        "candidates": [
            {
                "kind": "formal_signal",
                "decision_date": "2026-09-23",
                "frozen_market_date": "2026-09-22",
                "symbol": "600869",
                "direction": "buy",
                "scan_run_id": "scan:one",
                "source_ref": "scan:one:signal:41",
                "frozen_price": 9.5,
                "report_authoritative": True,
            }
        ],
        "blocked_signals": [],
        "research_previews": [],
        "scans": [
            {
                "run_id": "scan:one",
                "status": "completed",
                "integrity_valid": True,
                "market_date": "2026-09-22",
                "receipt_fingerprints": [anchor_receipt["receipt_fingerprint"]],
            }
        ],
    }


def _store(tmp_path: Path) -> tuple[_DB, DataStore, dict[str, Any]]:
    app_path = tmp_path / "app.db"
    sqlite3.connect(app_path).close()
    store = DataStore(tmp_path)
    anchor = store.ingest_market_daily_batch(
        trade_date="2026-09-22",
        provider_name="tushare",
        bars=_bar("2026-09-22", open_price=9, close=9.5),
    )
    return _DB(app_path), store, anchor


def test_formal_candidate_uses_next_session_open_and_same_source_receipts(
    tmp_path: Path,
) -> None:
    db, store, anchor = _store(tmp_path)
    entry = store.ingest_market_daily_batch(
        trade_date="2026-09-24",
        provider_name="tushare",
        bars=_bar("2026-09-24", open_price=10, close=11),
    )

    result = evaluate_daily_candidate_outcomes(
        db, _formal_report(anchor), as_of=date(2026, 9, 24)
    )

    candidate = result["items"][0]
    first = candidate["horizons"]["T+1"]
    assert candidate["anchor"]["receipt_fingerprint"] == anchor["receipt_fingerprint"]
    assert first["status"] == "observed"
    assert first["price_move_pct"] == 10
    assert first["entry_receipt_fingerprint"] == entry["receipt_fingerprint"]
    assert first["horizon_receipt_fingerprint"] == entry["receipt_fingerprint"]
    assert first["available_at_verified"] is False
    assert candidate["horizons"]["T+5"]["status"] == "pending"
    assert result["formal_authoritative_directional_hits"]["T+1"] == {
        "observed_count": 1,
        "directional_hit_count": 1,
        "directional_hit_rate": 1.0,
    }
    assert result["provider_contacted"] is False
    assert result["authorizes_execution"] is False

    before_next_session = evaluate_daily_candidate_outcomes(
        db, _formal_report(anchor), as_of=date(2026, 9, 23)
    )["items"][0]["horizons"]["T+1"]
    assert before_next_session == {
        "status": "pending",
        "reason_code": "horizon_session_not_reached",
        "session_date": "2026-09-24",
    }


def test_other_provider_or_revised_anchor_cannot_fill_observation(
    tmp_path: Path,
) -> None:
    db, store, anchor = _store(tmp_path)
    store.ingest_market_daily_batch(
        trade_date="2026-09-24",
        provider_name="other",
        bars=_bar("2026-09-24", open_price=10, close=11),
    )
    report = _formal_report(anchor)
    first = evaluate_daily_candidate_outcomes(db, report, as_of=date(2026, 9, 24))[
        "items"
    ][0]["horizons"]["T+1"]
    assert first == {"status": "unavailable", "reason_code": "horizon_receipt_missing"}

    with sqlite3.connect(tmp_path / "meta.db") as conn:
        conn.execute(
            "UPDATE market_bars SET close=99 "
            "WHERE symbol='600869' AND substr(timestamp,1,10)='2026-09-22'"
        )
    candidate = evaluate_daily_candidate_outcomes(db, report, as_of=date(2026, 9, 24))[
        "items"
    ][0]
    assert candidate["anchor_status"] == "unavailable"
    assert candidate["reason_code"] == "daily_receipt_unverified"


def test_verified_legacy_receipt_without_price_basis_is_not_used_as_anchor(
    tmp_path: Path,
) -> None:
    db, _, anchor = _store(tmp_path)
    legacy = dict(anchor)
    legacy["schema_version"] = "karkinos.market_daily_ingestion_receipt.v2"
    legacy["storage_authority"] = "sqlite_market_bars_v2:stock"
    legacy.pop("units", None)
    legacy.pop("price_basis", None)
    legacy.pop("receipt_fingerprint")
    legacy["receipt_fingerprint"] = "sha256:" + content_fingerprint(legacy)
    with sqlite3.connect(tmp_path / "meta.db") as conn:
        conn.execute(
            "UPDATE market_daily_ingestion_receipts SET receipt_json=? "
            "WHERE trade_date='2026-09-22' AND provider_name='tushare'",
            (json.dumps(legacy),),
        )
        assert verify_market_daily_receipt_on_connection(conn, legacy)

    candidate = evaluate_daily_candidate_outcomes(
        db, _formal_report(legacy), as_of=date(2026, 9, 24)
    )["items"][0]

    assert candidate["anchor_status"] == "unavailable"
    assert candidate["reason_code"] == "historical_price_basis_unverified"


def test_blocked_signal_can_be_observed_without_affecting_formal_hit_rate(
    tmp_path: Path,
) -> None:
    db, store, anchor = _store(tmp_path)
    store.ingest_market_daily_batch(
        trade_date="2026-09-24",
        provider_name="tushare",
        bars=_bar("2026-09-24", open_price=10, close=11),
    )
    report = _formal_report(anchor)
    report["blocked_signals"] = [
        {
            "kind": "account_blocked_signal",
            "decision_date": "2026-09-23",
            "frozen_market_date": "2026-09-22",
            "symbol": "600869",
            "scan_run_id": "scan:one",
            "source_ref": "scan:one:raw_signal:0",
            "frozen_price": 9.5,
            "source_bound": True,
            "report_authoritative": False,
        }
    ]

    result = evaluate_daily_candidate_outcomes(db, report, as_of=date(2026, 9, 24))

    assert result["items"][1]["horizons"]["T+1"]["status"] == "observed"
    assert result["formal_authoritative_directional_hits"]["T+1"]["observed_count"] == 1


def test_research_preview_without_source_bound_snapshot_stays_unavailable(
    tmp_path: Path,
) -> None:
    db, _, _ = _store(tmp_path)
    operation = {
        "kind": "research_preview",
        "market_date": "2026-09-22",
        "signal_date": "2026-09-22",
        "symbol": "600869",
        "operation": "buy_candidate",
        "source_ref": "selection:one:operation:0",
        "selection_id": "selection:one",
        "run_id": "research:one",
        "dataset_snapshot_id": "sha256:" + "a" * 64,
        "formula_fingerprint": "sha256:" + "b" * 64,
    }
    source_preview = {
        "operations": [
            {
                "symbol": "600869",
                "operation": "buy_candidate",
                "signal_date": "2026-09-22",
            }
        ]
    }
    with sqlite3.connect(db.path) as conn:
        conn.execute(
            "CREATE TABLE backtest_results (id INTEGER PRIMARY KEY, metrics_json TEXT)"
        )
        conn.execute(
            "CREATE TABLE ai_shadow_research_candidates "
            "(run_id TEXT, candidate_id TEXT, candidate_result_id INTEGER, "
            "comparison_json TEXT)"
        )
        conn.execute(
            "INSERT INTO backtest_results VALUES (?, ?)",
            (
                7,
                json.dumps(
                    {
                        "dataset_snapshot": {
                            "snapshot_id": operation["dataset_snapshot_id"]
                        },
                        "normalized_research_operation_preview": source_preview,
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO ai_shadow_research_candidates VALUES (?, ?, ?, ?)",
            (
                "research:one",
                "candidate:one",
                7,
                json.dumps({"normalized_research_operation_preview": source_preview}),
            ),
        )
    report = {
        "report_date": "2026-09-22",
        "candidates": [],
        "blocked_signals": [],
        "scans": [],
        "research_previews": [
            {
                "run_id": "research:one",
                "selection_id": "selection:one",
                "status": "no_selection",
                "research_winner_candidate_id": "candidate:one",
                "dataset_snapshot_id": operation["dataset_snapshot_id"],
                "formula_fingerprint": operation["formula_fingerprint"],
                "operations": [operation],
            }
        ],
    }

    result = evaluate_daily_candidate_outcomes(db, report, as_of=date(2026, 9, 24))

    assert result["items"][0]["reason_code"] == "research_snapshot_source_unbound"


def _source_bound_research_report(
    tmp_path: Path, *, operation_type: str = "buy_candidate"
) -> tuple[_DB, DataStore, dict[str, Any], dict[str, Any], dict[str, Any]]:
    db, store, anchor = _store(tmp_path)
    prior = store.ingest_market_daily_batch(
        trade_date="2026-09-21",
        provider_name="tushare",
        bars=_bar("2026-09-21", open_price=9, close=9),
    )
    entry = store.ingest_market_daily_batch(
        trade_date="2026-09-23",
        provider_name="tushare",
        bars=_bar("2026-09-23", open_price=10, close=11),
    )
    binding = research_market_binding([prior, anchor])
    frames = load_research_market_frames(
        tmp_path,
        binding=binding,
        symbols=["600869"],
        start_date="2026-09-21",
        end_date="2026-09-22",
    )
    snapshot = build_backtest_dataset_snapshot(
        start_date="2026-09-21",
        end_date="2026-09-22",
        configured_source=None,
        data_handlers={
            Symbol("600869"): DataHandler(
                frames["600869"],
                Symbol("600869"),
                asset_class=AssetClass.STOCK,
            )
        },
        store=store,
        source_names=[],
        market_data_binding=binding,
    )
    operation = {
        "kind": "research_preview",
        "market_date": "2026-09-22",
        "signal_date": "2026-09-22",
        "symbol": "600869",
        "operation": operation_type,
        "source_ref": "selection:one:operation:0",
        "selection_id": "selection:one",
        "run_id": "research:one",
        "dataset_snapshot_id": snapshot["snapshot_id"],
        "formula_fingerprint": "sha256:" + "b" * 64,
        "research_only": True,
        "report_authoritative": False,
    }
    source_preview = {
        "operations": [
            {
                "symbol": "600869",
                "operation": operation_type,
                "signal_date": "2026-09-22",
            }
        ]
    }
    with sqlite3.connect(db.path) as conn:
        conn.execute(
            "CREATE TABLE backtest_results (id INTEGER PRIMARY KEY, metrics_json TEXT)"
        )
        conn.execute(
            "CREATE TABLE ai_shadow_research_candidates "
            "(run_id TEXT, candidate_id TEXT, candidate_result_id INTEGER, "
            "comparison_json TEXT)"
        )
        conn.execute(
            "INSERT INTO backtest_results VALUES (?, ?)",
            (
                7,
                json.dumps(
                    {
                        "dataset_snapshot": snapshot,
                        "normalized_research_operation_preview": source_preview,
                    }
                ),
            ),
        )
        conn.execute(
            "INSERT INTO ai_shadow_research_candidates VALUES (?, ?, ?, ?)",
            (
                "research:one",
                "candidate:one",
                7,
                json.dumps({"normalized_research_operation_preview": source_preview}),
            ),
        )
    report = {
        "report_date": "2026-09-22",
        "candidates": [],
        "blocked_signals": [],
        "scans": [],
        "research_previews": [
            {
                "run_id": "research:one",
                "selection_id": "selection:one",
                "status": "no_selection",
                "normalized_research_status": "best_available_for_further_research",
                "research_winner_candidate_id": "candidate:one",
                "dataset_snapshot_id": snapshot["snapshot_id"],
                "formula_fingerprint": operation["formula_fingerprint"],
                "operations": [operation],
            }
        ],
    }
    return db, store, report, snapshot, entry


def test_source_bound_research_snapshot_can_observe_price_move(
    tmp_path: Path,
) -> None:
    db, _, report, snapshot, entry = _source_bound_research_report(tmp_path)

    result = evaluate_daily_candidate_outcomes(db, report, as_of=date(2026, 9, 24))

    candidate = result["items"][0]
    assert candidate["anchor"]["dataset_snapshot_id"] == snapshot["snapshot_id"]
    assert candidate["horizons"]["T+1"]["price_move_pct"] == 10
    assert (
        candidate["horizons"]["T+1"]["entry_receipt_fingerprint"]
        == entry["receipt_fingerprint"]
    )
    assert result["research_preview_buy_candidate_directional_hits"]["T+1"] == {
        "observed_count": 1,
        "directional_hit_count": 1,
        "directional_hit_rate": 1.0,
    }
    assert (
        result["research_preview_buy_candidate_directional_hits"]["T+5"][
            "observed_count"
        ]
        == 0
    )
    assert result["formal_authoritative_directional_hits"]["T+1"]["observed_count"] == 0

    without_recommendation = copy.deepcopy(report)
    without_recommendation["research_previews"][0]["normalized_research_status"] = (
        "no_recommendation"
    )
    no_prediction = evaluate_daily_candidate_outcomes(
        db, without_recommendation, as_of=date(2026, 9, 24)
    )
    assert no_prediction["items"][0]["horizons"]["T+1"]["status"] == "observed"
    assert (
        no_prediction["research_preview_buy_candidate_directional_hits"]["T+1"][
            "observed_count"
        ]
        == 0
    )


def test_research_directional_hits_require_mature_verified_horizon_receipts(
    tmp_path: Path,
) -> None:
    db, store, report, _, _ = _source_bound_research_report(tmp_path)

    before_entry = evaluate_daily_candidate_outcomes(
        db, report, as_of=date(2026, 9, 22)
    )
    assert before_entry["items"][0]["horizons"]["T+1"]["status"] == "pending"
    assert before_entry["research_preview_buy_candidate_directional_hits"]["T+1"] == {
        "observed_count": 0,
        "directional_hit_count": 0,
        "directional_hit_rate": None,
    }

    missing_fifth = evaluate_daily_candidate_outcomes(
        db, report, as_of=date(2026, 9, 29)
    )
    assert missing_fifth["items"][0]["horizons"]["T+5"] == {
        "status": "unavailable",
        "reason_code": "horizon_receipt_missing",
    }
    assert (
        missing_fifth["research_preview_buy_candidate_directional_hits"]["T+5"][
            "observed_count"
        ]
        == 0
    )
    assert missing_fifth["items"][0]["horizons"]["T+20"]["status"] == "pending"

    fifth = store.ingest_market_daily_batch(
        trade_date="2026-09-29",
        provider_name="tushare",
        bars=_bar("2026-09-29", open_price=9, close=9),
    )
    twentieth = store.ingest_market_daily_batch(
        trade_date="2026-10-20",
        provider_name="tushare",
        bars=_bar("2026-10-20", open_price=12, close=12),
    )
    mature = evaluate_daily_candidate_outcomes(db, report, as_of=date(2026, 10, 20))
    hits = mature["research_preview_buy_candidate_directional_hits"]
    assert hits == {
        "T+1": {
            "observed_count": 1,
            "directional_hit_count": 1,
            "directional_hit_rate": 1.0,
        },
        "T+5": {
            "observed_count": 1,
            "directional_hit_count": 0,
            "directional_hit_rate": 0.0,
        },
        "T+20": {
            "observed_count": 1,
            "directional_hit_count": 1,
            "directional_hit_rate": 1.0,
        },
    }
    assert (
        mature["items"][0]["horizons"]["T+5"]["horizon_receipt_fingerprint"]
        == (fifth["receipt_fingerprint"])
    )
    assert (
        mature["items"][0]["horizons"]["T+20"]["horizon_receipt_fingerprint"]
        == twentieth["receipt_fingerprint"]
    )
    assert mature["read_only"] is True
    assert mature["authorizes_execution"] is False


def test_research_exit_preview_does_not_count_as_buy_direction(
    tmp_path: Path,
) -> None:
    db, _, report, _, _ = _source_bound_research_report(
        tmp_path, operation_type="exit_if_held_candidate"
    )

    result = evaluate_daily_candidate_outcomes(db, report, as_of=date(2026, 9, 24))

    assert result["items"][0]["horizons"]["T+1"]["status"] == "observed"
    assert result["research_preview_buy_candidate_directional_hits"]["T+1"] == {
        "observed_count": 0,
        "directional_hit_count": 0,
        "directional_hit_rate": None,
    }


def test_daily_report_http_exposes_research_feedback_without_authority(
    tmp_path: Path, monkeypatch
) -> None:
    db, _, report, snapshot, _ = _source_bound_research_report(tmp_path)
    monkeypatch.setattr(
        "server.dependencies.get_app_state", lambda: SimpleNamespace(db=db)
    )

    def read_report(_db, _date, *, blocked_limit, blocked_offset):
        assert (blocked_limit, blocked_offset) == (None, 0)
        return report

    monkeypatch.setattr(daily_decision_report, "get_daily_decision_report", read_report)
    app = FastAPI()
    app.include_router(decision_routes.create_router())

    with TestClient(app) as client:
        response = client.get("/api/decision/daily-reports/2026-09-22")

    assert response.status_code == 200
    payload = response.json()
    assert payload["research_previews"][0]["run_id"] == "research:one"
    assert payload["research_previews"][0]["research_winner_candidate_id"] == (
        "candidate:one"
    )
    outcomes = payload["candidate_outcomes"]
    assert outcomes["items"][0]["source_ref"] == "selection:one:operation:0"
    assert (
        outcomes["items"][0]["anchor"]["dataset_snapshot_id"]
        == (snapshot["snapshot_id"])
    )
    assert outcomes["research_preview_buy_candidate_directional_hits"]["T+1"] == {
        "observed_count": 1,
        "directional_hit_count": 1,
        "directional_hit_rate": 1.0,
    }
    assert (
        outcomes["formal_authoritative_directional_hits"]["T+1"]["observed_count"] == 0
    )
    assert outcomes["items"][0]["price_move_is_execution_pnl"] is False
    assert outcomes["provider_contacted"] is False
    assert outcomes["authorizes_execution"] is False


def test_daily_report_detail_route_attaches_outcomes(
    tmp_path: Path, monkeypatch
) -> None:
    db, store, anchor = _store(tmp_path)
    store.ingest_market_daily_batch(
        trade_date="2026-09-24",
        provider_name="tushare",
        bars=_bar("2026-09-24", open_price=10, close=11),
    )
    monkeypatch.setattr(
        "server.dependencies.get_app_state", lambda: SimpleNamespace(db=db)
    )

    def read_report(_db, _date, *, blocked_limit, blocked_offset):
        assert (blocked_limit, blocked_offset) == (25, 50)
        return _formal_report(anchor)

    monkeypatch.setattr(daily_decision_report, "get_daily_decision_report", read_report)
    endpoint = next(
        route.endpoint
        for route in decision_routes.create_router().routes
        if isinstance(route, APIRoute)
        and route.path == "/api/decision/daily-reports/{report_date}"
    )

    result = asyncio.run(endpoint("2026-09-23", blocked_limit=25, blocked_offset=50))

    assert result["report_date"] == "2026-09-23"
    assert (
        result["candidate_outcomes"]["schema_version"]
        == "karkinos.decision.candidate_outcomes.v1"
    )
    assert result["candidate_outcomes"]["items"][0]["source_ref"] == (
        "scan:one:signal:41"
    )


def test_blocked_scan_has_separate_observations_with_costs_but_no_formal_hits(tmp_path):
    db, store, anchor = _store(tmp_path)
    day = "2026-09-23"
    for stamp, price in [(day, 10.25), ("2026-09-24", 11)]:
        store.ingest_market_daily_batch(
            trade_date=stamp,
            provider_name="tushare",
            bars=pd.concat(
                [
                    _bar(stamp, open_price=10, close=price),
                    _bar(stamp, open_price=10, close=9).assign(symbol="600870"),
                ],
                ignore_index=True,
            ),
        )
    report = _formal_report(anchor)
    report["scans"][0].update(
        status="blocked", action_count=0, valuation_snapshot_id="book"
    )
    report["candidates"][0].update(report_authoritative=False, action_id=None)
    timestamp = day + "T09:36:00+08:00"
    meta = {
        "valuation_snapshot_id": "book",
        "decision_date": day,
        "run_id": "freeze",
        "symbols": ["600869"],
        "raw_results": [
            {
                "symbol": "600869",
                "asset_class": "stock",
                "status": "refreshed",
                "quote_timestamp": timestamp,
            }
        ],
    }
    from server.persistence.financial_facts_quote_ingestion_uow import (
        quote_completion_fingerprint,
    )

    meta["quote_publication_completion_fingerprint"] = quote_completion_fingerprint(
        finished_at=day + "T09:36:05+08:00",
        status="success",
        success_count=1,
        failure_count=0,
        cache_hit_count=0,
        error_message=None,
        metadata={k: v for k, v in meta.items() if k != "valuation_snapshot_id"},
    )
    with sqlite3.connect(db.path) as conn:
        conn.executescript("""
        CREATE TABLE quote_fetch_runs(run_id,trigger,status,failure_count,started_at,finished_at,metadata_json,success_count,cache_hit_count,error_message);
        CREATE TABLE quote_snapshots(fetch_run_id,symbol,asset_class,price,timestamp,provider_name,quote_status);
        """)
        conn.execute(
            "INSERT INTO quote_fetch_runs VALUES ('freeze','daily_candidate_signal_quote_freeze','success',0,?,?,?,1,0,NULL)",
            (timestamp, day + "T09:36:05+08:00", json.dumps(meta)),
        )
        conn.execute(
            "INSERT INTO quote_snapshots VALUES ('freeze','600869','stock',10,?,'fixture','live')",
            (timestamp,),
        )
        conn.execute(
            "INSERT INTO quote_snapshots VALUES ('other','600869','stock',99,?,'fixture','live')",
            (timestamp,),
        )

    def evaluate():
        return evaluate_daily_candidate_outcomes(
            db, report, as_of=date(2026, 9, 24), config=SimpleNamespace()
        )

    result = evaluate()
    row = result["items"][0]
    assert row["observation_group"] == "diagnostic"
    assert row["decision_quote"]["close_move_pct"] == 2.5
    assert result["formal_authoritative_directional_hits"]["T+1"]["observed_count"] == 0
    horizon = row["horizons"]["T+1"]
    assert horizon["matched_market"]["matched_count"] == 2
    assert round(horizon["excess_pct_points"], 5) == 10
    assert horizon["close_drawdown_pct"] == 0
    assert round(horizon["from_decision_close_pct"], 2) == 7.32
    assert horizon["from_quote_pct"] == 10
    assert horizon["quote_cost_scenario"]["quantity_basis"] == "one_lot"
    assert 8 < horizon["quote_cost_scenario"]["net_move_pct"] < 10
    with sqlite3.connect(db.path) as conn:
        conn.execute(
            "UPDATE quote_snapshots SET quote_status='stale' WHERE fetch_run_id='freeze'"
        )
    stale = evaluate()["items"][0]
    assert "decision_quote" not in stale
    assert "quote_cost_scenario" not in stale["horizons"]["T+1"]
    report["candidates"][0]["report_authoritative"] = True
    assert evaluate()["items"][0]["anchor_status"] == "unavailable"


def test_limit_close_comparison_uses_ticket_cash_and_requires_every_formal_close(
    tmp_path, monkeypatch
):
    from decimal import Decimal

    db, store, anchor = _store(tmp_path)
    report = _formal_report(anchor)
    report["authoritative_candidate_count"] = 1
    report["scans"][0]["valuation_snapshot_id"] = "snapshot"
    quote = {"price": "10"}
    monkeypatch.setattr(
        "server.services.strategy_scan.outcomes.read_frozen_stock_quotes",
        lambda *_: {"600869": quote},
    )
    candidate = report["candidates"][0]
    plan = {"limit_price": "10", "quantity": 100, "net_cash_impact": "-1005.01"}
    candidate["account_review"] = {
        "plan": plan,
        "actual": {"status": "no_linked_record"},
    }

    def evaluate():
        return evaluate_daily_candidate_outcomes(db, report, as_of=date(2026, 9, 23))

    assert evaluate()["limit_close_difference"] is None
    store.ingest_market_daily_batch(
        trade_date="2026-09-23",
        provider_name="tushare",
        bars=_bar("2026-09-23", open_price=10, close=10.25),
    )
    result = evaluate()
    assert Decimal(result["limit_close_difference"]) == Decimal("19.99")
    assert result["items"][0]["price_move_is_execution_pnl"] is False
    # A missing next-year calendar affects forward horizons, not today's mark.
    with monkeypatch.context() as patch:
        patch.setattr(
            "server.services.strategy_scan.outcomes._verified_sessions",
            lambda *_: {"sessions": [], "refs": [], "error": None},
        )
        closed = evaluate()
        assert closed["limit_close_difference"] == result["limit_close_difference"]
        assert closed["items"][0]["horizons"]["T+1"]["status"] == "unavailable"
    candidate["direction"] = "sell"
    plan["net_cash_impact"] = "994.49"
    assert Decimal(evaluate()["limit_close_difference"]) == Decimal("-30.51")
    report["authoritative_candidate_count"] = 2
    assert evaluate()["limit_close_difference"] is None
    report["authoritative_candidate_count"] = 1
    quote["price"] = "9.99"
    assert evaluate()["limit_close_difference"] is None
    quote["timestamp"] = "2026-09-23T09:36:03+08:00"
    plan["quote_timestamp"] = "2026-09-23T09:36:27+08:00"
    assert evaluate()["limit_close_difference"] is None
    plan["poll_run_id"] = "verified-later-poll"
    assert Decimal(evaluate()["limit_close_difference"]) == Decimal("-30.51")
    plan["quote_timestamp"] = quote["timestamp"]
    assert evaluate()["limit_close_difference"] is None
    plan["quote_timestamp"] = "invalid"
    assert evaluate()["limit_close_difference"] is None
    quote["price"] = "10"
    candidate["report_authoritative"] = False
    assert "limit_close_difference" not in evaluate()["items"][0]


def test_manual_ranking_replay_uses_shared_cash_and_never_infers_missing_exit():
    from decimal import Decimal

    from server.services.strategy_scan import ranking_review

    def _measure(rows, *, first, last, **kwargs):
        entry = ranking_review.ranking_entry(rows, first=first, **kwargs)
        return ranking_review._measure(rows, entry=entry, last=last, **kwargs)

    class Receipts:
        def bar(self, day, *, symbol, provider):
            if symbol == "600002":
                return None, "missing"
            return {"open": "10", "close": "11"}, None

    entries = [{"symbol": "600001", "allocation_quantity": 100}]
    args = dict(
        first=date(2026, 9, 23),
        last=date(2026, 9, 30),
        as_of=date(2026, 9, 30),
        receipts=Receipts(),
        provider="fixture",
        config=SimpleNamespace(),
        available=Decimal(2000),
    )
    assert 4 < _measure(entries, **args)["net_pct"] < 5
    # The entry is known before either exit, even without next year's calendar.
    before_exit = dict(args, available=Decimal("1000"), as_of=args["first"])
    for last in (None, args["last"]):
        result = _measure(entries, **{**before_exit, "last": last})
        assert result["reason_code"] == "ranking_entry_over_budget"
        assert Decimal(result["shortfall"]) > 0 and "net_pct" not in result
    assert _measure(entries, **{**before_exit, "as_of": date(2026, 9, 22)}) == {
        "status": "pending"
    }
    assert (
        _measure(entries, **dict(args, last=None))["reason_code"]
        == "verified_horizon_calendar_missing"
    )
    assert (
        _measure(entries, **dict(args, available=Decimal(1000)))["status"]
        == "unavailable"
    )
    assert (
        _measure(entries, **dict(args, as_of=date(2026, 9, 29)))["status"] == "pending"
    )
    assert (
        _measure([*entries, {"symbol": "600002", "allocation_quantity": 100}], **args)[
            "status"
        ]
        == "unavailable"
    )


def test_paired_ranking_uses_only_bound_history_and_the_same_last_slot(monkeypatch):
    from decimal import Decimal

    from server.services.strategy_scan import ranking_review as review

    day = date(2026, 8, 24)
    days = [stamp.date() for stamp in pd.bdate_range(end="2026-08-21", periods=21)]
    sessions = [
        stamp.date() for stamp in pd.bdate_range(start="2026-08-25", periods=20)
    ]
    candidates = [
        {
            "direction": "buy",
            "symbol": symbol,
            "strategy_id": "fixture",
            "target_weight": 0.25,
            "frozen_close": 10,
            "ranking_liquidity": rank,
        }
        for symbol, rank in (("600001", 100), ("600002", 50))
    ]
    source = {
        "raw_signals": candidates,
        "market_date": days[-1].isoformat(),
        "receipt_fingerprints": ["history"],
        "portfolio_binding": {
            "valuation_snapshot_id": "book",
            "ledger_fingerprint": "ledger",
            "available_cash": 7000,
            "bound_equity": 10000,
            "board_buy_permissions_fingerprint": None,
            "cash_buffer_ratio": "0.03",
        },
    }
    source["output_fingerprint"] = "sha256:" + content_fingerprint(source)
    scan = {
        "run_id": "scan",
        "status": "blocked",
        "integrity_valid": True,
        "output_fingerprint": source["output_fingerprint"],
    }
    db = SimpleNamespace(
        get_automation_run_sync=lambda _: {"payload_json": json.dumps(source)},
        get_valuation_snapshot_sync=lambda _: {"ledger_fingerprint": "ledger"},
    )
    monkeypatch.setattr(review, "valuation_snapshot_from_row", lambda item: item)
    monkeypatch.setattr(
        review,
        "portfolio_stock_valuation_from_snapshot",
        lambda *_a, **_kw: {
            "cash": Decimal(7000),
            "evaluation_equity": Decimal(10000),
            "stock_position_market_values": {
                s: Decimal(1000) for s in ["600011", "600012", "600013"]
            },
            "stock_symbols": ["600011", "600012", "600013"],
        },
    )
    monkeypatch.setattr(
        review,
        "verified_trading_dates",
        lambda *_a, **_kw: [d.isoformat() for d in days],
    )

    class Receipts:
        fingerprint = "history"

        def anchor(self, *_a, **_kw):
            return {"provider": "fixture"}, None

        def bar(self, stamp, *, symbol, provider):
            assert provider == "fixture"
            if stamp in days:
                sign = 1 if symbol == "600001" else -1
                return {
                    "close": str(10 + sign * (20 - days.index(stamp)) / 10),
                    "receipt_fingerprint": self.fingerprint,
                }, None
            assert stamp in (sessions[0], sessions[4])
            return {"open": "10", "close": "9" if symbol == "600001" else "11"}, None

    reader = Receipts()

    def replay():
        return review.compare_rankings(
            db,
            SimpleNamespace(),
            scan,
            report_day=day,
            receipts=reader,
            sessions=sessions,
            as_of=sessions[4],
        )

    result = replay()
    assert result["research_only"] and not result["authorizes_execution"]
    assert (
        result["liquidity"]["entry_count"]
        == result["risk_adjusted_momentum"]["entry_count"]
        == 1
    )
    assert (
        result["liquidity"]["T+5"]["net_pct"]
        < 0
        < result["risk_adjusted_momentum"]["T+5"]["net_pct"]
    )
    assert result["liquidity"]["T+20"] == {"status": "pending"}
    assert result["targets"]["T+5"] == sessions[4].isoformat()
    assert result["held_slots"] == 3 and result["total_slots"] == 4
    assert result["liquidity"]["entries"][0]["symbol"] == "600001"
    assert result["risk_adjusted_momentum"]["entries"][0]["symbol"] != "600001"
    assert [s["extra_cash"] for s in result["funding_scenarios"]] == [1000, 3000]
    assert all(len(s["entries"]) <= 1 for s in result["funding_scenarios"])
    assert result["liquidity"]["max_entry_correlation"] is None
    scan["buy_screening"] = {"status": "incomplete"}
    assert replay() is None
    del scan["buy_screening"]
    reader.fingerprint = "revised"
    assert replay() is None


def test_ticket_close_retries_until_verified_then_keeps_snapshot_after_restart(
    tmp_path, monkeypatch
):
    import pytest

    from server.db import AppDatabase
    from server.services.decision.daily_decision_evidence_automation import (
        run_daily_decision_evidence_automation_loop,
    )
    from server.services.decision.daily_decision_evidence_identity import (
        daily_candidate_input_fingerprint,
        daily_candidate_record_fingerprint,
        manual_ticket_candidate_fingerprint,
    )
    from server.services.decision.daily_ticket_review import add_ticket_observations
    from server.services.decision.recommendation_scorecard import (
        recommendation_scorecard,
    )
    from tests.server.test_daily_decision_report import _attempt, _evidence, _scan

    db = AppDatabase(tmp_path / "app.db")
    db.init_sync()
    store = DataStore(tmp_path)
    monkeypatch.setattr(
        db,
        "get_market_calendar_snapshot_sync",
        _DB(db.path).get_market_calendar_snapshot_sync,
    )

    def ingest(day, price):
        bars = _bar(day, open_price=22, close=price)
        reference = _bar(day, open_price=22, close=22).assign(symbol="600999")
        return store.ingest_market_daily_batch(
            trade_date=day,
            provider_name="tushare",
            bars=pd.concat([bars, reference], ignore_index=True),
        )

    anchor = ingest("2026-09-23", 22.03)
    scan = _scan(
        account_blocked_buys=[
            dict(
                symbol="600123",
                board="main",
                strategy_id="strategy:one",
                reason="budget",
            )
        ]
    )
    content = json.loads(scan.pop("payload_json"))
    content.pop("output_fingerprint")
    content.update(
        receipt_fingerprints=[anchor["receipt_fingerprint"]],
        portfolio_binding={"valuation_snapshot_id": "fixture"},
    )
    scan["payload"] = {
        **content,
        "output_fingerprint": "sha256:" + content_fingerprint(content),
    }
    evidence = _evidence(outcome="manual_order_ticket_candidate", action_ids=[91])
    payload = json.loads(evidence.pop("payload_json"))
    ticket = payload["manual_order_ticket_candidates"][0]
    ticket.update(
        plan_date="2026-09-24",
        symbol="600869",
        side="buy",
        quantity=100,
        limit_price=22,
        estimated_gross_amount=2200,
        estimated_total_fee=5,
        estimated_net_cash_impact=-2205,
        manual_confirmation_required=True,
        authorizes_execution=False,
        broker_submission_enabled=False,
        order_type="limit",
        risk_gate_status="passed",
    )
    ticket["ticket_candidate_fingerprint"] = manual_ticket_candidate_fingerprint(ticket)
    payload["input_fingerprint"] = daily_candidate_input_fingerprint(payload)
    payload["production_record_fingerprint"] = daily_candidate_record_fingerprint(
        payload
    )
    evidence["payload"] = payload
    attempt = _attempt()
    attempt["payload"] = json.loads(attempt.pop("payload_json"))
    for row in (attempt, scan, evidence):
        db.insert_automation_run_if_absent_sync(
            {**row, "execution_mode": "paper_shadow"}
        )

    monkeypatch.setattr(
        "server.services.strategy_scan.outcomes.read_frozen_stock_quotes",
        lambda *_: {"600869": {"price": "22", "run_id": "freeze"}},
    )
    now = datetime.fromisoformat("2026-09-24T16:05:00+08:00")

    async def stop(_):
        raise asyncio.CancelledError

    def tick(at):
        state = SimpleNamespace(db=db)
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(
                run_daily_decision_evidence_automation_loop(
                    state=state, interval_seconds=60, clock=lambda: at, sleep=stop
                )
            )
        assert "last_exception" not in state.daily_candidate_schedule_state
        return db.list_automation_runs_sync(run_type="daily_ticket_close_review")

    assert tick(now) == []
    ingest("2026-09-24", 23)
    assert tick(now - timedelta(minutes=10)) == []
    saved = tick(now + timedelta(minutes=15))
    assert len(saved) == 1 and tick(now + timedelta(minutes=20)) == saved
    report = daily_decision_report.get_daily_decision_report(
        db, "2026-09-24", formal_only=True
    )
    add_ticket_observations(db, report, now + timedelta(minutes=21))
    close = report["close_review"]
    assert float(close["limit_close_difference"]) == 95
    assert close["execution_counts"] == {"unavailable": 1}
    assert close["authorizes_execution"] is False
    ingest("2026-09-25", 23.1)
    score = recommendation_scorecard(db, SimpleNamespace(), as_of=date(2026, 9, 25))
    assert score["ticket_count"] == 1 and score["sessions"] == {
        "formal_candidate": 1,
        "missing_run": 39,
    }
    assert score["authorizes_execution"] is False
    (strategy,) = score["strategies"]
    first = strategy["horizons"]["T+1"]
    assert (
        first["observed_count"]
        == first["directional_hit_count"]
        == first["buy_net_count"]
        == 1
    )
    assert 0 < first["buy_mean_net_pct"] < 5
    assert first["buy_mean_excess_pp"] == pytest.approx(2.5)
    assert first["buy_payoff_ratio"] is None
    assert strategy["horizons"]["T+5"]["pending"] == 1
    assert score["ranking"]["T+5"]["mean_delta_pp"] is None
    assert db.list_automation_runs_sync(run_type="daily_ticket_close_review") == saved


def test_scorecard_compares_only_observed_pairs_and_keeps_cost_denominators():
    from server.services.decision.recommendation_scorecard import (
        _ranking_pairs,
        _strategy_results,
    )

    def pair(base, alt):
        def periods(value):
            return {
                "T+5": {"status": "observed", "net_pct": value}
                if value is not None
                else {"status": "unavailable"},
                "T+20": {"status": "pending"},
            }

        return {"liquidity": periods(base), "risk_adjusted_momentum": periods(alt)}

    pairs = _ranking_pairs([pair(-1, 2), pair(1, 0), pair(0, None)])
    assert pairs["T+5"] == {
        "paired_days": 2,
        "mean_delta_pp": 1,
        "over_budget_days": 0,
        "pending_days": 0,
        "unavailable_days": 1,
    }
    assert pairs["T+20"] == {
        "paired_days": 0,
        "mean_delta_pp": None,
        "over_budget_days": 0,
        "pending_days": 3,
        "unavailable_days": 0,
    }
    blocked = pair(None, 3)
    blocked["liquidity"]["T+5"]["reason_code"] = "ranking_entry_over_budget"
    assert _ranking_pairs([blocked])["T+5"]["over_budget_days"] == 1

    def item(direction, move, net):
        first = {"status": "observed", "price_move_pct": move}
        if net is not None:
            first["quote_cost_scenario"] = {"net_move_pct": net}
        return dict(
            kind="formal_signal",
            report_authoritative=True,
            direction=direction,
            horizons={
                "T+1": first,
                "T+5": {"status": "pending"},
                "T+20": {"status": "unavailable"},
            },
        )

    results = _strategy_results(
        [
            item("buy", 5, 4),
            item("buy", -1, -2),
            item("buy", 0, None),
            item("sell", -10, None),
        ]
    )
    first = results["T+1"]
    assert first["directional_hit_rate"] == 0.5
    assert first["buy_net_win_rate"] == 0.5
    assert (
        first["sell_observed_count"] == 1 and first["sell_mean_avoided_move_pct"] == 10
    )
    assert (
        first["buy_net_count"],
        first["buy_mean_net_pct"],
        first["buy_payoff_ratio"],
    ) == (2, 1, 2)
    assert (
        first["buy_mean_excess_pp"] is None and first["worst_buy_drawdown_pct"] is None
    )
    assert (
        results["T+5"]["directional_hit_rate"] is None
        and results["T+20"]["unavailable"] == 4
    )


def test_mature_outcomes_survive_an_unverified_later_calendar(tmp_path, monkeypatch):
    from server.services.strategy_scan.outcomes import _verified_sessions

    db, store, anchor = _store(tmp_path)
    reader = db.get_market_calendar_snapshot_sync
    assert (
        len(_verified_sessions(db, date(2026, 12, 30), date(2026, 12, 30))["sessions"])
        >= 20
    )
    monkeypatch.setattr(
        db,
        "get_market_calendar_snapshot_sync",
        lambda *, exchange, year: (
            reader(exchange=exchange, year=year) if year == 2026 else None
        ),
    )
    short = _verified_sessions(db, date(2026, 12, 30), date(2027, 1, 1))
    assert short["sessions"] == [date(2026, 12, 31)]
    store.ingest_market_daily_batch(
        trade_date="2026-09-24",
        provider_name="tushare",
        bars=_bar("2026-09-24", open_price=10, close=11),
    )
    report = _formal_report(anchor)
    later = evaluate_daily_candidate_outcomes(db, report, as_of=date(2027, 1, 1))
    assert later["items"][0]["horizons"]["T+1"]["status"] == "observed"
