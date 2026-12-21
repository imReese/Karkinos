"""Deterministic market and account bound baseline preparation."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

import pandas as pd

from analytics.backtest_capacity_evidence import build_backtest_capacity_evidence
from analytics.backtest_drawdown_evidence import build_backtest_drawdown_evidence
from analytics.backtest_fee_tax_evidence import build_backtest_fee_tax_evidence
from analytics.backtest_market_regime_evidence import (
    build_backtest_market_regime_evidence,
)
from analytics.dataset_snapshot import build_backtest_dataset_snapshot
from analytics.oos_validation import build_rolling_out_of_sample_validation
from analytics.sweep_robustness import build_sweep_robustness_evidence
from backtest.costs import RESEARCH_COST_STRESS_BPS, research_friction_assumptions
from backtest.engine import BacktestEngine, research_execution_config
from backtest.result import BacktestResult
from core.types import BarFrequency, Symbol
from data.handler import DataHandler
from data.manager import DataManager
from data.research_market_data import (
    load_research_market_frames,
    research_market_binding,
    with_scoped_receipts,
)
from server.ai_runtime.formula_dsl import CANONICAL_COST_MODEL_REFERENCE
from server.ai_runtime.strategy_research_backtest import (
    build_dual_ma_research_strategy,
    rolling_oos_parameters,
)
from server.ai_runtime.strategy_research_privacy import (
    NORMALIZED_RESEARCH_NOTIONAL,
)
from server.contracts.ai_shadow_research_automation import (
    SHADOW_RESEARCH_CAPITAL_MODE_NORMALIZED_NOTIONAL,
    PreparedBaseline,
    ShadowResearchPolicy,
    ShadowResearchRejected,
    shadow_research_json_object,
)
from server.contracts.strategy_research import backtest_evidence_blocker
from server.models import BacktestRequest
from server.services.account.reviewed_fee_schedule import ReviewedFeeScheduleRejected
from server.services.ai_shadow.ai_shadow_research_support import (
    shadow_research_asset_class,
    shadow_research_market_close_as_of,
)
from server.services.backtest.backtest_result_projection import (
    build_backtest_report_metrics_json,
    fill_to_response,
)
from server.services.backtest_views.strategy_inputs import (
    validate_backtest_strategy_params,
)
from server.services.market.market_universe_automation import (
    verified_trading_dates,
)
from server.services.market.market_universe_truth import (
    MarketUniversePolicy,
    MarketUniverseRejected,
    build_market_universe_truth,
)
from strategy.registry import StrategyRegistry
from strategy.schema import StrategyParameterValidationError


class AiShadowResearchBaselineMixin:
    def _validation_seed_source(self, policy, grant):
        """Declare warmup inputs without running a backtest or invoking a model."""
        from server.services.market.market_universe_truth import (
            market_master_buy_instruments,
            require_complete_market_universe_snapshot,
        )

        scope = grant["deployment_scope"]
        rules = MarketUniversePolicy.from_dict(scope["universe_policy"])
        seed, _, start = _load_baseline_seed(
            self._db,
            policy,
            research_start_date=None,
            expected_dataset_snapshot_id=None,
        )
        master = _load_baseline_universe(
            store=self._data_store,
            seed=seed,
            expected_dataset_snapshot_id=None,
            expected_market_date=policy.research_end_date,
        )
        end = str(master["trade_date"])
        master = require_complete_market_universe_snapshot(
            master,
            policy=rules,
            expected_trade_date=end,
            available_as_of=self._now(),
        )
        dates = verified_trading_dates(self._db, start_date=start, end_date=end)
        if not dates:
            raise ShadowResearchRejected("forward_seed_calendar_unavailable")
        return {
            "instruments": [
                {"symbol": key.symbol, "instrument_type": key.instrument_type.value}
                for key in market_master_buy_instruments(master, rules)
            ],
            "minimum_bars": rules.minimum_history_rows,
            "forward_minimum_observations": grant["statistical_policy"][
                "minimum_observations"
            ],
            "start_date": start,
            "end_date": end,
            "source_selection": {
                "deployment_scope": scope,
                "portfolio_policy_id": scope["portfolio_policy_id"],
                "start_date": start,
                "end_date": end,
            },
        }

    def _prepare_baseline(
        self,
        policy: ShadowResearchPolicy,
        *,
        initial_cash_override: float | None = None,
        expected_market_date: str | None = None,
        expected_dataset_snapshot_id: str | None = None,
        reviewed_fee_schedule_resolution: Any | None = None,
        research_start_date: str | None = None,
        entry_board_policy: Mapping[str, Any] | None = None,
    ) -> PreparedBaseline:
        """Build one deterministic baseline, optionally replaying frozen inputs.

        The optional bindings are used by provider-free account qualification.
        Discovery callers keep the original behavior by omitting them.
        An explicit research_start_date creates a new normalized experiment;
        it never edits the seed or changes a frozen qualification replay.
        """
        if policy.research_end_date is not None:
            if expected_market_date not in (None, policy.research_end_date):
                raise ShadowResearchRejected("sealed_research_cutoff_conflict")
            expected_market_date = policy.research_end_date
        seed, config, start_date = _load_baseline_seed(
            self._db,
            policy,
            research_start_date=research_start_date,
            expected_dataset_snapshot_id=expected_dataset_snapshot_id,
        )
        initial_cash = _resolve_baseline_initial_cash(
            policy,
            seed,
            config,
            initial_cash_override,
        )
        market_universe_snapshot = _load_baseline_universe(
            store=self._data_store,
            seed=seed,
            expected_dataset_snapshot_id=expected_dataset_snapshot_id,
            expected_market_date=expected_market_date,
        )
        market_date = str((market_universe_snapshot or {}).get("trade_date") or "")
        if not market_date:
            raise ShadowResearchRejected("baseline_universe_replay_missing")
        if expected_market_date is not None and market_date != expected_market_date:
            raise ShadowResearchRejected("baseline_market_date_replay_mismatch")
        (
            market_universe_truth,
            market_binding,
            market_frames,
        ) = _verify_and_load_baseline_market_truth(
            self._db,
            self._data_store,
            start_date=start_date,
            market_date=market_date,
            initial_cash=initial_cash,
            market_universe_snapshot=market_universe_snapshot,
            as_of=self._now(),
            replay_policy=(
                (
                    shadow_research_json_object(seed.get("metrics_json"))
                    .get("market_universe_truth", {})
                    .get("universe_policy")
                    or MarketUniversePolicy.legacy().to_dict()
                )
                if expected_dataset_snapshot_id
                else None
            ),
        )
        research_panel = market_universe_truth["research_panel"]
        market_date = str(research_panel["trade_date"])
        panel_symbols = [str(symbol) for symbol in research_panel["symbols"]]
        handlers: dict[Symbol, DataHandler] = {}
        instruments: dict[Symbol, Any] = {}
        frames: dict[Symbol, pd.DataFrame] = {}
        normalized_assets: list[dict[str, str]] = []
        for symbol_text in panel_symbols:
            symbol = Symbol(symbol_text)
            asset_class_text = "stock"
            asset_class = shadow_research_asset_class(asset_class_text)
            frame = market_frames.get(symbol_text)
            if frame is None or frame.empty or "timestamp" not in frame.columns:
                raise ShadowResearchRejected(f"persisted_bars_missing:{symbol}")
            frame = frame.copy()
            frame["timestamp"] = pd.to_datetime(frame["timestamp"])
            frame = frame.loc[
                frame["timestamp"] >= pd.Timestamp(start_date)
            ].sort_values("timestamp")
            if frame.empty:
                raise ShadowResearchRejected(f"persisted_window_empty:{symbol}")
            if frame["timestamp"].iloc[-1].date().isoformat() != market_date:
                raise ShadowResearchRejected(f"persisted_market_date_missing:{symbol}")
            frames[symbol] = frame
            normalized_assets.append(
                {"symbol": str(symbol), "asset_class": asset_class_text}
            )
            instruments[symbol] = DataManager.get_instrument(symbol, asset_class)
        for asset, (symbol, frame) in zip(
            normalized_assets, frames.items(), strict=True
        ):
            asset_class = shadow_research_asset_class(asset["asset_class"])
            sliced = frame.loc[
                frame["timestamp"]
                <= pd.Timestamp(market_date)
                + pd.Timedelta(days=1)
                - pd.Timedelta(microseconds=1)
            ].reset_index(drop=True)
            handlers[symbol] = DataHandler(
                sliced, symbol, BarFrequency.DAILY, asset_class
            )
        snapshot = _build_or_replay_baseline_snapshot(
            seed=seed,
            expected_dataset_snapshot_id=expected_dataset_snapshot_id,
            start_date=start_date,
            market_date=market_date,
            handlers=handlers,
            store=self._data_store,
            market_binding=market_binding,
        )
        request = BacktestRequest(
            start_date=start_date,
            end_date=market_date,
            initial_cash=initial_cash,
            strategy=str(config.get("strategy")),
            short_period=int(config.get("short_period") or 5),
            long_period=int(config.get("long_period") or 20),
            params=config.get("params"),
            assets=normalized_assets,
            oos_mode="rolling",
        )
        request = validate_backtest_strategy_params(request)
        if (
            policy.research_capital_mode
            == SHADOW_RESEARCH_CAPITAL_MODE_NORMALIZED_NOTIONAL
        ):
            commission_calc = None
            cost_model_reference = CANONICAL_COST_MODEL_REFERENCE
            fee_schedule_evidence = {
                "schema_version": "karkinos.ai.normalized_notional_cost.v1",
                "cost_model_reference": cost_model_reference,
                "fee_schedule_source": "canonical_default_estimate",
                "account_specific": False,
                "broker_statement_reconciled": False,
                "authorizes_promotion": False,
                "authorizes_execution": False,
            }
        else:
            fee_resolution = reviewed_fee_schedule_resolution
            if fee_resolution is None:
                fee_resolution = self._resolve_reviewed_fee_schedule(
                    start_date=start_date,
                    end_date=market_date,
                    universe=tuple(asset["symbol"] for asset in normalized_assets),
                    asset_classes=tuple(
                        asset["asset_class"] for asset in normalized_assets
                    ),
                    account_truth_as_of=shadow_research_market_close_as_of(
                        market_date,
                        policy.after_close_time,
                    ),
                )
            commission_calc = getattr(fee_resolution, "commission_calc", None)
            fee_schedule_evidence = getattr(fee_resolution, "fee_evidence", None)
            cost_model_reference = str(
                getattr(fee_resolution, "cost_model_reference", "") or ""
            )
            if (
                commission_calc is None
                or not isinstance(fee_schedule_evidence, Mapping)
                or not cost_model_reference
            ):
                raise ReviewedFeeScheduleRejected(
                    "reviewed_fee_schedule_resolution_invalid"
                )
            fee_schedule_evidence = dict(fee_schedule_evidence)
        if request.strategy != "dual_ma":
            raise ShadowResearchRejected(
                "research_baseline_execution_policy_unsupported"
            )
        portfolio_policy_id = (market_universe_truth.get("deployment_scope") or {}).get(
            "portfolio_policy_id"
        )
        if portfolio_policy_id:
            from domain.instrument import make_research_stock

            instruments = {
                s: make_research_stock(str(s), i.name) for s, i in instruments.items()
            }
        strategy = build_dual_ma_research_strategy(
            request.params, len(instruments), portfolio_policy_id=portfolio_policy_id
        )
        engine = BacktestEngine(
            strategy=strategy,
            instruments=instruments,
            data_handlers=handlers,
            initial_cash=Decimal(str(request.initial_cash)),
            commission_calc=commission_calc,
            execution_config=research_execution_config(commission_calc),
            db=None,
        )
        strategy.bind_portfolio_engine(
            engine, handlers, entry_board_policy=entry_board_policy
        )
        result = engine.run()
        min_train, test_window, step = rolling_oos_parameters(len(result.equity_curve))
        request.oos_min_train_points = min_train
        request.oos_test_window_points = test_window
        request.oos_step_points = step
        evidence = (
            result.evidence_bundle.to_json_dict() if result.evidence_bundle else {}
        )
        metrics = result.metrics
        metrics_json = metrics.to_json_dict()
        if policy.simulation_validation and entry_board_policy is not None:
            metrics_json["simulation_validation_binding"] = {
                key: policy.simulation_validation[key]
                for key in ("grant_id", "generation", "initial_cash")
            }
        if entry_board_policy is not None:
            from server.services.account.account_board_permissions import (
                validate_entry_board_policy,
            )

            metrics_json["entry_board_policy"] = validate_entry_board_policy(
                entry_board_policy
            )
            request.params = {
                **(request.params or {}),
                "entry_board_policy": dict(entry_board_policy),
            }
        metrics_json["execution_timing"] = result.execution_timing
        metrics_json["cost_assumptions"] = {
            **research_friction_assumptions(),
            "commission_model_reference": cost_model_reference,
        }
        metrics_json["cost_sensitivity"] = _baseline_cost_sensitivity(
            request=request,
            handlers=handlers,
            instruments=instruments,
            initial_cash=result.initial_cash,
            commission_calc=commission_calc,
            portfolio_policy_id=portfolio_policy_id,
            entry_board_policy=entry_board_policy,
        )
        metrics_json.update(
            {
                "evidence_bundle": evidence,
                "dataset_snapshot": snapshot,
                "oos_validation": build_rolling_out_of_sample_validation(
                    strategy_id=request.strategy,
                    benchmark_role="current_persisted_baseline",
                    result=result,
                    min_train_points=min_train,
                    test_window_points=test_window,
                    step_points=step,
                ).to_json_dict(),
                "fee_component_evidence": build_backtest_fee_tax_evidence(
                    fills=result.fills,
                    cost_model_reference=cost_model_reference,
                    account_specific=bool(
                        fee_schedule_evidence.get("account_specific", False)
                    ),
                    fee_schedule_source=str(
                        fee_schedule_evidence.get("fee_schedule_source") or ""
                    ),
                    fee_schedule_fingerprint=str(
                        fee_schedule_evidence.get("fee_schedule_fingerprint") or ""
                    ),
                    broker_statement_reconciled=bool(
                        fee_schedule_evidence.get("broker_statement_reconciled", False)
                    ),
                    fee_schedule_binding=fee_schedule_evidence,
                ),
                "capacity_review": build_backtest_capacity_evidence(
                    fills=result.fills,
                    data_handlers=handlers,
                    initial_cash=result.initial_cash,
                    max_daily_volume_participation=Decimal(
                        research_friction_assumptions()["max_volume_participation"]
                    ),
                ),
                "drawdown_evidence": build_backtest_drawdown_evidence(
                    equity_curve=result.equity_curve,
                    initial_cash=result.initial_cash,
                ),
                "market_regime_robustness": build_backtest_market_regime_evidence(
                    result=result,
                    data_handlers=handlers,
                ),
                "market_universe_truth": market_universe_truth,
                "signal_execution_evidence": strategy.execution_evidence(
                    fill_count=len(result.fills),
                    execution_timing=result.execution_timing,
                ),
                "automatic_baseline_refresh": True,
                "persisted_market_data_only": True,
            }
        )
        if request.strategy == "dual_ma":
            metrics_json["parameter_robustness"] = _dual_ma_parameter_robustness(
                request=request,
                selected_result=result,
                handlers=handlers,
                instruments=instruments,
                commission_calc=commission_calc,
                portfolio_policy_id=portfolio_policy_id,
                entry_board_policy=entry_board_policy,
            )
        payload = _baseline_result_payload(result, metrics_json, evidence)
        payload["metrics_json"] = build_backtest_report_metrics_json(
            request,
            payload,
        )
        seed_result_id = seed.get("id")
        if seed_result_id is None:
            seed_result_id = _persist_seed_result(
                self._db,
                config=request.model_dump(mode="json"),
                initial_cash=float(initial_cash),
                payload=payload,
            )

        return PreparedBaseline(
            seed_result_id=int(seed_result_id),
            market_date=market_date,
            snapshot=snapshot,
            request=request,
            result=payload,
            cost_model_reference=cost_model_reference,
            fee_schedule_evidence=fee_schedule_evidence,
        )


def _baseline_cost_sensitivity(
    *,
    request: BacktestRequest,
    handlers: dict[Symbol, DataHandler],
    instruments: dict[Symbol, Any],
    initial_cash: Decimal,
    commission_calc: Any,
    portfolio_policy_id: str | None = None,
    entry_board_policy: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Replay the baseline's fixed rules under the bounded adverse cost panel."""
    scenarios = []
    for bps in RESEARCH_COST_STRESS_BPS:
        strategy = build_dual_ma_research_strategy(
            request.params, len(instruments), portfolio_policy_id=portfolio_policy_id
        )
        engine = BacktestEngine(
            strategy=strategy,
            instruments=instruments,
            data_handlers=handlers,
            initial_cash=initial_cash,
            execution_config=research_execution_config(
                commission_calc, slippage_bps=bps
            ),
        )
        strategy.bind_portfolio_engine(
            engine,
            handlers,
            slippage_bps=Decimal(str(bps)),
            entry_board_policy=entry_board_policy,
        )
        stressed = engine.run()
        scenarios.append(
            {
                **research_friction_assumptions(bps),
                "total_return": float(stressed.total_return),
                "max_drawdown": stressed.metrics.max_drawdown,
                "fill_count": len(stressed.fills),
            }
        )
    return scenarios


def _baseline_result_payload(
    result: BacktestResult, metrics_json: dict[str, Any], evidence: dict[str, Any]
) -> dict[str, Any]:
    """Serialize the same canonical result for persistence and the saved report."""
    metrics = result.metrics
    return {
        "initial_cash": float(result.initial_cash),
        "final_equity": float(result.final_equity),
        "total_return": float(result.total_return),
        "annual_return": metrics.annual_return,
        "sharpe": metrics.sharpe,
        "sortino": metrics.sortino,
        "max_drawdown": metrics.max_drawdown,
        "win_rate": metrics.win_rate,
        "duration_days": result.duration_days,
        "equity_curve": [
            {"timestamp": timestamp.isoformat(), "equity": float(value)}
            for timestamp, value in result.equity_curve
        ],
        "metrics_json": metrics_json,
        "cost_summary_json": result.cost_summary.to_json_dict(),
        "evidence_json": evidence,
        "fills": [fill_to_response(fill) for fill in result.fills],
    }


def _load_baseline_universe(
    *,
    store: Any,
    seed: Mapping[str, Any],
    expected_dataset_snapshot_id: str | None,
    expected_market_date: str | None,
) -> dict[str, Any] | None:
    """Replay a bound universe by ID, independent of subsequent observations."""
    snapshot_id = None
    if expected_dataset_snapshot_id is not None:
        metrics = shadow_research_json_object(seed.get("metrics_json"))
        dataset = shadow_research_json_object(metrics.get("dataset_snapshot"))
        if dataset.get("snapshot_id") != expected_dataset_snapshot_id:
            raise ShadowResearchRejected("baseline_dataset_snapshot_replay_mismatch")
        truth = shadow_research_json_object(metrics.get("market_universe_truth"))
        snapshot_id = truth.get("market_universe_snapshot_id")
        if not isinstance(snapshot_id, str) or not snapshot_id:
            # Legacy reports remain readable; absent membership identity cannot
            # silently bind a later list during qualification replay.
            raise ShadowResearchRejected("baseline_universe_replay_binding_missing")
    try:
        if snapshot_id is None:
            snapshot = store.get_market_universe_snapshot(
                trade_date=expected_market_date
            )
        else:
            snapshot = store.get_market_universe_snapshot(
                snapshot_id=snapshot_id, trade_date=expected_market_date
            )
    except ValueError as exc:
        raise ShadowResearchRejected(str(exc)) from exc
    if snapshot is None:
        raise ShadowResearchRejected("baseline_universe_replay_missing")
    return snapshot


def _run_coroutine(coro: Any) -> Any:
    if not asyncio.iscoroutine(coro):
        return coro
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(asyncio.run, coro).result()


def _load_baseline_seed(
    db: Any,
    policy: ShadowResearchPolicy,
    *,
    research_start_date: str | None,
    expected_dataset_snapshot_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Load a persisted seed and validate the explicitly selected research window."""
    rows = _run_coroutine(db.get_backtest_results())
    seed = None
    if policy.baseline_backtest_result_id is not None:
        seed = _run_coroutine(
            db.get_backtest_result(policy.baseline_backtest_result_id)
        )
        if isinstance(seed, Mapping) and (blocker := backtest_evidence_blocker(seed)):
            raise ShadowResearchRejected(blocker)
    else:
        for summary in rows:
            candidate = _run_coroutine(db.get_backtest_result(int(summary["id"])))
            if isinstance(candidate, Mapping) and backtest_evidence_blocker(candidate):
                continue
            config = shadow_research_json_object(
                candidate.get("config_json") if candidate else None
            )
            if candidate and config.get("strategy") not in {
                None,
                "",
                "ai_formula_research",
            }:
                curve = candidate.get("equity_curve_json") or ""
                duration = int(candidate.get("duration_days") or 0)
                tot_ret = float(candidate.get("total_return") or 0.0)
                if curve in ("[]", "", None) and duration == 0 and tot_ret == 0.0:
                    continue
                seed = candidate
                break
    if not isinstance(seed, dict):
        if policy.baseline_backtest_result_id is not None:
            raise ShadowResearchRejected("eligible_baseline_backtest_missing")
        return _initialize_default_baseline_seed(
            db=db,
            policy=policy,
            research_start_date=research_start_date,
            expected_dataset_snapshot_id=expected_dataset_snapshot_id,
        )
    config = shadow_research_json_object(seed.get("config_json"))
    assets = config.get("assets")
    if not isinstance(assets, list) or not assets:
        raise ShadowResearchRejected("baseline_assets_missing")
    for asset in assets:
        if not isinstance(asset, dict) or not asset.get("symbol"):
            raise ShadowResearchRejected("baseline_asset_invalid")
        if str(asset.get("asset_class") or "stock").strip().lower() != "stock":
            raise ShadowResearchRejected(
                "daily_candidate_strategy_asset_class_not_supported"
            )
    start_date = str(config.get("start_date") or "")
    if research_start_date is not None:
        if (
            expected_dataset_snapshot_id is not None
            or policy.research_capital_mode
            != SHADOW_RESEARCH_CAPITAL_MODE_NORMALIZED_NOTIONAL
        ):
            raise ShadowResearchRejected("baseline_research_window_override_invalid")
        try:
            start_date = date.fromisoformat(research_start_date).isoformat()
        except ValueError as exc:
            raise ShadowResearchRejected(
                "baseline_research_window_override_invalid"
            ) from exc
    if not start_date:
        raise ShadowResearchRejected("baseline_start_date_missing")
    return seed, config, start_date


def _initialize_default_baseline_seed(
    *,
    db: Any,
    policy: ShadowResearchPolicy,
    research_start_date: str | None,
    expected_dataset_snapshot_id: str | None,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    """Initialize a built-in baseline seed on a clean workspace without user strategy code."""
    if expected_dataset_snapshot_id is not None:
        raise ShadowResearchRejected("baseline_dataset_snapshot_replay_mismatch")
    start_date = ""
    if research_start_date is not None:
        if (
            policy.research_capital_mode
            != SHADOW_RESEARCH_CAPITAL_MODE_NORMALIZED_NOTIONAL
        ):
            raise ShadowResearchRejected("baseline_research_window_override_invalid")
        try:
            start_date = date.fromisoformat(research_start_date).isoformat()
        except ValueError as exc:
            raise ShadowResearchRejected(
                "baseline_research_window_override_invalid"
            ) from exc
    if not start_date:
        if policy.research_end_date:
            try:
                cutoff_date = date.fromisoformat(str(policy.research_end_date))
            except ValueError as exc:
                raise ShadowResearchRejected("sealed_research_dates_invalid") from exc
        else:
            cutoff_date = datetime.now(timezone.utc).date()
        start_date = (cutoff_date - timedelta(days=540)).isoformat()

    config = {
        "strategy": "dual_ma",
        "short_period": 5,
        "long_period": 20,
        "start_date": start_date,
        "initial_cash": NORMALIZED_RESEARCH_NOTIONAL,
        "assets": [{"symbol": "600000", "asset_class": "stock"}],
    }

    # Decouple initialization configuration from completed backtest results:
    # Do not write dummy 0-return / 0-drawdown rows to backtest_results.
    # The backtest result will be persisted only after BacktestEngine executes to completion.
    seed = {
        "id": None,
        "config_json": json.dumps(config),
        "initial_cash": NORMALIZED_RESEARCH_NOTIONAL,
        "unpersisted_seed": True,
    }
    return seed, config, start_date


def _dual_ma_parameter_robustness(
    *,
    request: BacktestRequest,
    selected_result: BacktestResult,
    handlers: dict[Symbol, DataHandler],
    instruments: dict[Symbol, Any],
    commission_calc: Any,
    portfolio_policy_id: str | None = None,
    entry_board_policy: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Measure the configured baseline's adjacent windows without retuning it.

    Reuse the same frozen bars, cash and fees as the selected run. This is a
    sensitivity report; even when a neighbor wins, the seed remains unchanged.
    """
    selected = {
        key: value
        for key, value in (request.params or {}).items()
        if key != "entry_board_policy"
    }
    results = [{"params": selected, "score": float(selected_result.total_return)}]
    for name in ("short_period", "long_period"):
        for delta in (-1, 1):
            params = {**selected, name: selected[name] + delta}
            try:
                params = StrategyRegistry.validate_params(request.strategy, params)
            except StrategyParameterValidationError:
                continue
            strategy = build_dual_ma_research_strategy(
                params, len(instruments), portfolio_policy_id=portfolio_policy_id
            )
            engine = BacktestEngine(
                strategy=strategy,
                instruments=instruments,
                data_handlers=handlers,
                initial_cash=selected_result.initial_cash,
                commission_calc=commission_calc,
                execution_config=research_execution_config(commission_calc),
                db=None,
            )
            strategy.bind_portfolio_engine(
                engine, handlers, entry_board_policy=entry_board_policy
            )
            result = engine.run()
            results.append({"params": params, "score": float(result.total_return)})
    return build_sweep_robustness_evidence(
        results=results,
        rank_by="after_cost_total_return",
        rank_direction="desc",
        selected_params=selected,
    )


def _build_or_replay_baseline_snapshot(
    *,
    seed: Mapping[str, Any],
    expected_dataset_snapshot_id: str | None,
    start_date: str,
    market_date: str,
    handlers: dict[Any, Any],
    store: Any,
    market_binding: Any,
) -> dict[str, Any]:
    seed_metrics = shadow_research_json_object(seed.get("metrics_json"))
    seed_snapshot = seed_metrics.get("dataset_snapshot")
    if (
        expected_dataset_snapshot_id is not None
        and isinstance(seed_snapshot, Mapping)
        and seed_snapshot.get("snapshot_id") == expected_dataset_snapshot_id
    ):
        snapshot = dict(seed_snapshot)
    else:
        snapshot = build_backtest_dataset_snapshot(
            start_date=start_date,
            end_date=market_date,
            configured_source=None,
            data_handlers=handlers,
            store=store,
            source_names=[],
            market_data_binding=market_binding,
        )
    if snapshot.get("data_quality", {}).get("status") != "ok":
        raise ShadowResearchRejected("baseline_dataset_quality_not_complete")
    if (
        expected_dataset_snapshot_id is not None
        and snapshot.get("snapshot_id") != expected_dataset_snapshot_id
    ):
        raise ShadowResearchRejected("baseline_dataset_snapshot_replay_mismatch")
    return snapshot


def _resolve_baseline_initial_cash(
    policy: ShadowResearchPolicy,
    seed: Mapping[str, Any],
    config: Mapping[str, Any],
    initial_cash_override: float | None,
) -> float:
    seed_initial_cash = float(
        config.get("initial_cash") or seed.get("initial_cash") or 0
    )
    if initial_cash_override is not None:
        simulation = policy.simulation_validation or {}
        simulation_override = simulation.get("enabled") is True and Decimal(
            str(initial_cash_override)
        ) == Decimal(str(simulation.get("initial_cash", 0)))
        if (
            policy.research_capital_mode
            == SHADOW_RESEARCH_CAPITAL_MODE_NORMALIZED_NOTIONAL
            and not simulation_override
        ) or initial_cash_override <= 0:
            raise ShadowResearchRejected("baseline_initial_cash_override_invalid")
        return float(initial_cash_override)
    return (
        NORMALIZED_RESEARCH_NOTIONAL
        if policy.research_capital_mode
        == SHADOW_RESEARCH_CAPITAL_MODE_NORMALIZED_NOTIONAL
        else seed_initial_cash
    )


def _verify_and_load_baseline_market_truth(
    db: Any,
    store: Any,
    *,
    start_date: str,
    market_date: str,
    initial_cash: float,
    market_universe_snapshot: Mapping[str, Any] | None,
    replay_policy: Mapping[str, Any] | None = None,
    as_of: datetime | None = None,
) -> tuple[dict[str, Any], Any, dict[str, pd.DataFrame]]:
    try:
        trading_dates = verified_trading_dates(
            db,
            start_date=start_date,
            end_date=market_date,
        )
        receipts = store.list_market_daily_ingestion_receipts(
            start_date=start_date,
            end_date=market_date,
        )
        providers = {str(item["provider_name"]) for item in receipts}
        complete_chains = [
            [item for item in receipts if item["provider_name"] == provider]
            for provider in sorted(providers)
            if [
                str(item["trade_date"])
                for item in receipts
                if item["provider_name"] == provider
            ]
            == trading_dates
        ]
        if not complete_chains:
            raise MarketUniverseRejected(
                "full_market_daily_receipt_coverage_incomplete"
            )
        if len(complete_chains) != 1:
            raise MarketUniverseRejected("research_daily_provider_ambiguous")
        receipts = complete_chains[0]
        # Only a new experiment discovers later recovery. Historical runs
        # retain their frozen primary chain and original fingerprints.
        sources = (
            with_scoped_receipts(store, receipts) if replay_policy is None else receipts
        )
        market_binding = research_market_binding(sources)
        symbols = [
            str(item["symbol"])
            for item in (market_universe_snapshot or {}).get("members", [])
        ]
        if replay_policy is None:
            from data.research_market_data import complete_research_market_binding

            market_binding, market_frames = complete_research_market_binding(
                store._root,
                binding=market_binding,
                symbols=symbols,
                start_date=start_date,
                end_date=market_date,
                as_of=as_of or datetime.now(timezone.utc),
            )
        else:
            market_frames = load_research_market_frames(
                store._root,
                binding=market_binding,
                symbols=symbols,
                start_date=start_date,
                end_date=market_date,
            )
        policy_rules = (
            MarketUniversePolicy.from_dict(replay_policy)
            if replay_policy
            else MarketUniversePolicy()
        )
        members = (market_universe_snapshot or {}).get("members", [])
        ready = sum(
            len(frame) >= policy_rules.minimum_history_rows
            and frame["timestamp"].iloc[-1].date().isoformat() == market_date
            for frame in market_frames.values()
        )
        if ready < max(policy_rules.panel_size, int(len(members) * 0.8)):
            raise MarketUniverseRejected(
                "full_market_persisted_bar_coverage_incomplete"
            )
        latest_symbols = {
            s
            for row in sources
            if row["trade_date"] == market_date
            for s in row["symbols"]
        }
        if len(latest_symbols & {str(item["symbol"]) for item in members}) < max(
            policy_rules.panel_size, int(len(members) * 0.9)
        ):
            raise MarketUniverseRejected("full_market_latest_cross_section_incomplete")
        market_universe_truth = build_market_universe_truth(
            data_store=store,
            snapshot=market_universe_snapshot or {},
            start_date=start_date,
            end_date=market_date,
            initial_cash=initial_cash,
            receipt_fingerprints=[
                str(item.get("receipt_fingerprint") or "") for item in receipts
            ],
            required_trading_date_count=len(trading_dates),
            policy=policy_rules,
            frames=market_frames,
        )
    except ValueError as exc:
        raise ShadowResearchRejected(str(exc)) from exc

    return market_universe_truth, market_binding, market_frames


def _persist_seed_result(
    db: Any,
    *,
    config: Mapping[str, Any],
    initial_cash: float,
    payload: Mapping[str, Any],
) -> int:
    return int(
        _run_coroutine(
            db.save_backtest_result(
                config_json=json.dumps(dict(config)),
                initial_cash=float(initial_cash),
                final_equity=float(payload["final_equity"]),
                total_return=float(payload["total_return"]),
                sharpe=float(payload["sharpe"]),
                max_dd=float(payload["max_drawdown"]),
                equity_curve_json=json.dumps(payload.get("equity_curve", [])),
                annual_return=float(payload.get("annual_return", 0.0)),
                sortino=float(payload.get("sortino", 0.0)),
                win_rate=float(payload.get("win_rate", 0.0)),
                duration_days=int(payload.get("duration_days", 0)),
                metrics_json=json.dumps(payload.get("metrics_json", {})),
                cost_summary_json=json.dumps(payload.get("cost_summary_json", {})),
            )
        )
    )
