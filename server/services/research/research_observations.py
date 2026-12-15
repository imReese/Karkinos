"""Explicit, persisted research-to-target shadow observation commands.

No market provider, AI workflow, actual account, order or fill is consulted.
Only an explicit advance publishes the latest known closed session and measures
previously frozen future intervals. Historical warmup cannot create publications.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import platform
from collections.abc import Callable, Mapping
from datetime import date, datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import pyarrow as pa

from analytics.forward_observation_health import (
    evaluate_forward_observation_health,
    validate_forward_observation_health_policy,
)
from analytics.forward_target_outcomes import (
    FORWARD_TARGET_OUTCOME_POLICY_ID,
    evaluate_forward_target_outcome,
)
from core.types import InstrumentKey, Symbol
from data.dataset.reader import daily_bar_dataset_read_scope
from data.storage.objects import ContentAddressedObjectStore
from domain.research_targets import (
    FORMULA_PORTFOLIO_POLICY_ID,
    RESEARCH_TARGET_POLICY_ID,
    build_research_target_weights,
)
from risk.target_limits import TARGET_LIMITS_POLICY_ID, evaluate_target_limits
from server.contracts.content_identity import content_fingerprint
from server.persistence.research_observations import ResearchObservationsRepository
from server.services.backtest.backtest_costs import resolve_paper_book_costs
from server.services.research.research_observation_forecasts import (
    FORECAST_POLICY_ID,
    build_observation_forecasts,
)
from server.services.research.research_observation_inputs import (
    bind_observation_forward_input,
    latest_closed_session,
    load_research_observation_source,
    observation_deployment_scope,
    observation_input_binding,
    observation_outcome_sessions,
    read_research_observation_dataset,
    require_observation_dataset_prefix,
)

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_POLICY_ID = "karkinos.research.explicit_target_observation.v1"


def observation_code_binding() -> dict[str, Any]:
    """Bind the deterministic calculations and reader implementation in use."""
    root = Path(__file__).resolve().parents[3]
    paths = (
        "server/services/research/research_observations.py",
        "server/services/research/research_observation_forecasts.py",
        "server/services/research/forecasts.py",
        "server/ai_runtime/formula_portfolio.py",
        "server/services/research/research_observation_inputs.py",
        "server/services/market/calendar.py",
        "server/services/research/datasets.py",
        "server/services/research/research_corporate_action_jobs.py",
        "server/services/research/research_observation_data_preparation.py",
        "server/contracts/recommendation_publication.py",
        "server/services/market/market_universe_truth.py",
        "server/services/backtest/backtest_costs.py",
        "server/persistence/research_observations.py",
        "server/persistence/automation_runs.py",
        "server/contracts/research_observation_automation.py",
        "server/ai_runtime/formula_dsl.py",
        "strategy/base.py",
        "strategy/builtins/dual_ma.py",
        "strategy/builtins/etf_rotation.py",
        "core/event_bus.py",
        "core/events.py",
        "core/types.py",
        "data/features.py",
        "data/store.py",
        "data/dataset/reader.py",
        "data/dataset/model.py",
        "data/dataset/manifest.py",
        "data/market/model.py",
        "data/market/capture.py",
        "data/market/revision.py",
        "data/market/reconciliation.py",
        "data/market/reported_activity.py",
        "data/market/contracts.py",
        "data/market/normalize.py",
        "data/market/ingestion.py",
        "data/market/cross_source.py",
        "data/market/quality.py",
        "data/providers/baostock.py",
        "data/providers/bse_sina_history.py",
        "data/providers/bse.py",
        "data/providers/tencent.py",
        "data/providers/tushare.py",
        "data/providers/akshare.py",
        "data/providers/eastmoney.py",
        "data/market/corporate_actions.py",
        "data/providers/tushare_corporate_actions.py",
        "data/market/quality_evidence.py",
        "data/market/verification_evidence.py",
        "data/storage/objects.py",
        "domain/research_targets.py",
        "domain/instrument.py",
        "execution/commission.py",
        "server/services/research/research_paper_books.py",
        "server/services/account/account_board_permissions.py",
        "server/services/account/reviewed_fee_schedule.py",
        "server/services/account/reviewed_fee_schedule_workflows.py",
        "server/services/account/reviewed_fee_schedule_commission.py",
        "server/services/account/reviewed_fee_schedule_repository.py",
        "server/services/account/reviewed_fee_schedule_policy.py",
        "server/services/account/reviewed_fee_schedule_reconciliation.py",
        "server/contracts/reviewed_fee_schedule.py",
        "server/services/account/fees/__init__.py",
        "server/services/account/fees/commission.py",
        "server/services/account/fees/policy.py",
        "server/services/account/fees/reconciliation.py",
        "server/services/account/fees/repository.py",
        "server/services/account/fees/workflows.py",
        "risk/target_limits.py",
        "analytics/forward_target_outcomes.py",
        "analytics/forward_observation_health.py",
        "analytics/dataset_snapshot.py",
        "server/contracts/ai_shadow_research_automation.py",
        "server/services/ai_shadow/ai_shadow_research_commands.py",
        "server/services/ai_shadow/ai_shadow_research_workflow.py",
        "server/persistence/strategy_research_sealed.py",
        "server/services/ai_shadow/ai_shadow_research_qualification.py",
        "server/projections/daily_strategy_research_candidates.py",
        "server/projections/daily_strategy_artifacts.py",
        "server/projections/normalized_research_recommendation.py",
        "server/services/account/account_qualification_reuse.py",
        "server/services/ai_shadow/ai_shadow_research_candidate_workflow.py",
        "server/contracts/normalized_strategy_research.py",
        "server/ai_runtime/strategy_research_support.py",
        "server/ai_runtime/strategy_research_privacy.py",
        "server/services/ai_shadow/ai_shadow_research_baseline.py",
        "server/persistence/research_paper_books.py",
        "server/persistence/ai_shadow_research_qualification_promotion.py",
    )
    hashes = {
        name: hashlib.sha256((root / name).read_bytes()).hexdigest() for name in paths
    }
    payload = {
        "files": hashes,
        "python": platform.python_version(),
        "pandas": pd.__version__,
        "numpy": np.__version__,
        "pyarrow": pa.__version__,
    }
    return {**payload, "fingerprint": content_fingerprint(payload)}


class ResearchObservationService:
    def __init__(self, db: Any, *, clock: Callable[[], datetime] | None = None) -> None:
        self.db = db
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.repository = ResearchObservationsRepository(db.path, clock=self.clock)
        self.objects = ContentAddressedObjectStore(
            db.path.resolve().parent / "research" / "objects"
        )

    async def source_inputs(self, source_backtest_result_id: int) -> dict[str, Any]:
        """Describe a saved candidate for an explicitly selected forward warmup."""
        row = await self.db.get_backtest_result(source_backtest_result_id)
        if row is None:
            raise ValueError("observation_source_not_found")
        source = await asyncio.to_thread(
            load_research_observation_source,
            row,
            self.objects,
            allow_unbound_dataset=True,
        )
        return {
            "source_backtest_result_id": source_backtest_result_id,
            **{
                key: source[key]
                for key in ("strategy_kind", "instruments", "minimum_bars")
            },
        }

    async def start(
        self,
        *,
        request_id: str,
        source_backtest_result_id: int,
        horizon_sessions: int,
        max_symbol_weight: Decimal,
        max_gross_weight: Decimal,
        health_policy: Mapping[str, Any] | None = None,
        forward_dataset_id: str | None = None,
        resource_limits: Mapping[str, int] | None = None,
        authorization_binding: Mapping[str, Any] | None = None,
        entry_board_policy: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not 1 <= horizon_sessions <= 60 or any(
            not value.is_finite() or not 0 < value <= 1
            for value in (max_symbol_weight, max_gross_weight)
        ):
            raise ValueError("observation_policy_invalid")
        request = {
            "source_backtest_result_id": source_backtest_result_id,
            "horizon_sessions": horizon_sessions,
            "max_symbol_weight": str(max_symbol_weight),
            "max_gross_weight": str(max_gross_weight),
        }
        if health_policy is not None:
            request["health_policy"] = validate_forward_observation_health_policy(
                health_policy
            )
        if forward_dataset_id is not None:
            request["forward_dataset_id"] = forward_dataset_id
        if resource_limits is not None:
            request["resource_limits"] = dict(resource_limits)
        if authorization_binding is not None:
            request["authorization_binding"] = dict(authorization_binding)
            from server.services.account.account_board_permissions import (
                validate_entry_board_policy,
            )

            request["entry_board_policy"] = validate_entry_board_policy(
                entry_board_policy
            )
        elif entry_board_policy is not None:
            raise ValueError("observation_entry_board_policy_requires_authorization")
        identity = str(
            uuid5(NAMESPACE_URL, f"karkinos:research-observation:{request_id}")
        )
        fingerprint = content_fingerprint(request)
        replay = self.repository.get_operation(
            observation_id=identity,
            request_id=request_id,
            kind="start",
            request_fingerprint=fingerprint,
        )
        if replay is not None:
            return replay
        row = await self.db.get_backtest_result(source_backtest_result_id)
        if row is None:
            raise ValueError("observation_source_not_found")
        source = await asyncio.to_thread(
            load_research_observation_source,
            row,
            self.objects,
            allow_unbound_dataset=forward_dataset_id is not None,
        )
        scope = observation_deployment_scope(source)
        if len(source["instruments"]) > (10_000 if scope else 50):
            raise ValueError("observation_universe_budget_exceeded")
        if forward_dataset_id is not None:
            source["forward_input"] = await asyncio.to_thread(
                bind_observation_forward_input,
                self.objects,
                source,
                forward_dataset_id,
                now=self.clock(),
                calendar_reader=self._calendar,
            )
        limits = (
            {
                "max_dataset_rows": 20_000_000,
                "max_instruments": 10_000,
                "max_paper_sessions": 2000,
            }
            if scope
            else None
        )
        if resource_limits is not None:
            if (
                not scope
                or set(resource_limits) != set(limits)
                or any(
                    type(value) is not int or not 1 <= value <= limits[key]
                    for key, value in resource_limits.items()
                )
            ):
                raise ValueError("observation_resource_limits_invalid")
            limits = dict(resource_limits)
        universe = source["instruments"]
        if scope:
            binding = observation_input_binding(source)
            from data.dataset.model import DatasetRef
            from data.dataset.reader import read_daily_bar_dataset

            seed_result = await asyncio.to_thread(
                read_daily_bar_dataset,
                self.objects,
                DatasetRef(self.objects.resolve_ref(binding["dataset_id"])),
            )
            seed = seed_result.snapshot
            if (
                len(seed.instruments) > limits["max_instruments"]
                or len(seed_result.bars) > limits["max_dataset_rows"]
                or len(seed_result.bars)
                + len(seed.instruments) * (horizon_sessions + 1)
                > limits["max_dataset_rows"]
            ):
                raise ValueError("observation_dataset_budget_exceeded")
            universe = [
                {"symbol": key.symbol, "instrument_type": key.instrument_type.value}
                for key in seed.instruments
            ]
        source["source_row_fingerprint"] = content_fingerprint(dict(row))
        # A fresh observation is a new, now-frozen derivative. Old backtests did
        # not bind these code bytes and are never retroactively certified.
        policy = {
            "policy_id": _POLICY_ID,
            "scope": "independent_target_shadow",
            "decision_actor": (
                "standing_simulation_policy"
                if authorization_binding.get("authority_kind") == "simulation"
                else "standing_publication_grant"
            )
            if authorization_binding
            else "human_command",
            **request,
            "forecast_policy_id": FORECAST_POLICY_ID,
            "portfolio_policy_id": FORMULA_PORTFOLIO_POLICY_ID
            if scope
            else RESEARCH_TARGET_POLICY_ID,
            "risk_policy_id": TARGET_LIMITS_POLICY_ID,
            "outcome_policy_id": FORWARD_TARGET_OUTCOME_POLICY_ID,
            "concurrency_limit": 20,
            "max_dataset_rows": limits["max_dataset_rows"] if limits else 200_000,
            **({"resource_limits": limits, "deployment_scope": scope} if scope else {}),
            "entry_weight": source["entry_target_weight"],
            "contains_fills": False,
            "account_authority": False,
        }
        return self.repository.start(
            observation_id=identity,
            request_id=request_id,
            request_fingerprint=fingerprint,
            source_backtest_result_id=source_backtest_result_id,
            source=source,
            code_binding=observation_code_binding(),
            policy=policy,
            universe=universe,
            max_active_observations=20,
        )

    @daily_bar_dataset_read_scope(join_existing=True)
    def advance(
        self,
        observation_id: str,
        *,
        request_id: str,
        expected_version: int,
        dataset_id: str,
        automation_generation: str | None = None,
        automation_stop_requested: Callable[[], bool] | None = None,
        automation_publication_deadline: datetime | None = None,
    ) -> dict[str, Any]:
        fingerprint = content_fingerprint(
            {
                "expected_version": expected_version,
                "dataset_id": dataset_id,
                **(
                    {
                        "automation_generation": automation_generation,
                        "automation_publication_deadline": (
                            automation_publication_deadline.isoformat()
                            if automation_publication_deadline is not None
                            else None
                        ),
                    }
                    if automation_generation is not None
                    else {}
                ),
            }
        )
        replay = self.repository.get_operation(
            observation_id=observation_id,
            request_id=request_id,
            kind="advance",
            request_fingerprint=fingerprint,
        )
        if replay is not None:
            return replay
        observation = self.repository.get(observation_id)
        if observation is None:
            raise ValueError("observation_not_found")
        if observation["version"] != expected_version:
            raise ValueError("observation_version_conflict")
        now = self.clock()
        source = observation["source"]
        policy = observation["policy"]
        outcomes: list[dict[str, Any]] = []
        publication = None
        deadline = None
        blocker = None
        market_as_of = None
        data_available = False
        try:
            from server.contracts.research_observation_automation import (
                require_current_simulation_authorization,
            )

            require_current_simulation_authorization(self.db, policy, now=now)
            if observation["code_binding"] != observation_code_binding():
                raise ValueError("observation_code_changed")
            input_start = date.fromisoformat(
                observation_input_binding(source)["start_date"]
            )
            calendar = self._calendar(input_start, now)
            market_as_of = latest_closed_session(calendar, now=now)
            result = read_research_observation_dataset(
                self.objects,
                dataset_id,
                instruments=tuple(
                    InstrumentKey.from_values(item["symbol"], item["instrument_type"])
                    for item in observation["universe"]
                ),
                start_date=input_start,
                now=now,
                calendar_rows=calendar,
                minimum_bars=source["minimum_bars"],
                deployment_scope=observation_deployment_scope(source),
                membership_after=date.fromisoformat(
                    observation_input_binding(source)["end_date"]
                ),
            )
            if len(result.bars) > policy["max_dataset_rows"]:
                raise ValueError("observation_dataset_budget_exceeded")
            if "forward_input" in source:
                require_observation_dataset_prefix(
                    self.objects, source, result.snapshot, verified_parent=result
                )
            decision_session = market_as_of
            outcomes = self._outcomes(
                observation, result, dataset_id, now, decision_session
            )
            data_available = True
            if observation["lifecycle"] == "paused":
                blocker = {"code": "observation_publication_paused"}
            elif any(
                item["decision_session"] == decision_session.isoformat()
                for item in observation["publications"]
            ):
                blocker = {"code": "observation_session_already_published"}
            else:
                try:
                    reference_session, end_session = observation_outcome_sessions(
                        calendar,
                        published_at=now,
                        horizon_sessions=policy["horizon_sessions"],
                        now=now,
                    )
                except ValueError as exc:
                    if str(exc) != "observation_calendar_horizon_missing":
                        raise
                    next_year = self.db.get_market_calendar_snapshot_sync(
                        exchange="SSE", year=now.astimezone(_SHANGHAI).year + 1
                    )
                    if next_year is None:
                        raise
                    calendar.append(next_year)
                    reference_session, end_session = observation_outcome_sessions(
                        calendar,
                        published_at=now,
                        horizon_sessions=policy["horizon_sessions"],
                        now=now,
                    )
                deadline = datetime.combine(reference_session, time(9, 30), _SHANGHAI)
                publication = self._publication(
                    observation,
                    result.bars,
                    dataset_id,
                    decision_session,
                    reference_session,
                    end_session,
                    result.snapshot,
                    now,
                )
                publication["payload"]["calculation_started_at"] = now.isoformat()
                if automation_generation is not None:
                    publication["payload"]["publication_actor"] = "local_schedule"
                    publication["payload"]["automation_generation"] = (
                        automation_generation
                    )
                publication["payload"]["calendar_binding"] = [
                    {
                        key: row.get(key)
                        for key in (
                            "exchange",
                            "year",
                            "source_fingerprint",
                            "fetched_at",
                            "official_source_fingerprint",
                            "official_verified_at",
                        )
                    }
                    for row in calendar
                ]
                publication["payload"]["outcome_calendar_days"] = [
                    {"date": day["date"], "is_trading_day": day["is_trading_day"]}
                    for row in calendar
                    for day in row.get("days", json.loads(row.get("days_json") or "[]"))
                    if decision_session.isoformat()
                    <= day["date"]
                    <= end_session.isoformat()
                ]
        except ValueError as exc:
            blocker = {"code": str(exc)}
        health_decision = None
        if policy.get("health_policy") is not None:
            health_decision = evaluate_forward_observation_health(
                publications=observation["publications"],
                outcomes=[*observation["outcomes"], *outcomes],
                policy=policy["health_policy"],
                evaluated_at=now,
                market_as_of=market_as_of,
                data_available=data_available,
            )
            health_decision.update(
                observation_id=observation_id,
                input_version=expected_version,
                source_fingerprint=content_fingerprint(source),
                code_fingerprint=observation["code_binding"]["fingerprint"],
                policy_fingerprint=content_fingerprint(policy),
                decision_actor="configured_rule",
            )
            if health_decision["action"] == "pause_observation":
                publication = None
                deadline = None
                blocker = {"code": "observation_health_rule_paused"}
        if (
            automation_generation is not None
            and publication is None
            and not outcomes
            and (health_decision or {}).get("action") != "pause_observation"
        ):
            # An automatic retry without new evidence belongs to operational
            # waiting state, not another immutable observation version/receipt.
            code = (blocker or {}).get("code")
            if code == "observation_session_already_published":
                code = "observation_automation_outcome_unavailable"
            raise ValueError(code or "observation_automation_no_new_work")
        return self.repository.advance(
            observation_id=observation_id,
            request_id=request_id,
            request_fingerprint=fingerprint,
            expected_version=expected_version,
            publication=publication,
            outcomes=outcomes,
            blocker=blocker,
            publication_deadline=deadline,
            computation_not_before=now,
            health_decision=health_decision,
            automation_generation=automation_generation,
            automation_stop_requested=automation_stop_requested,
            automation_publication_deadline=automation_publication_deadline,
        )

    def pause(
        self, observation_id: str, *, request_id: str, expected_version: int
    ) -> dict[str, Any]:
        return self.repository.pause(
            observation_id=observation_id,
            request_id=request_id,
            request_fingerprint=content_fingerprint(
                {"expected_version": expected_version}
            ),
            expected_version=expected_version,
        )

    def _calendar(self, start: date, now: datetime) -> list[dict[str, Any]]:
        year_now = now.astimezone(_SHANGHAI).year
        if year_now - start.year > 10:
            raise ValueError("observation_history_budget_exceeded")
        rows = []
        for year in range(start.year, year_now + 2):
            row = self.db.get_market_calendar_snapshot_sync(exchange="SSE", year=year)
            if row is not None:
                rows.append(row)
        return rows

    def _publication(
        self,
        observation,
        bars,
        dataset_id,
        decision_session,
        reference_session,
        end_session,
        snapshot=None,
        as_of: datetime | None = None,
    ):
        if observation_deployment_scope(observation["source"]) is not None:
            return self._portfolio_publication(
                observation,
                bars,
                dataset_id,
                decision_session,
                reference_session,
                end_session,
                snapshot=snapshot,
                as_of=as_of,
            )
        policy = observation["policy"]
        previous = {item["symbol"]: Decimal(0) for item in observation["universe"]}
        if observation["publications"]:
            previous = {
                symbol: Decimal(weight)
                for symbol, weight in observation["publications"][-1]["payload"][
                    "target_weights"
                ].items()
            }
        forecasts = build_observation_forecasts(
            observation["source"],
            bars,
            decision_session=decision_session,
            previous_targets=previous,
        )
        desired = dict(previous)
        for forecast in forecasts:
            if "desired_weight" in forecast:
                desired[forecast["symbol"]] = Decimal(forecast["desired_weight"])
            elif forecast["action"] == "enter":
                desired[forecast["symbol"]] = Decimal(policy["entry_weight"])
            elif forecast["action"] == "exit":
                desired[forecast["symbol"]] = Decimal(0)
        limits = {
            name: Decimal(policy[name])
            for name in ("max_symbol_weight", "max_gross_weight")
        }
        targets = build_research_target_weights(desired, **limits)
        risk = evaluate_target_limits(
            targets, frozen_universe=tuple(previous), **limits
        )
        if risk["status"] != "allowed":
            raise ValueError("observation_target_risk_blocked")
        return {
            "id": str(uuid5(NAMESPACE_URL, f"{observation['id']}:{decision_session}")),
            "decision_session": decision_session.isoformat(),
            "dataset_id": dataset_id,
            "payload": {
                "forecasts": forecasts,
                "previous_target_weights": {
                    key: str(value) for key, value in previous.items()
                },
                "desired_weights": {key: str(value) for key, value in desired.items()},
                "target_weights": {key: str(value) for key, value in targets.items()},
                "risk_decision": risk,
                "rebalance_weight_deltas": {
                    key: str(targets[key] - previous[key]) for key in targets
                },
                "reference_session": reference_session.isoformat(),
                "end_session": end_session.isoformat(),
                "horizon_sessions": policy["horizon_sessions"],
                "scope": "independent_target_shadow",
                "contains_fills": False,
            },
        }

    def _portfolio_publication(
        self,
        observation,
        bars,
        dataset_id,
        decision_session,
        reference_session,
        end_session,
        *,
        snapshot,
        as_of: datetime | None = None,
    ):
        from data.dataset.reader import (
            DatasetReaderError,
            dataset_cross_section_memberships,
            dataset_session_nontrading_instruments,
        )
        from domain.instrument import make_research_stock
        from server.ai_runtime.formula_dsl import (
            formula_requires_cross_section,
            formula_uses_exact_close_ratio,
        )
        from server.ai_runtime.formula_portfolio import (
            FormulaCrossSectionInputs,
            formula_session_input_blockers,
            formula_session_targets,
            prepare_formula_sessions,
        )
        from server.persistence.research_paper_books import ResearchPaperBooksRepository

        book = ResearchPaperBooksRepository(self.db.path, clock=self.clock).get(
            observation["id"]
        )
        if book is None:
            raise ValueError("observation_paper_book_required")
        if book["lifecycle"] != "active":
            raise ValueError("observation_paper_book_paused")
        if (
            date.fromisoformat(book["evaluation_start"]) <= decision_session
            and book["last_settled_session"] != decision_session.isoformat()
        ):
            raise ValueError("observation_paper_settlement_required")
        scope = observation_deployment_scope(observation["source"])
        universe_policy = scope["universe_policy"]
        eligible = [
            key.symbol for key in snapshot.instruments_for_session(decision_session)
        ]
        formula_ast = observation["source"]["formula_binding"]["formula_ast"]
        exact_close = formula_uses_exact_close_ratio(formula_ast)
        frames = {}
        for bar in bars:
            frames.setdefault(bar.instrument.symbol, []).append(
                {
                    "timestamp": bar.event_time,
                    "available_at": bar.available_at,
                    "captured_at": bar.captured_at,
                    "amount": float(
                        bar.amount if bar.amount is not None else bar.close * bar.volume
                    ),
                    **{
                        name: (
                            bar.close
                            if name == "close" and exact_close
                            else float(getattr(bar, name))
                        )
                        for name in ("open", "high", "low", "close", "volume")
                    },
                }
            )
        cross_section = None
        context_blocker = None
        if formula_requires_cross_section(formula_ast):
            try:
                memberships = dataset_cross_section_memberships(
                    self.objects, snapshot, as_of=as_of, deployment_scope=scope
                )
                cross_section = FormulaCrossSectionInputs(
                    declared_symbols=tuple(key.symbol for key in snapshot.instruments),
                    session_memberships={
                        day: tuple(key.symbol for key in members)
                        for day, members in memberships.items()
                    },
                    minimum_history_rows=int(
                        universe_policy.get("minimum_history_rows", 120)
                    ),
                    as_of=as_of,
                )
            except (DatasetReaderError, ValueError):
                context_blocker = "formula_cross_section_membership_unavailable"
        prepared = prepare_formula_sessions(
            formula_ast,
            {symbol: pd.DataFrame(rows) for symbol, rows in frames.items()},
            universe_size=len(snapshot.instruments),
            cross_section=cross_section,
        )
        input_blockers = tuple(
            dict.fromkeys(
                ([context_blocker] if context_blocker else [])
                + list(formula_session_input_blockers(prepared, decision_session))
            )
        )
        instruments = {
            Symbol(key.symbol): make_research_stock(key.symbol, key.symbol)
            for key in snapshot.instruments
        }
        costs, _ = resolve_paper_book_costs(
            self.db, book["policy"], (key.symbol for key in snapshot.instruments)
        )
        limits = {
            name: Decimal(observation["policy"][name])
            for name in ("max_symbol_weight", "max_gross_weight")
        }
        kwargs = dict(
            prepared=prepared,
            decision_session=decision_session,
            instruments=instruments,
            commission_calc=costs.commission_calc,
            eligible_symbols=[] if input_blockers else eligible,
            max_positions=4,
            max_symbol_weight=Decimal("0.25"),
            max_gross_weight=Decimal("0.97"),
            cash_buffer_ratio=Decimal("0.03"),
            minimum_history_rows=int(universe_policy.get("minimum_history_rows", 120)),
            slippage_bps=Decimal(
                str(book["policy"]["cost_assumptions"]["slippage_bps"])
            ),
            entry_board_policy=observation["policy"].get("entry_board_policy"),
            nontrading_symbols=[
                key.symbol
                for key in dataset_session_nontrading_instruments(
                    self.objects, snapshot
                ).get(decision_session, ())
            ],
        )
        state = book["state"]
        quantities = {
            symbol: Decimal(position["quantity"])
            for symbol, position in state["positions"].items()
        }
        decision = formula_session_targets(
            quantities=quantities,
            cash=Decimal(state["cash"]),
            equity=Decimal(state["equity"]),
            **kwargs,
        )
        universe = sorted(
            set(eligible)
            | {symbol for symbol, quantity in quantities.items() if quantity > 0}
        )
        targets = {
            symbol: decision["target_weights"].get(symbol, Decimal(0))
            for symbol in universe
        }
        action_targets = {
            symbol: targets[symbol]
            for symbol in [*decision["exit_symbols"], *decision["selected_entries"]]
        }
        previous = {
            symbol: Decimal(state["positions"].get(symbol, {}).get("market_value", "0"))
            / Decimal(state["equity"])
            for symbol in universe
        }
        risk = evaluate_target_limits(targets, frozen_universe=universe, **limits)
        if risk["status"] != "allowed":
            raise ValueError("observation_target_risk_blocked")
        # Freeze the executable simple comparator at the same first actual target.
        baseline_prepared = {
            symbol: frame.assign(entry=True, exit=False)
            for symbol, frame in prepared.items()
        }
        baseline = formula_session_targets(
            quantities={},
            cash=Decimal(book["initial_cash"]),
            equity=Decimal(book["initial_cash"]),
            **{
                **kwargs,
                "prepared": baseline_prepared,
                "eligible_symbols": eligible,
            },
        )
        return {
            "id": str(uuid5(NAMESPACE_URL, f"{observation['id']}:{decision_session}")),
            "decision_session": decision_session.isoformat(),
            "dataset_id": dataset_id,
            "payload": {
                "forecasts": decision["forecasts"],
                "previous_target_weights": {
                    key: str(value) for key, value in previous.items()
                },
                "desired_weights": {key: str(value) for key, value in targets.items()},
                "target_weights": {
                    key: str(value) for key, value in action_targets.items()
                },
                "rebalance_weight_deltas": {
                    key: str(value - previous[key]) for key, value in targets.items()
                },
                "risk_decision": risk,
                "reference_session": reference_session.isoformat(),
                "end_session": end_session.isoformat(),
                "horizon_sessions": observation["policy"]["horizon_sessions"],
                "scope": "independent_paper_portfolio",
                **(
                    {"entry_input_blockers": list(input_blockers)}
                    if input_blockers
                    else {}
                ),
                "contains_fills": False,
                "portfolio_policy_id": FORMULA_PORTFOLIO_POLICY_ID,
                "entry_board_policy": observation["policy"].get("entry_board_policy"),
                "paper_book_binding": {
                    "book_id": book["id"],
                    "version": book["version"],
                },
                "allocation": {
                    key: (
                        {symbol: str(amount) for symbol, amount in value.items()}
                        if key in {"entry_quantities", "purchase_costs"}
                        else value
                    )
                    for key, value in decision.items()
                    if key not in {"target_weights", "forecasts"}
                },
                "benchmark_target_weights": {
                    key: str(value) for key, value in baseline["target_weights"].items()
                },
            },
        }

    @staticmethod
    def _outcomes(observation, result, dataset_id, now, decision_session):
        measured = {item["publication_id"] for item in observation["outcomes"]}
        outcomes = []
        for publication in observation["publications"]:
            payload = publication["payload"]
            end = date.fromisoformat(payload["end_session"])
            if publication["id"] in measured or end > decision_session:
                continue
            outcome = evaluate_forward_target_outcome(
                publication_at=datetime.fromisoformat(publication["published_at"]),
                reference_session=date.fromisoformat(payload["reference_session"]),
                end_session=end,
                target_weights={
                    key: Decimal(value)
                    for key, value in (
                        payload["desired_weights"]
                        if payload.get("portfolio_policy_id")
                        == FORMULA_PORTFOLIO_POLICY_ID
                        else payload["target_weights"]
                    ).items()
                },
                bars=result.bars,
                evaluated_at=now,
            )
            if outcome["status"] == "measured":
                outcome["corporate_action_evidence"] = result.corporate_action_evidence
                outcomes.append(
                    {
                        "publication_id": publication["id"],
                        "horizon": payload["horizon_sessions"],
                        "dataset_id": dataset_id,
                        "payload": outcome,
                    }
                )
        return outcomes
