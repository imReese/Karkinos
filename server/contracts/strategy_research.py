"""Stable request and evidence-binding contracts for AI strategy research."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any

from core.types import BarFrequency
from server.ai_runtime.contracts import JsonObject, content_fingerprint
from server.ai_runtime.formula_dsl import (
    is_operator_approved_cost_model_reference,
)
from server.contracts.normalized_strategy_research import (
    CANONICAL_COST_MODEL_REFERENCE,
    NORMALIZED_RESEARCH_NOTIONAL,
    NORMALIZED_RESEARCH_NOTIONAL_POLICY_ID,
    SIMULATION_RESEARCH_NOTIONAL_POLICY_ID,
)
from server.contracts.normalized_strategy_research import (
    STRATEGY_RESEARCH_MAX_CANDIDATES as STRATEGY_RESEARCH_MAX_CANDIDATES,
)

STRATEGY_HYPOTHESIS_DRAFT_CONTRACT = "karkinos.ai.strategy_hypothesis_draft.v1"
STRATEGY_BACKTEST_CRITIQUE_CONTRACT = "karkinos.ai.strategy_backtest_critique.v1"
STRATEGY_RESEARCH_SELECTION_CONTRACT = "karkinos.ai.strategy_research_selection.v1"
STRATEGY_RESEARCH_API_CONTRACT = "karkinos.ai.strategy_research_api.v1"
STRATEGY_RESEARCH_ITERATION_CONTEXT_CONTRACT = (
    "karkinos.ai.strategy_iteration_context.v1"
)
STRATEGY_RESEARCH_PROMPT_VERSION = "karkinos.ai.strategy_research_prompt.v20"
LOCAL_HYPOTHESIS_ADMISSION_VERSION = "karkinos.ai.local_hypothesis_admission.v1"
SANITIZED_ACCOUNT_EVIDENCE_CONTRACT = "karkinos.ai.sanitized_account_risk_evidence.v1"


def backtest_evidence_blocker(row: Mapping[str, Any]) -> str | None:
    """Interpret saved evidence validity without owning its persistence."""
    fact = row.get("evidence_invalidation")
    if fact is None:
        return None
    status = fact.get("status") if isinstance(fact, Mapping) else "unavailable"
    return "backtest_evidence_" + str(status or "unavailable")


def validate_simulation_notional_binding(value: Any) -> dict[str, Any]:
    from uuid import UUID

    try:
        if not isinstance(value, Mapping) or set(value) != {
            "grant_id",
            "generation",
            "initial_cash",
        }:
            raise ValueError
        UUID(str(value["grant_id"]))
        UUID(str(value["generation"]))
        cash = Decimal(str(value["initial_cash"]))
        if not cash.is_finite() or cash <= 0:
            raise ValueError
    except (KeyError, TypeError, ValueError, InvalidOperation) as exc:
        raise StrategyResearchRejected("simulation_notional_binding_invalid") from exc
    return dict(value)


HYPOTHESIS_EXPORT_CONFIRMATION = (
    "send_selected_sanitized_strategy_research_evidence_to_configured_external_"
    "model_without_trade_authority"
)
LOCAL_HYPOTHESIS_ADMISSION_CONFIRMATION = (
    "admit_conversation_authored_hypotheses_for_local_research_without_trade_authority"
)
BACKTEST_CONFIRMATION = (
    "run_selected_validated_formula_with_canonical_backtest_without_trade_authority"
)
CRITIQUE_EXPORT_CONFIRMATION = (
    "send_selected_formula_and_canonical_backtest_evidence_to_configured_external_"
    "model_without_trade_authority"
)
REVIEW_CONFIRMATION = "record_human_strategy_research_review_without_trade_authority"
SEALED_TEST_CONFIRMATION = (
    "run_frozen_champion_sealed_holdout_evaluation_without_trade_authority"
)
STRATEGY_RESEARCH_MAX_INPUT_BYTES = 196_608
STRATEGY_RESEARCH_MAX_OUTPUT_TOKENS = 12_288
STRATEGY_RESEARCH_MAX_CITATION_PATHS = 512
STRATEGY_RESEARCH_MAX_CITATION_CATALOG_BYTES = 49_152
# One token cannot contain less than one input byte. The additional allowance
# covers the system prompt and request envelope outside the capped user payload.
STRATEGY_RESEARCH_PROVIDER_TOKEN_RESERVATION = (
    STRATEGY_RESEARCH_MAX_INPUT_BYTES + STRATEGY_RESEARCH_MAX_OUTPUT_TOKENS + 16_384
)
STRATEGY_RESEARCH_MAX_PROVIDER_CALLS = 10


class StrategyResearchRejected(ValueError):
    """A fail-closed research boundary rejection before authority changes."""


@dataclass(frozen=True)
class StrategyResearchSelection:
    saved_backtest_result_id: int
    universe: tuple[str, ...]
    asset_classes: tuple[str, ...]
    dataset_snapshot_id: str
    start_date: str
    end_date: str
    frequency: str
    initial_cash: float
    sealed_end_date: str | None = None
    cost_model_reference: str = CANONICAL_COST_MODEL_REFERENCE
    account_truth_freshness_as_of: str | None = None
    valuation_snapshot_id: str | None = None
    ledger_cutoff_id: int | None = None
    deployment_scope: dict[str, Any] | None = None
    portfolio_policy_id: str | None = None
    simulation_validation_binding: dict[str, Any] | None = None
    schema_version: str = STRATEGY_RESEARCH_SELECTION_CONTRACT

    def __post_init__(self) -> None:
        if self.saved_backtest_result_id <= 0:
            raise StrategyResearchRejected("saved_backtest_result_id_invalid")
        if not self.universe or len(self.universe) != len(set(self.universe)):
            raise StrategyResearchRejected("selected_universe_invalid")
        if len(self.universe) != len(self.asset_classes):
            raise StrategyResearchRejected("selected_asset_classes_invalid")
        if (self.deployment_scope is None) != (self.portfolio_policy_id is None):
            raise StrategyResearchRejected(
                "deployment_scope_portfolio_binding_incomplete"
            )
        if self.deployment_scope:
            from domain.research_targets import FORMULA_PORTFOLIO_POLICY_ID

            scope_core = {
                "universe_policy": self.deployment_scope.get("universe_policy"),
                "portfolio_policy_id": self.portfolio_policy_id,
            }
            if (
                self.portfolio_policy_id != FORMULA_PORTFOLIO_POLICY_ID
                or self.deployment_scope.get("scope_kind") != "full_declared_market"
                or self.deployment_scope.get("portfolio_policy_id")
                != self.portfolio_policy_id
                or self.deployment_scope.get("deployment_scope_fingerprint")
                != "sha256:" + content_fingerprint(scope_core)
            ):
                raise StrategyResearchRejected("deployment_scope_identity_invalid")
        if self.frequency != BarFrequency.DAILY.value:
            raise StrategyResearchRejected("only_daily_research_is_supported")
        if not is_operator_approved_cost_model_reference(self.cost_model_reference):
            raise StrategyResearchRejected("cost_model_not_operator_approved")
        if not self.dataset_snapshot_id.startswith("sha256:"):
            raise StrategyResearchRejected("dataset_snapshot_identity_invalid")
        if self.start_date > self.end_date:
            raise StrategyResearchRejected("selected_window_invalid")
        if self.sealed_end_date is not None:
            try:
                date.fromisoformat(self.sealed_end_date)
            except ValueError as exc:
                raise StrategyResearchRejected("sealed_end_date_invalid") from exc
            if self.sealed_end_date <= self.end_date:
                raise StrategyResearchRejected("sealed_end_date_not_future")
        if self.initial_cash <= 0:
            raise StrategyResearchRejected("initial_cash_invalid")
        if self.simulation_validation_binding is not None:
            simulation = validate_simulation_notional_binding(
                self.simulation_validation_binding
            )
            cash = Decimal(str(simulation["initial_cash"]))
            if (
                not cash.is_finite()
                or cash <= 0
                or cash != Decimal(str(self.initial_cash))
                or self.has_account_binding
                or not self.deployment_scope
                or self.cost_model_reference != CANONICAL_COST_MODEL_REFERENCE
            ):
                raise StrategyResearchRejected("simulation_notional_binding_invalid")
        if self.account_truth_freshness_as_of is not None:
            try:
                account_truth_as_of = datetime.fromisoformat(
                    self.account_truth_freshness_as_of
                )
            except ValueError as exc:
                raise StrategyResearchRejected(
                    "account_truth_freshness_as_of_invalid"
                ) from exc
            if (
                account_truth_as_of.tzinfo is None
                or account_truth_as_of.utcoffset() is None
            ):
                raise StrategyResearchRejected("account_truth_freshness_as_of_invalid")
            if account_truth_as_of.date().isoformat() != self.end_date:
                raise StrategyResearchRejected(
                    "account_truth_freshness_as_of_date_mismatch"
                )
        if (self.valuation_snapshot_id is None) != (self.ledger_cutoff_id is None):
            raise StrategyResearchRejected("account_fact_binding_incomplete")
        if (
            not self.has_account_binding
            and self.cost_model_reference != CANONICAL_COST_MODEL_REFERENCE
        ):
            raise StrategyResearchRejected(
                "strategy_only_research_requires_canonical_cost_model"
            )
        if (
            not self.has_account_binding
            and self.simulation_validation_binding is None
            and self.initial_cash != NORMALIZED_RESEARCH_NOTIONAL
        ):
            raise StrategyResearchRejected(
                "strategy_only_research_requires_normalized_notional"
            )
        if self.has_account_binding:
            if self.cost_model_reference == CANONICAL_COST_MODEL_REFERENCE:
                raise StrategyResearchRejected(
                    "account_bound_research_requires_reviewed_cost_model"
                )
            if not str(self.valuation_snapshot_id or "").strip():
                raise StrategyResearchRejected("valuation_snapshot_identity_invalid")
            if int(self.ledger_cutoff_id or 0) < 0:
                raise StrategyResearchRejected("ledger_cutoff_identity_invalid")

    @property
    def has_account_binding(self) -> bool:
        return (
            self.valuation_snapshot_id is not None and self.ledger_cutoff_id is not None
        )

    @property
    def has_sealed_holdout(self) -> bool:
        return self.sealed_end_date is not None

    @property
    def sealed_start_date(self) -> str | None:
        """First date of the sealed holdout, immediately after the research end."""
        if self.sealed_end_date is None:
            return None
        research_end = date.fromisoformat(self.end_date)
        return (research_end + timedelta(days=1)).isoformat()

    @property
    def account_truth_freshness_datetime(self) -> datetime:
        value = self.account_truth_freshness_as_of
        if value is None:
            value = f"{self.end_date}T15:30:00+08:00"
        return datetime.fromisoformat(value)

    def to_dict(self) -> JsonObject:
        payload = {
            "schema_version": self.schema_version,
            "saved_backtest_result_id": self.saved_backtest_result_id,
            "universe": list(self.universe),
            "asset_classes": list(self.asset_classes),
            "dataset_snapshot_id": self.dataset_snapshot_id,
            "start_date": self.start_date,
            "end_date": self.end_date,
            "frequency": self.frequency,
            "initial_cash": float(self.initial_cash),
            "cost_model_reference": self.cost_model_reference,
            "valuation_snapshot_id": self.valuation_snapshot_id,
            "ledger_cutoff_id": self.ledger_cutoff_id,
            "account_fact_binding": (
                "bound"
                if self.has_account_binding
                else "not_applicable_strategy_only_research"
            ),
        }
        if self.account_truth_freshness_as_of is not None:
            payload["account_truth_freshness_as_of"] = (
                self.account_truth_freshness_as_of
            )
        if self.sealed_end_date is not None:
            payload["sealed_end_date"] = self.sealed_end_date
        if self.deployment_scope is not None:
            payload["deployment_scope"] = self.deployment_scope
        if self.portfolio_policy_id is not None:
            payload["portfolio_policy_id"] = self.portfolio_policy_id
        if self.simulation_validation_binding is not None:
            payload["simulation_validation_binding"] = (
                self.simulation_validation_binding
            )
        return payload

    def to_external_dict(self) -> JsonObject:
        """Expose research identifiers while keeping account bindings local."""
        payload = self.to_dict()
        payload.pop("valuation_snapshot_id", None)
        payload.pop("ledger_cutoff_id", None)
        payload.pop("sealed_end_date", None)
        payload.pop("initial_cash", None)
        payload.pop("simulation_validation_binding", None)
        if not self.has_account_binding:
            payload["notional_policy_id"] = (
                SIMULATION_RESEARCH_NOTIONAL_POLICY_ID
                if self.simulation_validation_binding is not None
                else NORMALIZED_RESEARCH_NOTIONAL_POLICY_ID
            )
        payload["account_fact_binding"] = (
            "present_but_identifiers_redacted"
            if self.has_account_binding
            else "not_applicable_strategy_only_research"
        )
        if self.deployment_scope is not None:
            from server.ai_runtime.strategy_research_privacy import (
                external_research_scope,
                external_research_universe,
            )

            payload["universe"] = external_research_universe(
                self.universe,
                deployment_scope_fingerprint=self.deployment_scope[
                    "deployment_scope_fingerprint"
                ],
            )
            payload["asset_classes"] = {
                kind: self.asset_classes.count(kind)
                for kind in sorted(set(self.asset_classes))
            }
            payload["deployment_scope"] = external_research_scope(self.deployment_scope)
        return payload

    @property
    def fingerprint(self) -> str:
        return "sha256:" + content_fingerprint(self.to_dict())


@dataclass(frozen=True)
class HypothesisGenerationRequest:
    idempotency_key: str
    requested_by: str
    account_alias: str
    research_question: str
    selection: StrategyResearchSelection
    confirmation: str
    iteration_context: JsonObject | None = None
    research_task_id: str | None = None
    research_history: JsonObject | None = None
    prior_diagnostic_exposures: tuple[JsonObject, ...] = ()

    def __post_init__(self) -> None:
        for name in (
            "idempotency_key",
            "requested_by",
            "account_alias",
            "research_question",
        ):
            if not str(getattr(self, name)).strip():
                raise StrategyResearchRejected(f"{name}_required")
        if self.research_task_id is not None and not self.research_task_id.strip():
            raise StrategyResearchRejected("research_task_id_required")
        if self.confirmation != HYPOTHESIS_EXPORT_CONFIRMATION:
            raise PermissionError("hypothesis export requires exact human confirmation")
        validate_iteration_context(self.iteration_context)
        validate_research_history(self.research_history)
        if len(self.prior_diagnostic_exposures) > STRATEGY_RESEARCH_MAX_CANDIDATES:
            raise StrategyResearchRejected("prior_diagnostic_exposure_budget_exceeded")
        for exposure in self.prior_diagnostic_exposures:
            validate_prior_diagnostic_exposure(exposure)

    @property
    def fingerprint(self) -> str:
        payload: JsonObject = {
            "requested_by": self.requested_by,
            "account_alias": self.account_alias,
            "research_question": self.research_question,
            "selection": self.selection.to_dict(),
            "confirmation": self.confirmation,
            "iteration_context": self.iteration_context,
        }
        if self.research_task_id is not None:
            payload["research_task_id"] = self.research_task_id
        if self.research_history:
            payload["research_history"] = self.research_history
        if self.prior_diagnostic_exposures:
            payload["prior_diagnostic_exposures"] = list(
                self.prior_diagnostic_exposures
            )
        return content_fingerprint(payload)


def validate_research_history(value: JsonObject | None) -> None:
    """Bound optional operator context; it is never canonical financial evidence."""
    if value is None:
        return
    if not isinstance(value, dict):
        raise StrategyResearchRejected("research_history_invalid")

    def require_json(item: Any) -> None:
        if isinstance(item, dict):
            if any(type(key) is not str for key in item):
                raise ValueError
            for child in item.values():
                require_json(child)
        elif isinstance(item, list):
            for child in item:
                require_json(child)
        elif item is not None and type(item) not in (str, bool, int, float):
            raise ValueError

    try:
        require_json(value)
        serialized = json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError, RecursionError) as exc:
        raise StrategyResearchRejected("research_history_invalid") from exc
    if len(serialized.encode("utf-8")) > STRATEGY_RESEARCH_MAX_INPUT_BYTES:
        raise StrategyResearchRejected("strategy_research_input_too_large")
    try:
        reject_private_iteration_keys(value)
    except StrategyResearchRejected as exc:
        raise StrategyResearchRejected(
            "research_history_private_field_forbidden"
        ) from exc
    from server.ai_runtime.strategy_research_privacy import (
        research_pack_privacy_violations,
    )

    if research_pack_privacy_violations(value):
        raise StrategyResearchRejected("research_history_private_field_forbidden")


def validate_prior_diagnostic_exposure(value: Any) -> None:
    """Validate a conservative search disclosure, never a performance result."""
    required = {
        "artifact_fingerprint",
        "source_code_sha",
        "observed_at",
        "universe",
        "start_date",
        "end_date",
        "frequency",
        "cost_model_reference",
        "observed_trial_count",
        "provenance",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise StrategyResearchRejected("prior_diagnostic_exposure_invalid")
    if (
        not re.fullmatch(r"sha256:[0-9a-f]{64}", str(value["artifact_fingerprint"]))
        or not re.fullmatch(
            r"(?:[0-9a-f]{40}|[0-9a-f]{64})", str(value["source_code_sha"])
        )
        or not isinstance(value["universe"], list)
        or not value["universe"]
        or any(
            not isinstance(item, str) or not item.strip() for item in value["universe"]
        )
        or len(value["universe"]) != len(set(value["universe"]))
        or value["frequency"] != BarFrequency.DAILY.value
        or not is_operator_approved_cost_model_reference(value["cost_model_reference"])
        or type(value["observed_trial_count"]) is not int
        or value["observed_trial_count"] < 1
    ):
        raise StrategyResearchRejected("prior_diagnostic_exposure_invalid")
    try:
        observed = datetime.fromisoformat(value["observed_at"])
        start = date.fromisoformat(value["start_date"])
        end = date.fromisoformat(value["end_date"])
        if observed.utcoffset() is None or start > end:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise StrategyResearchRejected(
            "prior_diagnostic_exposure_time_invalid"
        ) from exc
    provenance = value["provenance"]
    if (
        not isinstance(provenance, dict)
        or set(provenance)
        != {"generator", "model_id", "disposition", "external_provider_api_called"}
        or any(
            not isinstance(provenance[key], str) or not provenance[key].strip()
            for key in ("generator", "model_id", "disposition")
        )
        or type(provenance["external_provider_api_called"]) is not bool
    ):
        raise StrategyResearchRejected("prior_diagnostic_exposure_provenance_invalid")


@dataclass(frozen=True)
class LocalHypothesisAdmissionRequest:
    """Admit caller-authored structured output; never assert a model invocation."""

    idempotency_key: str
    requested_by: str
    account_alias: str
    research_question: str
    selection: StrategyResearchSelection
    confirmation: str
    artifact: JsonObject
    source_conversation_id: str
    source_model_id: str
    source_authored_at: str | None = None
    prior_diagnostic_exposures: tuple[JsonObject, ...] = ()
    iteration_context: JsonObject | None = None
    research_task_id: str | None = None

    def __post_init__(self) -> None:
        for name in (
            "idempotency_key",
            "requested_by",
            "account_alias",
            "research_question",
            "source_conversation_id",
            "source_model_id",
        ):
            if (
                not isinstance(getattr(self, name), str)
                or not getattr(self, name).strip()
            ):
                raise StrategyResearchRejected(f"{name}_required")
        if self.confirmation != LOCAL_HYPOTHESIS_ADMISSION_CONFIRMATION:
            raise PermissionError(
                "local hypothesis admission requires local import authorization"
            )
        if self.research_task_id is not None and not self.research_task_id.strip():
            raise StrategyResearchRejected("research_task_id_required")
        if self.selection.has_account_binding:
            raise StrategyResearchRejected(
                "local_admission_requires_strategy_only_selection"
            )
        if not isinstance(self.artifact, dict):
            raise StrategyResearchRejected("local_hypothesis_artifact_invalid")
        if self.source_authored_at is not None:
            try:
                if datetime.fromisoformat(self.source_authored_at).utcoffset() is None:
                    raise ValueError
            except (TypeError, ValueError) as exc:
                raise StrategyResearchRejected(
                    "local_hypothesis_source_time_invalid"
                ) from exc
        if len(self.prior_diagnostic_exposures) > STRATEGY_RESEARCH_MAX_CANDIDATES:
            raise StrategyResearchRejected("prior_diagnostic_exposure_budget_exceeded")
        for exposure in self.prior_diagnostic_exposures:
            validate_prior_diagnostic_exposure(exposure)
        validate_iteration_context(self.iteration_context)

    @property
    def source_provenance(self) -> JsonObject:
        return {
            "operation": "local_hypothesis_artifact_admission",
            "source_conversation_id": self.source_conversation_id,
            "source_model_id": self.source_model_id,
            "model_identity_basis": "caller_declared",
            "source_authored_at": self.source_authored_at,
            "source_artifact_fingerprint": "sha256:"
            + content_fingerprint(self.artifact),
            "source_generation_context_verified": False,
            "model_invocation_performed": False,
            "external_provider_api_called": False,
            "external_calls": 0,
            "usage": None,
            "admission_version": LOCAL_HYPOTHESIS_ADMISSION_VERSION,
        }

    @property
    def fingerprint(self) -> str:
        return content_fingerprint(
            {
                "requested_by": self.requested_by,
                "account_alias": self.account_alias,
                "research_question": self.research_question,
                "selection": self.selection.to_dict(),
                "confirmation": self.confirmation,
                "source_provenance": self.source_provenance,
                "prior_diagnostic_exposures": list(self.prior_diagnostic_exposures),
                "iteration_context": self.iteration_context,
                "research_task_id": self.research_task_id,
            }
        )


@dataclass(frozen=True)
class FormulaBacktestRequest:
    idempotency_key: str
    requested_by: str
    session_id: str
    draft_id: str
    confirmation: str

    def __post_init__(self) -> None:
        for name in ("idempotency_key", "requested_by", "session_id", "draft_id"):
            if not str(getattr(self, name)).strip():
                raise StrategyResearchRejected(f"{name}_required")
        if self.confirmation != BACKTEST_CONFIRMATION:
            raise PermissionError("formula backtest requires exact human confirmation")


@dataclass(frozen=True)
class CritiqueRequest:
    idempotency_key: str
    requested_by: str
    session_id: str
    draft_id: str
    backtest_run_id: str
    confirmation: str

    def __post_init__(self) -> None:
        for name in (
            "idempotency_key",
            "requested_by",
            "session_id",
            "draft_id",
            "backtest_run_id",
        ):
            if not str(getattr(self, name)).strip():
                raise StrategyResearchRejected(f"{name}_required")
        if self.confirmation != CRITIQUE_EXPORT_CONFIRMATION:
            raise PermissionError("critique export requires exact human confirmation")


@dataclass(frozen=True)
class SealedTestRequest:
    idempotency_key: str
    requested_by: str
    session_id: str
    draft_id: str
    backtest_run_id: str
    confirmation: str
    benchmark_return: Decimal | None = None

    def __post_init__(self) -> None:
        for name in (
            "idempotency_key",
            "requested_by",
            "session_id",
            "draft_id",
            "backtest_run_id",
        ):
            if not str(getattr(self, name)).strip():
                raise StrategyResearchRejected(f"{name}_required")
        if self.confirmation != SEALED_TEST_CONFIRMATION:
            raise PermissionError("sealed test requires exact human confirmation")
        if self.benchmark_return is not None:
            try:
                normalized = Decimal(str(self.benchmark_return))
            except (InvalidOperation, ValueError, TypeError) as exc:
                raise StrategyResearchRejected("benchmark_return_invalid") from exc
            if not normalized.is_finite():
                raise StrategyResearchRejected("benchmark_return_invalid")


def validate_iteration_context(value: JsonObject | None) -> None:
    if value is None:
        return
    required = {
        "schema_version",
        "iteration_number",
        "total_iterations",
        "parent_iteration",
        "required_behavior",
        "context_fingerprint",
    }
    if not isinstance(value, dict) or set(value) != required:
        raise StrategyResearchRejected("iteration_context_schema_invalid")
    if value.get("schema_version") != STRATEGY_RESEARCH_ITERATION_CONTEXT_CONTRACT:
        raise StrategyResearchRejected("iteration_context_version_invalid")
    iteration_number = value.get("iteration_number")
    total_iterations = value.get("total_iterations")
    if (
        not isinstance(iteration_number, int)
        or isinstance(iteration_number, bool)
        or not isinstance(total_iterations, int)
        or isinstance(total_iterations, bool)
        or not 1
        <= iteration_number
        <= total_iterations
        <= STRATEGY_RESEARCH_MAX_CANDIDATES
    ):
        raise StrategyResearchRejected("iteration_context_ordinal_invalid")
    behavior = value.get("required_behavior")
    if behavior != {
        "draft_count": 1,
        "must_change_formula_from_parent": iteration_number > 1,
        "must_use_parent_backtest_and_critique": iteration_number > 1,
        "authority_effect": "none",
    }:
        raise StrategyResearchRejected("iteration_context_behavior_invalid")
    parent = value.get("parent_iteration")
    if iteration_number == 1:
        if parent is not None:
            raise StrategyResearchRejected("initial_iteration_parent_forbidden")
    else:
        parent_required = {
            "iteration_number",
            "candidate_id",
            "session_id",
            "draft_id",
            "formula_fingerprint",
            "backtest_run_id",
            "critique_id",
            "strategy",
            "evaluation",
            "critique",
            "parent_artifact_fingerprint",
        }
        if not isinstance(parent, dict) or set(parent) != parent_required:
            raise StrategyResearchRejected("iteration_parent_schema_invalid")
        if parent.get("iteration_number") != iteration_number - 1:
            raise StrategyResearchRejected("iteration_parent_ordinal_invalid")
        for name in (
            "candidate_id",
            "session_id",
            "draft_id",
            "formula_fingerprint",
            "backtest_run_id",
            "critique_id",
        ):
            if not isinstance(parent.get(name), str) or not parent[name].strip():
                raise StrategyResearchRejected(f"iteration_parent_{name}_invalid")
        if not all(
            isinstance(parent.get(name), dict)
            for name in ("strategy", "evaluation", "critique")
        ):
            raise StrategyResearchRejected("iteration_parent_evidence_invalid")
        parent_fingerprint = parent.get("parent_artifact_fingerprint")
        parent_core = {
            key: item
            for key, item in parent.items()
            if key != "parent_artifact_fingerprint"
        }
        if parent_fingerprint != "sha256:" + content_fingerprint(parent_core):
            raise StrategyResearchRejected("iteration_parent_fingerprint_mismatch")
    reject_private_iteration_keys(value)
    context_fingerprint = value.get("context_fingerprint")
    context_core = {
        key: item for key, item in value.items() if key != "context_fingerprint"
    }
    if context_fingerprint != "sha256:" + content_fingerprint(context_core):
        raise StrategyResearchRejected("iteration_context_fingerprint_mismatch")


def reject_private_iteration_keys(value: Any) -> None:
    forbidden = {
        "account_id",
        "account_alias",
        "valuation_snapshot_id",
        "ledger_cutoff_id",
        "cash",
        "positions",
        "holdings",
        "broker_export",
        "credentials",
        "api_key",
    }
    if isinstance(value, Mapping):
        if forbidden.intersection(str(key) for key in value):
            raise StrategyResearchRejected("iteration_context_private_field_forbidden")
        for item in value.values():
            reject_private_iteration_keys(item)
    elif isinstance(value, list):
        for item in value:
            reject_private_iteration_keys(item)
