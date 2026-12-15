"""A decision may cite only evidence for the exact eligible research source."""

import asyncio
import json
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest

from analytics.oos_validation import (
    build_rolling_out_of_sample_validation,
    rolling_oos_summary,
)
from backtest.result import BacktestResult
from server.services.decision.decision_candidate_projection import (
    after_cost_oos_validation_evidence,
    validation_by_strategy_id,
)
from server.services.decision.quality import _benchmark_aware_dimension

KEY = "ai_formula_shadow:chosen"
ACTION = {
    "strategy_id": KEY,
    "symbol": "600001",
    "timestamp": "2026-07-02T10:00:00+08:00",
}
PROMOTION = {
    "strategy_id": KEY,
    "status": "pass",
    "stage": "paper_shadow",
    "backtest_result_id": 7,
}


def _row():
    return {
        "id": 7,
        "created_at": "2026-07-01T14:00:00+08:00",
        "config_json": json.dumps(
            {
                "strategy": "ai_formula_research",
                "assets": [{"symbol": "600001", "asset_class": "stock"}],
            }
        ),
        "metrics_json": json.dumps(
            {
                "evidence_bundle": {"net_return": 0.1},
                "oos_validation": {"strategy_id": "ai_formula_research"},
            }
        ),
    }


def _lookup(row):
    async def get_result(result_id):
        assert result_id == 7
        return row

    db = SimpleNamespace(
        get_strategy_promotion_state_sync=lambda key: PROMOTION,
        get_backtest_result=get_result,
        get_backtest_results=lambda: pytest.fail("unrelated runs were loaded"),
    )
    return asyncio.run(
        validation_by_strategy_id(
            db, [ACTION, dict(ACTION, strategy_id="ai_formula_research")]
        )
    )


def test_promoted_result_identifies_the_exact_scope_at_action_time():
    results = _lookup(_row())
    assert list(results) == [KEY]
    valid = after_cost_oos_validation_evidence(ACTION, results, promotion=PROMOTION)
    assert valid["status"] == "attached"
    assert valid["backtest_result_id"] == 7
    other = after_cost_oos_validation_evidence(
        dict(ACTION, symbol="600002"), results, promotion=PROMOTION
    )
    assert other["reason"] == "outside_backtest_universe"
    assert other["source_universe_count"] == 1
    assert "after_cost" not in other
    for changed in (
        {"backtest_result_id": 8},
        {"status": "blocked"},
        {"strategy_id": "other"},
    ):
        rejected = after_cost_oos_validation_evidence(
            ACTION, results, promotion={**PROMOTION, **changed}
        )
        assert rejected["reason"] == "promotion_binding_mismatch"


@pytest.mark.parametrize(
    "change",
    [
        {"evidence_invalidation": {}},
        {"id": 8},
        {"created_at": "2026-07-02T03:00:00Z"},
        {"config_json": "{}"},
    ],
)
def test_ineligible_evidence_does_not_fall_back_to_newest_formula(change):
    result = after_cost_oos_validation_evidence(
        ACTION, _lookup({**_row(), **change}), promotion=PROMOTION
    )
    assert result["status"] == "not_attached"


def _rolling(hurdle, step=2):
    result = BacktestResult(
        equity_curve=[
            (datetime(2026, 1, i), Decimal(v))
            for i, v in enumerate([100, 100, 95, 90, 95, 99], start=1)
        ],
        positions={},
        initial_cash=Decimal(100),
        final_equity=Decimal(99),
        fills=[],
    )
    return build_rolling_out_of_sample_validation(
        strategy_id="dual_ma",
        benchmark_role="fixed_hurdle",
        result=result,
        min_train_points=2,
        test_window_points=2,
        step_points=step,
        benchmark_return=hurdle,
    ).to_json_dict()


def _quality(oos):
    return _benchmark_aware_dimension(
        [
            {
                "evidence": {
                    "after_cost_oos_validation": {
                        "status": "attached",
                        "backtest_result_id": 7,
                        "oos_validation": oos,
                    }
                }
            }
        ]
    )


def test_rolling_quality_requires_replayable_benchmark_even_when_candidate_loses():
    for hurdle, passed in ((Decimal("-0.15"), True), (Decimal("0.15"), False)):
        oos = _rolling(hurdle)
        dim = _quality(oos)
        assert dim.passed
        assert dim.evidence["benchmarks"][0]["passed_benchmark"] is passed
        oos["folds"][0]["benchmark_return"] = None
        assert not _quality(oos).passed
    assert not _quality(_rolling(None)).passed


def test_compound_uses_one_continuous_path_without_duplicating_overlapping_windows():
    summary = rolling_oos_summary(_rolling(None))
    assert summary["mean_return"] == 0
    assert summary["compound_return"] == pytest.approx(-0.01)
    assert rolling_oos_summary(_rolling(None, step=1))["compound_return"] is None
