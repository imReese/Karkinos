"""Policy commands and human-only promotion workflow."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from server.ai_runtime.contracts import content_fingerprint
from server.contracts.ai_shadow_research_automation import (
    SHADOW_RESEARCH_ACCOUNT_BOUND_POLICY_CONFIRMATION,
    SHADOW_RESEARCH_API_SCHEMA,
    SHADOW_RESEARCH_CAPITAL_MODE_ACCOUNT_BOUND,
    SHADOW_RESEARCH_CAPITAL_MODE_NORMALIZED_NOTIONAL,
    SHADOW_RESEARCH_LEGACY_BOUNDED_POLICY_CONFIRMATION,
    SHADOW_RESEARCH_MAX_CANDIDATES,
    SHADOW_RESEARCH_MAX_PROVIDER_CALLS,
    SHADOW_RESEARCH_PAUSE_CONFIRMATION,
    SHADOW_RESEARCH_POLICY_CONFIRMATION,
    SHADOW_RESEARCH_POLICY_ID,
    SHADOW_RESEARCH_RUNTIME_CONTRACT,
    SHADOW_RESEARCH_TIMEZONE,
    SHADOW_RESEARCH_TOKEN_BUDGET_MODE_LEGACY_BOUNDED,
    SHADOW_RESEARCH_TOKEN_BUDGET_MODE_UNBOUNDED,
    ShadowResearchPolicy,
    ShadowResearchRejected,
)
from server.contracts.ai_shadow_research_qualification import (
    public_promotion_decision_projection,
)
from server.projections.ai_shadow_research import (
    project_shadow_research_candidate_status,
)
from server.projections.normalized_research_recommendation import (
    is_valid_normalized_research_recommendation,
)
from server.services.ai_shadow.ai_shadow_research_daily_artifacts import (
    build_daily_strategy_promotion_binding,
)
from server.services.ai_shadow.ai_shadow_research_qualification_support import (
    latest_qualification_attempt as read_latest_qualification_attempt,
)
from server.services.research.strategy_promotion_support import (
    AI_SHADOW_QUALIFICATION_READINESS_SCHEMA,
    STRATEGY_PROMOTION_SCHEMA_VERSION,
    lifecycle_metadata,
    resolve_ai_shadow_qualification_promotion_evidence,
)

if TYPE_CHECKING:
    from server.db import AppDatabase
    from server.services.ai_shadow.ai_shadow_research_daily_artifacts import (
        DailyStrategyArtifactStore,
    )


def simulation_validation_defaults(now: datetime, db=None) -> dict[str, Any]:
    """A non-authorizing proposal independent of accounts and private balances."""
    from datetime import timedelta

    from server.ai_runtime.formula_dsl import CANONICAL_COST_MODEL_REFERENCE
    from server.ai_runtime.strategy_research_privacy import NORMALIZED_RESEARCH_NOTIONAL
    from server.contracts.research_observation_automation import (
        SIMULATION_VALIDATION_SCHEMA,
    )
    from server.services.account.account_board_permissions import (
        freeze_entry_board_policy,
    )
    from server.services.market.market_universe_truth import (
        MarketUniversePolicy,
        market_deployment_scope,
    )
    from server.services.research.forward_window import (
        forward_window,
        next_start,
        required_sessions,
    )

    today = now.astimezone(SHADOW_RESEARCH_TIMEZONE).date()
    scope = market_deployment_scope(MarketUniversePolicy())
    board = freeze_entry_board_policy(None, today.isoformat())
    profile = {
        "method": "paired_moving_block_bootstrap.v1",
        "minimum_observations": 60,
        "block_length": 5,
        "minimum_effective_blocks": 10,
        "bootstrap_samples": 100_000,
        "significance_level": "0.05",
        "minimum_net_excess": "0",
        "decision_checkpoint": (today + timedelta(days=120)).isoformat(),
        "checkpoint_interval_days": 120,
    }
    if db is not None and hasattr(db, "get_market_calendar_snapshot_sync"):
        plan = forward_window(
            db,
            start=next_start(now),
            checkpoint=today + timedelta(days=120),
            minimum=required_sessions(profile),
        )
        if plan["earliest_verified_checkpoint"]:
            profile["decision_checkpoint"] = plan["earliest_verified_checkpoint"]
    return {
        "schema_version": SIMULATION_VALIDATION_SCHEMA,
        "enabled": False,
        "authorization": "",
        "strategy_family": "formula",
        "deployment_scope": scope,
        "deployment_scope_fingerprint": scope["deployment_scope_fingerprint"],
        "initial_cash": str(NORMALIZED_RESEARCH_NOTIONAL),
        "cost_model_reference": CANONICAL_COST_MODEL_REFERENCE,
        "entry_board_policy": board,
        "risk_limits": {
            "max_positions": 4,
            "max_symbol_weight": "0.30",
            "max_gross_weight": "0.97",
            "max_drawdown": "0.30",
        },
        "statistical_policy": profile,
        "statistical_policy_fingerprint": content_fingerprint(profile),
        "max_final_tests": 1,
        "total_error_budget": "0.05",
        "max_concurrent_candidates": 1,
        "expires_at": (now + timedelta(days=365)).isoformat(),
        "updated_by": "human:owner",
    }


def _simulation_policy_semantics(value):
    from copy import deepcopy
    from decimal import Decimal, InvalidOperation

    from server.contracts.recommendation_publication import publication_time

    result = deepcopy(
        {
            key: item
            for key, item in value.items()
            if key
            not in {
                "generation",
                "created_at",
                "updated_at",
                "statistical_policy_fingerprint",
            }
        }
    )
    for container, names in (
        (result, ("initial_cash", "total_error_budget")),
        (
            result.get("risk_limits", {}),
            ("max_drawdown", "max_gross_weight", "max_symbol_weight"),
        ),
        (
            result.get("statistical_policy", {}),
            ("significance_level", "minimum_net_excess"),
        ),
    ):
        for key in names:
            if key in container:
                try:
                    container[key] = format(
                        Decimal(str(container[key])).normalize(), "f"
                    )
                except InvalidOperation:
                    pass
    if result.get("expires_at"):
        result["expires_at"] = publication_time(result["expires_at"]).isoformat()
    return result


def _qualification_status(
    db: Any,
    *,
    daily_selections: list[dict[str, Any]],
    daily_backups: list[dict[str, Any]],
    qualification_runs: list[dict[str, Any]],
) -> dict[str, Any]:
    """Project qualification only from the current verified artifact pair."""
    latest_selection = daily_selections[0] if daily_selections else None
    latest_backup = daily_backups[0] if daily_backups else None
    latest_qualification_attempt = None
    daily_winner_candidate_id = None
    daily_research_winner_candidate_id = None
    current_source_pair_verified = bool(
        latest_selection
        and latest_backup
        and latest_selection.get("integrity_status") == "verified"
        and latest_backup.get("verification_status") == "verified"
        and latest_backup.get("run_id") == latest_selection.get("run_id")
        and latest_selection.get("run_id")
        and latest_selection.get("market_date")
        and latest_selection.get("selection_id")
        and latest_selection.get("selection_fingerprint")
        and latest_backup.get("artifact_fingerprint")
    )
    if (
        current_source_pair_verified
        and latest_selection.get("status") == "winner_selected"
    ):
        daily_winner_candidate_id = latest_selection.get("winner_candidate_id")
    if current_source_pair_verified:
        latest_qualification_attempt = read_latest_qualification_attempt(
            db,
            source_run_id=str(latest_selection.get("run_id") or ""),
            market_date=str(latest_selection.get("market_date") or ""),
            source_selection_id=str(latest_selection.get("selection_id") or ""),
            source_selection_fingerprint=str(
                latest_selection.get("selection_fingerprint") or ""
            ),
            source_backup_fingerprint=str(
                latest_backup.get("artifact_fingerprint") or ""
            ),
        )
        research_recommendation = latest_selection.get("research_recommendation")
        if (
            isinstance(research_recommendation, Mapping)
            and is_valid_normalized_research_recommendation(research_recommendation)
            and research_recommendation.get("status")
            == "best_available_for_further_research"
            and research_recommendation.get("account_qualified") is False
            and research_recommendation.get("promotion_eligible") is False
            and research_recommendation.get("authority_effect") == "none"
        ):
            daily_research_winner_candidate_id = research_recommendation.get(
                "research_winner_candidate_id"
            )
    latest_qualification = (
        next(
            (
                item
                for item in qualification_runs
                if item.get("source_run_id") == latest_selection.get("run_id")
                and item.get("market_date") == latest_selection.get("market_date")
                and item.get("source_selection_id")
                == latest_selection.get("selection_id")
                and item.get("source_selection_fingerprint")
                == latest_selection.get("selection_fingerprint")
                and item.get("source_backup_fingerprint")
                == latest_backup.get("artifact_fingerprint")
            ),
            None,
        )
        if current_source_pair_verified
        else None
    )
    if latest_qualification is not None:
        latest_qualification_attempt = None
    winner_qualification_candidate_id = (
        latest_qualification.get("winner_qualification_candidate_id")
        if latest_qualification
        else None
    )
    account_qualification_status = (
        {
            "completed": "passed",
            "blocked": "blocked",
            "failed": "failed",
            "running": "running",
        }.get(str(latest_qualification.get("status") or ""), "not_evaluated")
        if latest_qualification
        else (
            str(latest_qualification_attempt["status"])
            if latest_qualification_attempt is not None
            else (
                "not_evaluated"
                if daily_research_winner_candidate_id
                else "not_applicable"
            )
        )
    )
    research_outcome = {
        "status": (
            "new_candidate_available_for_human_review"
            if daily_winner_candidate_id
            else (
                "best_available_formula_for_further_research"
                if daily_research_winner_candidate_id
                else "no_new_candidate_current_strategy_unchanged"
            )
        ),
        "new_candidate_winner_id": daily_winner_candidate_id,
        "research_winner_candidate_id": daily_research_winner_candidate_id,
        "account_qualification_status": account_qualification_status,
        "qualification_run_id": (
            latest_qualification.get("qualification_run_id")
            if latest_qualification
            else None
        ),
        "winner_qualification_candidate_id": (winner_qualification_candidate_id),
        "incumbent_strategy_policy": (
            "leave_current_human_approved_strategy_unchanged"
        ),
        "incumbent_strategy_state_changed": False,
        "daily_trading_decision_status": "not_evaluated",
        "implies_daily_trading_no_action": False,
    }
    return {
        "latest_qualification_attempt": latest_qualification_attempt,
        "research_outcome": research_outcome,
        "qualification_runs": qualification_runs,
        "daily_research_winner_candidate_id": daily_research_winner_candidate_id,
        "daily_selections": daily_selections,
    }


def _current_candidate_statuses(
    store: Any, candidates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Revoke current claims without editing the stored comparison snapshots."""
    projected = [project_shadow_research_candidate_status(row) for row in candidates]
    result_ids = {
        result_id
        for row in projected
        for key in ("baseline_result_id", "candidate_result_id")
        if type(result_id := row.get(key)) is int and result_id > 0
    }
    invalidations: dict[int, dict[str, Any] | None] = {
        result_id: {"status": "unavailable", "result_id": result_id}
        for result_id in result_ids
    }
    reader = getattr(store, "get_backtest_evidence_invalidations", None)
    if callable(reader):
        invalidations = reader(sorted(result_ids))
    for row in projected:
        facts = {
            key: invalidations[result_id]
            for key in ("baseline_result_id", "candidate_result_id")
            if type(result_id := row.get(key)) is int
            and result_id in invalidations
            and invalidations[result_id] is not None
        }
        row["evidence_invalidation"] = (
            {
                "status": (
                    "unavailable"
                    if any(
                        not isinstance(fact, Mapping)
                        or fact.get("status")
                        not in {"invalidated", "fingerprint_mismatch"}
                        for fact in facts.values()
                    )
                    else "invalidated"
                ),
                "sources": facts,
            }
            if facts
            else None
        )
        if not facts:
            continue
        row["status"] = "failed_closed"
        row["recommendation"] = "reject"
        row["promotion_status"] = "blocked_by_evidence"
        comparison = row["comparison"]
        for key in ("baseline", "candidate", "deltas"):
            comparison.pop(key, None)
        comparison["failure_code"] = "backtest_evidence_unusable"
        comparison["account_qualification_status"] = "blocked"
        for key in ("research_gate", "promotion_gate"):
            comparison[key] = {
                "status": "blocked",
                "blockers": ["backtest_evidence_unusable"],
            }
    return projected


def _current_daily_selections(
    store: Any,
    selections: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    known_sources = {(row.get("run_id"), row.get("candidate_id")) for row in candidates}
    unusable_sources = {
        (row.get("run_id"), row.get("candidate_id"))
        for row in candidates
        if row.get("evidence_invalidation")
    }
    projected = []
    for saved in selections:
        selection = dict(saved)
        recommendation = selection.get("research_recommendation") or {}
        source_ids = (
            selection.get("winner_candidate_id"),
            recommendation.get("research_winner_candidate_id"),
        )
        for candidate_id in source_ids:
            identity = (selection.get("run_id"), candidate_id)
            if not candidate_id or identity in known_sources:
                continue
            try:
                source = store.get_candidate(str(candidate_id))
                current = _current_candidate_statuses(store, [source])[0]
                if current.get("run_id") != identity[0] or current.get(
                    "evidence_invalidation"
                ):
                    unusable_sources.add(identity)
            except LookupError:
                unusable_sources.add(identity)
            known_sources.add(identity)
        if any(
            (selection.get("run_id"), candidate_id) in unusable_sources
            for candidate_id in source_ids
        ):
            selection.update(
                integrity_status="source_invalidated",
                status="no_selection",
                winner_candidate_id=None,
                research_recommendation=None,
                blockers=[
                    *selection.get("blockers", []),
                    "backtest_evidence_unusable",
                ],
            )
        projected.append(selection)
    return projected


class AiShadowResearchCommandsMixin:
    _db: AppDatabase
    _daily_artifacts: DailyStrategyArtifactStore

    def publication_service(self):
        from server.services.decision.recommendation_publication import (
            RecommendationPublicationService,
        )

        return RecommendationPublicationService(
            self._db,
            self._store,
            now=getattr(self, "_now", None),
            state=getattr(self, "_state", None),
        )

    def get_publication_policy(self) -> dict[str, Any]:
        return self.publication_service().status()

    def preview_publication_policy(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
        return self.publication_service().preview(inputs)

    def update_publication_policy(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
        return self.publication_service().update(inputs)

    def get_policy(self) -> ShadowResearchPolicy:
        stored = self._db.get_automation_policy_sync(SHADOW_RESEARCH_POLICY_ID)
        return ShadowResearchPolicy.from_mapping(stored)

    def update_policy(self, patch: Mapping[str, Any]) -> dict[str, Any]:
        current = self.get_policy().to_dict()
        merged = {**current, **dict(patch)}
        simulation_change = patch.get("simulation_validation") is not None
        expected_simulation_generation = None
        if (
            patch.get("simulation_validation") is None
            and current.get("simulation_validation") is not None
        ):
            merged["simulation_validation"] = current["simulation_validation"]
        if patch.get("simulation_validation") is not None:
            from decimal import Decimal
            from uuid import uuid4

            from server.contracts.research_observation_automation import (
                validate_simulation_validation_policy,
            )
            from server.services.market.market_universe_truth import (
                MarketUniversePolicy,
                market_deployment_scope,
            )

            previous = current.get("simulation_validation") or {}
            proposed = dict(patch["simulation_validation"])
            expected_simulation_generation = proposed.pop(
                "expected_generation", proposed.get("generation")
            )
            defaults = simulation_validation_defaults(self._now(), self._db)
            simulation = {**defaults, **previous, **proposed}
            proposed_profile = proposed.get("statistical_policy", {})
            previous_profile = previous.get("statistical_policy", {})
            if "schema_version" in proposed_profile:
                # A frozen profile is complete: legacy rolling-checkpoint
                # defaults must not leak into a one-shot evaluation.
                simulation["statistical_policy"] = dict(proposed_profile)
            else:
                simulation["statistical_policy"] = {
                    **(
                        {}
                        if "schema_version" in previous_profile
                        else defaults["statistical_policy"]
                    ),
                    **previous_profile,
                    **proposed_profile,
                }
            simulation["statistical_policy_fingerprint"] = content_fingerprint(
                simulation["statistical_policy"]
            )
            if "significance_level" not in proposed.get("statistical_policy", {}) and (
                not previous.get("statistical_policy", {}).get("significance_level")
                or "max_final_tests" in proposed
                or "total_error_budget" in proposed
            ):
                if (
                    type(simulation["max_final_tests"]) is not int
                    or simulation["max_final_tests"] < 1
                ):
                    raise ValueError("simulation_final_test_budget_invalid")
                simulation["statistical_policy"]["significance_level"] = str(
                    Decimal(str(simulation["total_error_budget"]))
                    / simulation["max_final_tests"]
                )
                simulation["statistical_policy_fingerprint"] = content_fingerprint(
                    simulation["statistical_policy"]
                )
            # Renewing a policy must not reset its already spent final-test budget.
            simulation["grant_id"] = previous.get("grant_id") or str(uuid4())
            delivery_fields = {"generation", "created_at", "updated_at"}
            semantic = {k: v for k, v in simulation.items() if k not in delivery_fields}
            prior_semantic = {
                k: v for k, v in previous.items() if k not in delivery_fields
            }
            simulation = {
                **semantic,
                "generation": str(uuid4()),
            }
            simulation = validate_simulation_validation_policy(simulation)
            if previous and _simulation_policy_semantics(
                semantic
            ) == _simulation_policy_semantics(prior_semantic):
                simulation = {**prior_semantic, "generation": previous["generation"]}
            elif simulation["enabled"]:
                from server.services.research.forward_window import (
                    next_start,
                    require_forward_capacity,
                )

                require_forward_capacity(
                    self._db,
                    start=next_start(self._now()),
                    profile=simulation["statistical_policy"],
                )
            if simulation["enabled"] and simulation[
                "deployment_scope"
            ] != market_deployment_scope(
                MarketUniversePolicy.from_dict(
                    simulation["deployment_scope"]["universe_policy"]
                )
            ):
                raise ValueError("simulation_scope_invalid")
            merged["simulation_validation"] = simulation
        merged["token_budget_mode"] = (
            SHADOW_RESEARCH_TOKEN_BUDGET_MODE_UNBOUNDED
            if merged.get("daily_token_budget") is None
            else SHADOW_RESEARCH_TOKEN_BUDGET_MODE_LEGACY_BOUNDED
        )
        enabled = bool(merged.get("enabled", False))
        confirmation = str(merged.pop("confirmation", "") or "")
        if enabled:
            if merged.get("daily_token_budget") is not None:
                if confirmation != SHADOW_RESEARCH_LEGACY_BOUNDED_POLICY_CONFIRMATION:
                    raise PermissionError(
                        "bounded daily token policy requires exact legacy authorization"
                    )
                merged["authorization"] = (
                    SHADOW_RESEARCH_LEGACY_BOUNDED_POLICY_CONFIRMATION
                )
            else:
                expected_confirmation = (
                    SHADOW_RESEARCH_ACCOUNT_BOUND_POLICY_CONFIRMATION
                    if merged.get("research_capital_mode")
                    == SHADOW_RESEARCH_CAPITAL_MODE_ACCOUNT_BOUND
                    else SHADOW_RESEARCH_POLICY_CONFIRMATION
                )
                if confirmation != expected_confirmation:
                    raise PermissionError(
                        "standing shadow research requires exact owner authorization"
                    )
                merged["authorization"] = expected_confirmation
        else:
            if confirmation != SHADOW_RESEARCH_PAUSE_CONFIRMATION:
                raise PermissionError(
                    "pausing shadow research requires exact confirmation"
                )
            merged["authorization"] = ""
        policy = ShadowResearchPolicy.from_mapping(merged)
        saved = self._save_research_policy(
            policy.to_dict(),
            simulation_change=simulation_change,
            expected_generation=expected_simulation_generation,
        )
        return {
            **ShadowResearchPolicy.from_mapping(saved).to_dict(),
            "created_at": saved.get("created_at"),
            "updated_at": saved.get("updated_at"),
        }

    def qualification_status(self) -> dict[str, Any]:
        """Read current qualification evidence without publication eligibility."""
        daily_selections = _current_daily_selections(
            self._store,
            self._daily_artifacts.list_selections(limit=20),
            [],
        )
        daily_backups = self._daily_artifacts.list_backups(limit=20)
        qualification_runs = self._store.list_public_qualification_runs(limit=20)
        return _qualification_status(
            self._db,
            daily_selections=daily_selections,
            daily_backups=daily_backups,
            qualification_runs=qualification_runs,
        )

    def status(self) -> dict[str, Any]:
        policy = self.get_policy()
        runs = self._store.list_runs(limit=20)
        candidates = _current_candidate_statuses(
            self._store, self._store.list_candidates(limit=50)
        )
        daily_selections = _current_daily_selections(
            self._store,
            self._daily_artifacts.list_selections(limit=20),
            candidates,
        )
        daily_backups = self._daily_artifacts.list_backups(limit=20)
        superseded_daily_selections = self._daily_artifacts.list_superseded_selections(
            limit=20
        )
        superseded_daily_backups = self._daily_artifacts.list_superseded_backups(
            limit=20
        )
        qualification_runs = self._store.list_public_qualification_runs(limit=20)
        qualification_candidates = [
            candidate
            for qualification_run in qualification_runs
            for candidate in self._store.list_public_qualification_candidates(
                str(qualification_run["qualification_run_id"])
            )
        ]
        qualification_approvals = [
            approval
            for candidate in qualification_candidates
            if (
                approval := self._store.get_qualification_approval(
                    str(candidate["qualification_candidate_id"])
                )
            )
            is not None
        ]
        latest_market_date = runs[0]["market_date"] if runs else None
        kill_switch = self._kill_switch()
        qualification = _qualification_status(
            self._db,
            daily_selections=daily_selections,
            daily_backups=daily_backups,
            qualification_runs=qualification_runs,
        )
        latest_qualification_attempt = qualification["latest_qualification_attempt"]
        research_outcome = qualification["research_outcome"]
        daily_winner_candidate_id = research_outcome["new_candidate_winner_id"]
        daily_research_winner_candidate_id = qualification[
            "daily_research_winner_candidate_id"
        ]
        provider_call_window = self._provider_call_window_status()
        now_reader = getattr(self, "_now", None)
        observed_at = (
            now_reader() if callable(now_reader) else datetime.now(timezone.utc)
        )
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            observed_at = observed_at.replace(tzinfo=timezone.utc)
        local_date = observed_at.astimezone(SHADOW_RESEARCH_TIMEZONE).date().isoformat()
        activity_reader = getattr(self._store, "provider_activity_for_local_date", None)
        today_provider_activity = (
            activity_reader(
                local_date,
                timezone_name=str(SHADOW_RESEARCH_TIMEZONE.key),
            )
            if callable(activity_reader)
            else {
                "schema_version": "karkinos.ai.provider_local_day_activity.v1",
                "local_date": local_date,
                "timezone": str(SHADOW_RESEARCH_TIMEZONE.key),
                "provider_calls": 0,
                "recorded_call_attempts": 0,
                "provider_free_rejections": 0,
                "last_attempt_at": None,
                "last_attempt_updated_at": None,
                "last_attempt_status": None,
                "last_attempt_failure_code": None,
                "last_attempt_kind": None,
                "last_attempt_market_date": None,
                "last_provider_call_at": None,
                "last_provider_call_market_date": None,
                "read_only": True,
                "provider_contact_performed": False,
                "database_writes_performed": False,
                "authority_effect": "none",
            }
        )
        publication_status = self.get_publication_policy()
        sources = publication_status["usable_current_sources"]
        active_paper_shadow = sources[0]["strategy_id"] if sources else None
        return {
            "schema_version": SHADOW_RESEARCH_API_SCHEMA,
            "simulation_validation_defaults": simulation_validation_defaults(
                self._now(), self._db
            ),
            "runtime_contract": SHADOW_RESEARCH_RUNTIME_CONTRACT,
            "policy": policy.to_dict(),
            "kill_switch": kill_switch,
            "usage": self._store.usage_for_market_date(latest_market_date),
            "today_provider_activity": today_provider_activity,
            "active_paper_shadow_strategy_id": active_paper_shadow,
            "runs": runs,
            "candidates": candidates,
            "daily_selections": daily_selections,
            "daily_backups": daily_backups,
            "superseded_daily_selections": superseded_daily_selections,
            "superseded_daily_backups": superseded_daily_backups,
            "qualification_runs": qualification_runs,
            "qualification_candidates": qualification_candidates,
            "qualification_approvals": qualification_approvals,
            "latest_qualification_attempt": latest_qualification_attempt,
            "daily_new_candidate_winner_id": daily_winner_candidate_id,
            "daily_winner_candidate_id": daily_winner_candidate_id,
            "daily_research_winner_candidate_id": (daily_research_winner_candidate_id),
            "research_outcome": research_outcome,
            "recommendation_publication_grant": publication_status,
            "automatic_strategy_replacement_enabled": publication_status["status"]
            == "active",
            "production_strategy_mutation_enabled": False,
            "broker_submission_enabled": False,
            "human_paper_shadow_approval_required": publication_status["status"]
            != "active",
            "authority_effect": "research_only",
            **(
                {"provider_call_window": provider_call_window}
                if provider_call_window is not None
                else {}
            ),
        }

    def readiness_status(self) -> dict[str, Any]:
        """Return the bounded policy projection used by local readiness checks."""
        provider_call_window = self._provider_call_window_status()
        publication_status = self.publication_service().status(include_preview=False)
        return {
            "schema_version": SHADOW_RESEARCH_API_SCHEMA,
            "simulation_validation_defaults": simulation_validation_defaults(
                self._now(), self._db
            ),
            "runtime_contract": SHADOW_RESEARCH_RUNTIME_CONTRACT,
            "policy": self.get_policy().to_dict(),
            "automatic_strategy_replacement_enabled": publication_status["status"]
            == "active",
            "production_strategy_mutation_enabled": False,
            "broker_submission_enabled": False,
            "human_paper_shadow_approval_required": publication_status["status"]
            != "active",
            "authority_effect": "research_only",
            **(
                {"provider_call_window": provider_call_window}
                if provider_call_window is not None
                else {}
            ),
        }

    def authorize_retry(
        self,
        failed_run_id: str,
        *,
        approved_by: str,
        notes: str,
        confirmation: str,
    ) -> dict[str, Any]:
        return self._store.authorize_retry(
            failed_run_id,
            approved_by=approved_by,
            notes=notes,
            confirmation=confirmation,
            now=self._utc_now(),
        )

    async def authorize_corrected_panel_rearm(
        self,
        completed_run_id: str,
        *,
        approved_by: str,
        notes: str,
        confirmation: str,
    ) -> dict[str, Any]:
        policy = self.get_policy()
        if (
            not policy.enabled
            or policy.max_candidates_per_run != SHADOW_RESEARCH_MAX_CANDIDATES
            or policy.max_provider_calls_per_market_date
            != SHADOW_RESEARCH_MAX_PROVIDER_CALLS
            or policy.daily_token_budget is not None
        ):
            raise ShadowResearchRejected(
                "corrected_panel_rearm_requires_complete_enabled_policy"
            )
        prepared = await asyncio.to_thread(self._prepare_baseline, policy)
        rearm_evidence = self._build_corrected_panel_rearm_evidence(prepared)
        return await asyncio.to_thread(
            self._store.authorize_corrected_panel_rearm,
            completed_run_id,
            rearm_evidence=rearm_evidence,
            approved_by=approved_by,
            notes=notes,
            confirmation=confirmation,
            now=self._utc_now(),
        )

    def authorize_timeout_resume_call_extension(
        self,
        failed_run_id: str,
        *,
        approved_by: str,
        notes: str,
        confirmation: str,
    ) -> dict[str, Any]:
        return self._store.authorize_timeout_resume_call_extension(
            failed_run_id,
            approved_by=approved_by,
            notes=notes,
            confirmation=confirmation,
            now=self._utc_now(),
        )

    async def authorize_corrected_panel_citation_resume_extension(
        self,
        failed_run_id: str,
        *,
        approved_by: str,
        notes: str,
        confirmation: str,
    ) -> dict[str, Any]:
        policy = self.get_policy()
        if (
            not policy.enabled
            or policy.max_candidates_per_run != SHADOW_RESEARCH_MAX_CANDIDATES
            or policy.max_provider_calls_per_market_date
            != SHADOW_RESEARCH_MAX_PROVIDER_CALLS
            or policy.daily_token_budget is not None
        ):
            raise ShadowResearchRejected(
                "corrected_panel_citation_resume_requires_complete_enabled_policy"
            )
        prepared = await asyncio.to_thread(self._prepare_baseline, policy)
        rearm_evidence = self._build_corrected_panel_rearm_evidence(prepared)
        return await asyncio.to_thread(
            self._store.authorize_corrected_panel_citation_resume_extension,
            failed_run_id,
            rearm_evidence=rearm_evidence,
            approved_by=approved_by,
            notes=notes,
            confirmation=confirmation,
            now=self._utc_now(),
        )

    def authorize_output_truncation_call_extension(
        self,
        failed_run_id: str,
        *,
        approved_by: str,
        notes: str,
        confirmation: str,
    ) -> dict[str, Any]:
        return self._store.authorize_output_truncation_call_extension(
            failed_run_id,
            approved_by=approved_by,
            notes=notes,
            confirmation=confirmation,
            now=self._utc_now(),
        )

    def authorize_citation_call_extension(
        self,
        failed_run_id: str,
        *,
        approved_by: str,
        notes: str,
        confirmation: str,
    ) -> dict[str, Any]:
        return self._store.authorize_citation_call_extension(
            failed_run_id,
            approved_by=approved_by,
            notes=notes,
            confirmation=confirmation,
            now=self._utc_now(),
        )

    def approve_candidate(
        self,
        candidate_id: str,
        *,
        approved_by: str,
        notes: str,
        confirmation: str,
    ) -> dict[str, Any]:
        if approved_by.strip().startswith(("automation:", "policy:")):
            raise PermissionError("automated_decision_cannot_create_human_approval")
        candidate = self._store.get_candidate(candidate_id)
        comparison = candidate.get("comparison")
        comparison = comparison if isinstance(comparison, Mapping) else {}
        if (
            comparison.get("research_capital_mode")
            == SHADOW_RESEARCH_CAPITAL_MODE_NORMALIZED_NOTIONAL
            or comparison.get("account_qualification_status") == "not_evaluated"
        ):
            raise ShadowResearchRejected("candidate_account_qualification_required")
        daily_artifacts = self._daily_artifacts.require_verified_winner(
            candidate_id=candidate_id,
            run_id=str(candidate.get("run_id") or ""),
        )
        daily_strategy_artifact_binding = build_daily_strategy_promotion_binding(
            daily_artifacts
        )
        approval = self._store.approve_candidate(
            candidate_id,
            approved_by=approved_by,
            notes=notes,
            confirmation=confirmation,
            now=self._utc_now(),
        )
        candidate = self._store.get_candidate(candidate_id)
        candidate_result_id = int(candidate.get("candidate_result_id") or 0)
        if not candidate_result_id:
            raise ShadowResearchRejected("candidate_backtest_result_missing")
        strategy_id = f"ai_formula_shadow:{candidate_id}"
        readiness = {
            "schema_version": "karkinos.ai.shadow_research_promotion_readiness.v1",
            "strategy_id": strategy_id,
            "promotion_status": "promotable_for_paper_review",
            "is_promotable": True,
            "missing_requirements": [],
            "backtest_result_id": candidate_result_id,
            "candidate_id": candidate_id,
            "critique_id": candidate.get("critique_id"),
            "comparison_fingerprint": content_fingerprint(candidate["comparison"]),
            "human_approval_id": approval["promotion_id"],
            "strategy_advancement_gate": candidate["comparison"]["promotion_gate"],
            "daily_strategy_artifact_binding": daily_strategy_artifact_binding,
            "live_like_enabled": False,
            "broker_submission_enabled": False,
        }
        from server.services.research.strategy_promotion_pipeline import (
            STRATEGY_PAPER_SHADOW_PROMOTION_CONFIRMATION,
            StrategyPromotionPipeline,
        )

        pipeline = StrategyPromotionPipeline(db=self._db)
        current = self._db.get_strategy_promotion_state_sync(strategy_id)
        if current is not None and str(current.get("stage")) == "paper_shadow":
            if (
                bool(current.get("live_like_enabled"))
                or int(current.get("backtest_result_id") or 0) != candidate_result_id
            ):
                raise ShadowResearchRejected("canonical_paper_shadow_stage_conflict")
            promotion_state = next(
                item
                for item in pipeline.list_states()
                if item["strategy_id"] == strategy_id
            )
            current_readiness = promotion_state.get("payload", {}).get("readiness")
            current_readiness = (
                current_readiness if isinstance(current_readiness, dict) else {}
            )
            if (
                current_readiness.get("daily_strategy_artifact_binding")
                != daily_strategy_artifact_binding
            ):
                raise ShadowResearchRejected(
                    "canonical_paper_shadow_daily_artifact_binding_conflict"
                )
        else:
            pipeline.evaluate_readiness(readiness, actor=approved_by.strip())
            promotion_state = pipeline.request_promotion(
                strategy_id,
                target_stage="paper_shadow",
                readiness=readiness,
                actor=approved_by.strip(),
                confirmation=STRATEGY_PAPER_SHADOW_PROMOTION_CONFIRMATION,
                review_note=notes.strip(),
            )
        self._store.finalize_candidate_paper_shadow_stage(
            candidate_id,
            strategy_promotion=promotion_state,
            now=self._utc_now(),
        )
        return {
            **approval,
            "strategy_id": strategy_id,
            "strategy_promotion": promotion_state,
            "paper_shadow_stage_recorded": True,
            "strategy_promotion_state_recorded": True,
            "production_strategy_replaced": False,
            "production_strategy_registry_mutated": False,
            "strategy_registry_mutated": False,
            "broker_order_created": False,
            "daily_selection": daily_artifacts["selection"],
            "daily_backup": daily_artifacts["backup"],
        }

    def approve_qualification_candidate(
        self,
        qualification_candidate_id: str,
        *,
        approved_by: str,
        notes: str,
        confirmation: str,
        forward_review: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        timestamp = self._utc_now()
        approval = self._store.prepare_qualification_candidate_approval(
            qualification_candidate_id,
            approved_by=approved_by,
            notes=notes,
            confirmation=confirmation,
            now=timestamp,
        )
        evidence, blockers = resolve_ai_shadow_qualification_promotion_evidence(
            self._db,
            qualification_candidate_id,
            proposed_qualification_approval=approval,
        )
        if blockers or evidence.get("status") != "pass":
            raise ShadowResearchRejected(
                "qualification_promotion_evidence_invalid:"
                + ",".join(blockers or ["unknown"])
            )
        source_candidate_id = str(evidence["source_candidate_id"])
        from server.contracts.ai_shadow_research_qualification import (
            qualification_source_binding,
        )
        from server.services.decision.forward_paper_review import (
            verify_forward_paper_review,
        )

        manual_source = qualification_source_binding(evidence["qualification_binding"])
        if manual_source is not None:
            from server.services.research.research_final_evaluation import (
                require_new_publication_final_evaluation,
            )

            require_new_publication_final_evaluation(
                self._db,
                int(evidence["backtest_result_id"]),
                expected_manual_source=manual_source,
                proposed_qualification_approval=approval,
            )
        source_result_id = (
            int(manual_source["manual_source_refs"]["canonical_backtest_result_id"])
            if manual_source is not None
            else int(
                self._store.get_candidate(source_candidate_id)["candidate_result_id"]
            )
            if forward_review is not None
            else 0
        )
        forward_binding = (
            verify_forward_paper_review(
                self._db, forward_review, source_result_id=source_result_id
            )
            if forward_review is not None
            else None
        )
        strategy_id = f"ai_formula_shadow:{source_candidate_id}"
        readiness = {
            "schema_version": AI_SHADOW_QUALIFICATION_READINESS_SCHEMA,
            "strategy_id": strategy_id,
            "promotion_status": "promotable_for_paper_review",
            "is_promotable": True,
            "missing_requirements": [],
            "backtest_result_id": evidence["backtest_result_id"],
            "candidate_id": source_candidate_id,
            "qualification_candidate_id": qualification_candidate_id,
            "qualification_run_id": evidence["qualification_run_id"],
            "comparison_fingerprint": evidence["comparison_fingerprint"],
            "human_approval_id": evidence["qualification_approval_id"],
            "strategy_advancement_gate": evidence["strategy_advancement_gate"],
            "daily_strategy_artifact_binding": evidence[
                "daily_strategy_artifact_binding"
            ],
            "qualification_binding": evidence["qualification_binding"],
            "live_like_enabled": False,
            "broker_submission_enabled": False,
            "does_not_create_order": True,
            "does_not_authorize_execution": True,
            "does_not_change_capital_authority": True,
        }
        current = self._db.get_strategy_promotion_state_sync(strategy_id)
        normalized_actor = approved_by.strip()
        normalized_notes = notes.strip()
        gate_fingerprint = readiness["strategy_advancement_gate"].get(
            "evidence_fingerprint"
        )
        state_payload = {
            "schema_version": STRATEGY_PROMOTION_SCHEMA_VERSION,
            "readiness": readiness,
            "human_review": {
                "reviewer": normalized_actor,
                "review_note": normalized_notes,
                "confirmation_recorded": True,
                "strategy_advancement_gate_fingerprint": gate_fingerprint,
            },
            "live_like_enabled": False,
            "broker_submission_enabled": False,
            "does_not_change_capital_authority": True,
        }
        event_payload = {
            "manual_confirmation_required": True,
            "manual_confirmation_recorded": True,
            "reviewer": normalized_actor,
            "review_note": normalized_notes,
            "strategy_advancement_gate_fingerprint": gate_fingerprint,
            "live_like_enabled": False,
            "broker_submission_enabled": False,
            "does_not_change_capital_authority": True,
        }
        if forward_binding is not None:
            state_payload["human_review"]["forward_review"] = forward_binding
            event_payload["forward_review"] = forward_binding

        def current_evidence_validator():
            if forward_binding is not None:
                verify_forward_paper_review(
                    self._db, forward_binding, source_result_id=source_result_id
                )
            current_evidence, current_blockers = (
                resolve_ai_shadow_qualification_promotion_evidence(
                    self._db,
                    qualification_candidate_id,
                    proposed_qualification_approval=approval,
                )
            )
            if manual_source is not None and not current_blockers:
                require_new_publication_final_evaluation(
                    self._db,
                    int(current_evidence["backtest_result_id"]),
                    expected_manual_source=manual_source,
                    proposed_qualification_approval=approval,
                )
            return current_evidence, current_blockers

        committed = self._store.approve_qualification_candidate_for_paper_shadow(
            qualification_candidate_id,
            approval=approval,
            strategy_id=strategy_id,
            readiness=readiness,
            state_payload=state_payload,
            event_payload=event_payload,
            expected_state=current,
            current_evidence_validator=current_evidence_validator,
            actor=normalized_actor,
            now=timestamp,
        )
        approval = committed["qualification_approval"]
        promotion_state = {
            **committed["strategy_promotion"],
            "schema_version": STRATEGY_PROMOTION_SCHEMA_VERSION,
            "lifecycle": lifecycle_metadata("paper_shadow"),
        }
        promotion_decision = public_promotion_decision_projection(
            approval,
            strategy_id=strategy_id,
            strategy_promotion=promotion_state,
        )
        return {
            **approval,
            "qualification_approval": approval,
            "promotion_decision": promotion_decision,
            "forward_review": forward_binding,
            "qualification_run": self._store.get_public_qualification_run(
                str(evidence["qualification_run_id"])
            ),
            "qualification_candidate": (
                self._store.get_public_qualification_candidate(
                    qualification_candidate_id
                )
            ),
            "strategy_id": strategy_id,
            "strategy_promotion": promotion_state,
            "daily_strategy_artifact_binding": evidence[
                "daily_strategy_artifact_binding"
            ],
            "qualification_binding": evidence["qualification_binding"],
            "paper_shadow_stage_recorded": True,
            "strategy_promotion_state_recorded": True,
            "production_strategy_replaced": False,
            "production_strategy_registry_mutated": False,
            "strategy_registry_mutated": False,
            "broker_order_created": False,
            "broker_submission_enabled": False,
            "capital_authority_granted": False,
        }

    def list_candidates_detail(self, *, limit: int = 50) -> list[dict[str, Any]]:
        return self._store.list_candidates(limit=limit)

    def get_candidate_detail(self, candidate_id: str) -> dict[str, Any]:
        return self._store.get_candidate(candidate_id)
