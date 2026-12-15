"""Frozen sealed-time holdout evidence for AI strategy research.

A sealed holdout is the tail of the operator-frozen backtest window that the
model must never see while proposing or iterating on hypotheses.  It is
evaluated exactly once against the frozen champion, and its consumption is
recorded so the same partition cannot be reused for further selection.

This module is a deterministic, provider-free analytics primitive.  It does not
contact a model, mutate strategy/order authority, or grant trading permission.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from backtest.result import BacktestResult
from core.events import FillEvent

SEALED_HOLDOUT_EVIDENCE_SCHEMA_VERSION = "karkinos.sealed_holdout_validation.v1"
SEALED_PARTITION_CONTRACT = "karkinos.sealed_partition.contiguous"
PROSPECTIVE_PARTITION_CONTRACT = "karkinos.sealed_partition.prospective"
LEGACY_SEALED_PARTITION_CONTRACTS = frozenset({"karkinos.sealed_partition.v1"})
LEGACY_PROSPECTIVE_PARTITION_CONTRACTS = frozenset({"karkinos.sealed_partition.v2"})
SEALED_CONSUMPTION_RECEIPT_CONTRACT = "karkinos.sealed_partition_consumption.v1"

_DEFAULT_HOLDOUT_FRACTION = Decimal("0.20")
_MIN_HOLDOUT_FRACTION = Decimal("0.05")
_MAX_HOLDOUT_FRACTION = Decimal("0.50")
_MIN_PARTITION_DAYS = 2


@dataclass(frozen=True)
class SealedHoldoutPartition:
    """A frozen split of the operator window into research and sealed tails."""

    research_start: date
    research_end: date
    sealed_start: date
    sealed_end: date
    holdout_fraction: Decimal
    prospective_start: date | None = None

    def __post_init__(self) -> None:
        if not (
            self.research_start
            <= self.research_end
            < self.sealed_start
            <= self.sealed_end
        ):
            raise ValueError("sealed_partition_order_invalid")
        if self.prospective_start is None:
            if (self.sealed_start - self.research_end) != timedelta(days=1):
                raise ValueError("sealed_partition_not_contiguous")
        elif self.prospective_start != self.sealed_start:
            raise ValueError("sealed_partition_prospective_start_mismatch")
        if not (
            _MIN_HOLDOUT_FRACTION <= self.holdout_fraction <= _MAX_HOLDOUT_FRACTION
        ):
            raise ValueError("sealed_partition_fraction_out_of_bounds")
        if self.prospective_start is not None:
            research_days = (self.research_end - self.research_start).days + 1
            expected = Decimal(self.sealed_days) / Decimal(
                research_days + self.sealed_days
            )
            if float(self.holdout_fraction) != float(expected):
                raise ValueError("sealed_partition_fraction_mismatch")

    def to_json_dict(self) -> dict[str, Any]:
        value = {
            "schema_version": (
                PROSPECTIVE_PARTITION_CONTRACT
                if self.prospective_start is not None
                else SEALED_PARTITION_CONTRACT
            ),
            "research_start": self.research_start.isoformat(),
            "research_end": self.research_end.isoformat(),
            "sealed_start": self.sealed_start.isoformat(),
            "sealed_end": self.sealed_end.isoformat(),
            "holdout_fraction": float(self.holdout_fraction),
        }
        if self.prospective_start is not None:
            value["prospective_start"] = self.prospective_start.isoformat()
        return value

    @property
    def partition_fingerprint(self) -> str:
        return "sha256:" + _fingerprint(self.to_json_dict())

    @property
    def sealed_days(self) -> int:
        return (self.sealed_end - self.sealed_start).days + 1


def split_sealed_holdout(
    *,
    start_date: str,
    end_date: str,
    holdout_fraction: Decimal | float = _DEFAULT_HOLDOUT_FRACTION,
) -> SealedHoldoutPartition:
    """Split a frozen window into a research tail and a sealed holdout tail."""

    start = _date(start_date, "start_date")
    end = _date(end_date, "end_date")
    if end - start < timedelta(days=_MIN_PARTITION_DAYS - 1):
        raise ValueError("sealed_partition_window_too_short")
    fraction = Decimal(str(holdout_fraction))
    if not fraction.is_finite() or not (
        _MIN_HOLDOUT_FRACTION <= fraction <= _MAX_HOLDOUT_FRACTION
    ):
        raise ValueError("sealed_holdout_fraction_out_of_bounds")
    total_days = (end - start).days + 1
    sealed_days = max(1, int(round(total_days * float(fraction))))
    research_end = end - timedelta(days=sealed_days)
    if research_end < start:
        raise ValueError("sealed_holdout_leaves_no_research_window")
    sealed_start = research_end + timedelta(days=1)
    return SealedHoldoutPartition(
        research_start=start,
        research_end=research_end,
        sealed_start=sealed_start,
        sealed_end=end,
        holdout_fraction=fraction,
    )


def sealed_return_from_result(
    result: BacktestResult,
    partition: SealedHoldoutPartition,
) -> Decimal:
    """Extract the sealed-tail net return from a full-window backtest result."""

    boundary = [
        equity
        for ts, equity in result.equity_curve
        if _session_day(ts) < partition.sealed_start
    ]
    sealed = [
        equity
        for ts, equity in result.equity_curve
        if _session_day(ts) >= partition.sealed_start
    ]
    fresh = _fresh_sealed_book(result, partition)
    if partition.prospective_start is not None and not fresh:
        raise ValueError("sealed_prospective_fresh_book_required")
    if (not boundary and not fresh) or not sealed or (fresh and boundary):
        raise ValueError("sealed_evaluation_insufficient_sealed_bars")
    initial_equity = result.initial_cash if fresh else boundary[-1]
    final_equity = sealed[-1]
    if initial_equity == Decimal("0"):
        return Decimal("0")
    return (final_equity - initial_equity) / initial_equity


def _fresh_sealed_book(
    result: BacktestResult, partition: SealedHoldoutPartition
) -> bool:
    timing = result.execution_timing or {}
    return (
        timing.get("evaluation_start") == partition.sealed_start.isoformat()
        and timing.get("warmup_basis") == "strategy_history_only_fresh_book"
        and timing.get("warmup_final_bar_targets") is True
    )


def build_sealed_partition(
    *,
    research_start: str,
    research_end: str,
    sealed_end: str,
    prospective_start: str | None = None,
) -> SealedHoldoutPartition:
    """Build a sealed partition from an explicit research window and holdout end.

    The sealed tail is the future window ``[research_end + 1 day, sealed_end]``;
    the research window is ``[research_start, research_end]``.  The holdout
    fraction is derived from the explicit dates and must still satisfy the
    partition's meaningful-holdout bounds. An explicit prospective start may
    leave a gap after research; that gap supplies history only and is excluded
    from both research and test day counts.
    """

    rs = _date(research_start, "research_start")
    re_ = _date(research_end, "research_end")
    se = _date(sealed_end, "sealed_end")
    if re_ >= se:
        raise ValueError("sealed_end_must_follow_research_end")
    prospective = (
        _date(prospective_start, "prospective_start")
        if prospective_start is not None
        else None
    )
    if prospective is not None and (
        prospective.isoformat() != prospective_start or not re_ < prospective <= se
    ):
        raise ValueError("sealed_partition_prospective_start_invalid")
    sealed_start = prospective or re_ + timedelta(days=1)
    sealed_days = (se - sealed_start).days + 1
    total_days = (re_ - rs).days + 1 + sealed_days
    fraction = Decimal(sealed_days) / Decimal(total_days)
    return SealedHoldoutPartition(
        research_start=rs,
        research_end=re_,
        sealed_start=sealed_start,
        sealed_end=se,
        holdout_fraction=fraction,
        prospective_start=prospective,
    )


@dataclass(frozen=True)
class SealedPartitionConsumptionReceipt:
    """A durable, one-time record that a sealed partition was consumed."""

    research_family_id: str
    partition_fingerprint: str
    champion_formula_fingerprint: str
    consumed_at: str
    evaluator_code_revision: str

    def __post_init__(self) -> None:
        if not all(
            str(getattr(self, field)).strip()
            for field in (
                "research_family_id",
                "partition_fingerprint",
                "champion_formula_fingerprint",
                "consumed_at",
                "evaluator_code_revision",
            )
        ):
            raise ValueError("sealed_consumption_receipt_missing_field")
        if not self.partition_fingerprint.startswith("sha256:"):
            raise ValueError("sealed_partition_fingerprint_invalid")

    def to_json_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SEALED_CONSUMPTION_RECEIPT_CONTRACT,
            "research_family_id": self.research_family_id,
            "partition_fingerprint": self.partition_fingerprint,
            "champion_formula_fingerprint": self.champion_formula_fingerprint,
            "consumed_at": self.consumed_at,
            "evaluator_code_revision": self.evaluator_code_revision,
        }

    @property
    def receipt_fingerprint(self) -> str:
        return "sha256:" + _fingerprint(self.to_json_dict())


def build_consumption_receipt(
    *,
    research_family_id: str,
    partition: SealedHoldoutPartition,
    champion_formula_fingerprint: str,
    consumed_at: str,
    evaluator_code_revision: str,
) -> SealedPartitionConsumptionReceipt:
    """Create a one-time consumption receipt for a sealed partition."""

    return SealedPartitionConsumptionReceipt(
        research_family_id=research_family_id,
        partition_fingerprint=partition.partition_fingerprint,
        champion_formula_fingerprint=champion_formula_fingerprint,
        consumed_at=consumed_at,
        evaluator_code_revision=evaluator_code_revision,
    )


def is_partition_consumed(
    prior_receipts: Any,
    partition_fingerprint: str,
) -> bool:
    """Return whether any prior receipt already consumed this partition."""

    if not isinstance(prior_receipts, (list, tuple)):
        return False
    for receipt in prior_receipts:
        if not isinstance(receipt, Mapping):
            continue
        if receipt.get("partition_fingerprint") == partition_fingerprint:
            return True
        if receipt.get("partition_fingerprint") is None:
            payload = _validated_receipt(receipt)
            if (
                payload is not None
                and payload.get("partition_fingerprint") == partition_fingerprint
            ):
                return True
    return False


@dataclass(frozen=True)
class SealedHoldoutEvaluationEvidence:
    """After-cost performance of the frozen champion on the sealed tail."""

    strategy_id: str
    benchmark_role: str
    research_family_id: str
    formula_fingerprint: str
    partition: SealedHoldoutPartition
    sealed_return: Decimal
    benchmark_return: Decimal | None
    excess_return: Decimal | None
    passed_benchmark: bool | None
    sealed_cost: Decimal
    sealed_fill_count: int
    sealed_bar_count: int
    validation_status: str
    assumptions: list[str]
    limitations: list[str]

    def to_json_dict(self) -> dict[str, Any]:
        core = {
            "schema_version": SEALED_HOLDOUT_EVIDENCE_SCHEMA_VERSION,
            "strategy_id": self.strategy_id,
            "benchmark_role": self.benchmark_role,
            "research_family_id": self.research_family_id,
            "formula_fingerprint": self.formula_fingerprint,
            "partition": self.partition.to_json_dict(),
            "partition_fingerprint": self.partition.partition_fingerprint,
            "sealed_return": float(self.sealed_return),
            "benchmark_return": (
                float(self.benchmark_return)
                if self.benchmark_return is not None
                else None
            ),
            "excess_return": (
                float(self.excess_return) if self.excess_return is not None else None
            ),
            "passed_benchmark": self.passed_benchmark,
            "sealed_cost": float(self.sealed_cost),
            "sealed_fill_count": self.sealed_fill_count,
            "sealed_bar_count": self.sealed_bar_count,
            "consumed_once": True,
            "validation_status": self.validation_status,
            "assumptions": list(self.assumptions),
            "limitations": list(self.limitations),
            "persisted_backtest_result_only": True,
            "human_review_required": True,
            "authorizes_execution": False,
            "does_not_change_capital_authority": True,
        }
        return {**core, "evidence_fingerprint": _fingerprint(core)}


def build_sealed_holdout_evaluation(
    *,
    strategy_id: str,
    benchmark_role: str,
    research_family_id: str,
    formula_fingerprint: str,
    partition: SealedHoldoutPartition,
    result: BacktestResult,
    benchmark_return: Decimal | None = None,
    prior_consumption_receipts: Any = (),
    assumptions: list[str] | None = None,
    limitations: list[str] | None = None,
) -> SealedHoldoutEvaluationEvidence:
    """Measure the frozen champion on the sealed tail, exactly once."""

    if is_partition_consumed(
        prior_consumption_receipts, partition.partition_fingerprint
    ):
        raise ValueError("sealed_partition_already_consumed")
    if not str(strategy_id).strip() or not str(benchmark_role).strip():
        raise ValueError("sealed_evaluation_identity_missing")
    if not str(research_family_id).strip():
        raise ValueError("sealed_evaluation_research_family_missing")
    if not str(formula_fingerprint).startswith("sha256:"):
        raise ValueError("sealed_evaluation_formula_fingerprint_invalid")

    sealed_points = [
        (ts, equity)
        for ts, equity in result.equity_curve
        if _session_day(ts) >= partition.sealed_start
    ]
    boundary_points = [
        (ts, equity)
        for ts, equity in result.equity_curve
        if _session_day(ts) < partition.sealed_start
    ]
    fresh = _fresh_sealed_book(result, partition)
    if partition.prospective_start is not None and not fresh:
        raise ValueError("sealed_prospective_fresh_book_required")
    if (
        (not boundary_points and not fresh)
        or not sealed_points
        or (fresh and boundary_points)
    ):
        raise ValueError("sealed_evaluation_insufficient_sealed_bars")
    boundary_equity = result.initial_cash if fresh else boundary_points[-1][1]
    sealed_initial_equity = boundary_equity
    sealed_final_equity = sealed_points[-1][1]
    sealed_fills = [
        fill
        for fill in result.fills
        if _session_day(fill.timestamp) >= partition.sealed_start
    ]
    sealed_cost = sum(
        (fill.commission + fill.slippage for fill in sealed_fills), Decimal("0")
    )
    if sealed_initial_equity == Decimal("0"):
        sealed_return = Decimal("0")
    else:
        sealed_return = (
            sealed_final_equity - sealed_initial_equity
        ) / sealed_initial_equity
    excess_return = (
        sealed_return - benchmark_return if benchmark_return is not None else None
    )
    passed_benchmark = (
        sealed_return > benchmark_return if benchmark_return is not None else None
    )
    validation_status = (
        "sealed_passed"
        if passed_benchmark is True
        else (
            "sealed_failed" if passed_benchmark is False else "benchmark_not_supplied"
        )
    )
    return SealedHoldoutEvaluationEvidence(
        strategy_id=strategy_id,
        benchmark_role=benchmark_role,
        research_family_id=research_family_id,
        formula_fingerprint=formula_fingerprint,
        partition=partition,
        sealed_return=sealed_return,
        benchmark_return=benchmark_return,
        excess_return=excess_return,
        passed_benchmark=passed_benchmark,
        sealed_cost=sealed_cost,
        sealed_fill_count=len(sealed_fills),
        sealed_bar_count=len(sealed_points),
        validation_status=validation_status,
        assumptions=assumptions
        or [
            "Sealed holdout evaluation is computed from a completed deterministic backtest result.",
            "The sealed tail is never exposed to the model before the champion is frozen.",
        ],
        limitations=limitations
        or [
            "Sealed holdout evidence is not investment advice or a profitability guarantee.",
            "A sealed tail measures temporal generalization, not cross-sectional or live-trading generalization.",
        ],
    )


def is_valid_sealed_holdout_evaluation(value: Any) -> bool:
    """Replay and validate a persisted sealed-holdout evaluation."""

    if not isinstance(value, Mapping):
        return False
    payload = dict(value)
    fingerprint = str(payload.pop("evidence_fingerprint", ""))
    if len(fingerprint) != 64 or fingerprint != _fingerprint(payload):
        return False
    if payload.get("schema_version") != SEALED_HOLDOUT_EVIDENCE_SCHEMA_VERSION:
        return False
    if not str(payload.get("strategy_id") or "").strip():
        return False
    if not str(payload.get("benchmark_role") or "").strip():
        return False
    if not str(payload.get("research_family_id") or "").strip():
        return False
    if not str(payload.get("formula_fingerprint") or "").startswith("sha256:"):
        return False
    if payload.get("consumed_once") is not True:
        return False
    if payload.get("persisted_backtest_result_only") is not True:
        return False
    if payload.get("human_review_required") is not True:
        return False
    if payload.get("authorizes_execution") is not False:
        return False
    if payload.get("does_not_change_capital_authority") is not True:
        return False
    partition = _validated_partition(payload.get("partition"))
    if partition is None:
        return False
    if payload.get("partition_fingerprint") != partition.partition_fingerprint:
        return False
    sealed_return = _decimal(payload.get("sealed_return"))
    benchmark_return = _optional_decimal(payload.get("benchmark_return"))
    excess_return = _optional_decimal(payload.get("excess_return"))
    passed_benchmark = payload.get("passed_benchmark")
    sealed_cost = _decimal(payload.get("sealed_cost"))
    sealed_fill_count = _integer(payload.get("sealed_fill_count"))
    sealed_bar_count = _integer(payload.get("sealed_bar_count"))
    if (
        sealed_return is None
        or sealed_cost is None
        or sealed_cost < 0
        or sealed_fill_count is None
        or sealed_fill_count < 0
        or sealed_bar_count is None
        or sealed_bar_count < 1
    ):
        return False
    if benchmark_return is None:
        if excess_return is not None or passed_benchmark is not None:
            return False
    else:
        expected_excess = sealed_return - benchmark_return
        expected_passed = sealed_return > benchmark_return
        if (
            excess_return is None
            or not _close_decimal(excess_return, expected_excess)
            or passed_benchmark is not expected_passed
        ):
            return False
    expected_status = (
        "sealed_passed"
        if passed_benchmark is True
        else (
            "sealed_failed" if passed_benchmark is False else "benchmark_not_supplied"
        )
    )
    if payload.get("validation_status") != expected_status:
        return False
    if not _nonempty_string_list(payload.get("assumptions")):
        return False
    if not _nonempty_string_list(payload.get("limitations")):
        return False
    return True


def _validated_partition(value: Any) -> SealedHoldoutPartition | None:
    if not isinstance(value, Mapping):
        return None
    schema_version = value.get("schema_version")
    prospective = schema_version in (
        {PROSPECTIVE_PARTITION_CONTRACT} | LEGACY_PROSPECTIVE_PARTITION_CONTRACTS
    )
    contiguous = schema_version in (
        {SEALED_PARTITION_CONTRACT} | LEGACY_SEALED_PARTITION_CONTRACTS
    )
    if not prospective and not contiguous:
        return None
    if not prospective and "prospective_start" in value:
        return None
    try:
        partition = SealedHoldoutPartition(
            research_start=_date(value.get("research_start"), "research_start"),
            research_end=_date(value.get("research_end"), "research_end"),
            sealed_start=_date(value.get("sealed_start"), "sealed_start"),
            sealed_end=_date(value.get("sealed_end"), "sealed_end"),
            holdout_fraction=_decimal(value.get("holdout_fraction")),
            prospective_start=(
                _date(value.get("prospective_start"), "prospective_start")
                if prospective
                else None
            ),
        )
    except (ValueError, InvalidOperation, TypeError):
        return None
    if partition.holdout_fraction is None:
        return None
    if float(partition.holdout_fraction) != value.get("holdout_fraction"):
        return None
    return partition


def _validated_receipt(value: Mapping[str, Any]) -> dict[str, Any] | None:
    if value.get("schema_version") != SEALED_CONSUMPTION_RECEIPT_CONTRACT:
        return None
    return dict(value)


def _date(value: Any, field: str) -> date:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field}_invalid")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{field}_invalid") from exc


def _integer(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _decimal(value: Any) -> Decimal | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        normalized = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return None
    return normalized if normalized.is_finite() else None


def _optional_decimal(value: Any) -> Decimal | None:
    return None if value is None else _decimal(value)


def _close_decimal(left: Decimal, right: Decimal) -> bool:
    tolerance = max(
        Decimal("1e-9"),
        max(abs(left), abs(right)) * Decimal("1e-9"),
    )
    return abs(left - right) <= tolerance


def _nonempty_string_list(value: Any) -> bool:
    return (
        isinstance(value, list)
        and bool(value)
        and all(isinstance(item, str) and item.strip() for item in value)
    )


def _fingerprint(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


__all__ = [
    "SEALED_HOLDOUT_EVIDENCE_SCHEMA_VERSION",
    "SealedHoldoutPartition",
    "SealedPartitionConsumptionReceipt",
    "SealedHoldoutEvaluationEvidence",
    "split_sealed_holdout",
    "build_sealed_partition",
    "sealed_return_from_result",
    "build_consumption_receipt",
    "is_partition_consumed",
    "build_sealed_holdout_evaluation",
    "is_valid_sealed_holdout_evaluation",
]


def final_research_evaluation_blocker(value: Any) -> str | None:
    """Validate independent-test evidence and the frozen nominal-trial correction."""
    if not isinstance(value, Mapping) or not value:
        return "independent_final_evaluation_missing"
    try:
        core = dict(value)
        fingerprint = core.pop("evidence_fingerprint", None)
        binding = core.get("reservation", {})
        evaluation = core.get("sealed_evaluation", {})
        correction = binding.get("trial_correction", {})
        correction_core = dict(correction)
        correction_fingerprint = correction_core.pop("evidence_fingerprint", None)
        if (
            fingerprint != _fingerprint(core)
            or core.get("schema_version") != "karkinos.research_final_evaluation.v1"
            or not is_valid_sealed_holdout_evaluation(evaluation)
            or evaluation.get("formula_fingerprint")
            != binding.get("champion_formula_fingerprint")
            or evaluation.get("partition") != binding.get("partition")
            or correction_fingerprint != _fingerprint(correction_core)
            or correction.get("trial_fingerprints")
            != binding.get("trial_family", {}).get("trial_fingerprints")
        ):
            return "independent_final_evaluation_invalid"
        family = binding.get("challenger_family")
        results = core.get("challenger_results")
        comparison = dict(core.get("challenger_comparison") or {})
        comparison_fingerprint = comparison.pop("evidence_fingerprint", None)
        comparison.pop("limitations", None)
        if (
            not isinstance(family, list)
            or len(family) != 8
            or not isinstance(results, list)
            or len(results) != len(family)
            or comparison_fingerprint != _fingerprint(comparison)
            or comparison.get("challenger_count") != len(family)
            or comparison.get("champion_return") != evaluation.get("sealed_return")
        ):
            return "independent_final_challenger_evidence_invalid"
        for expected, measured in zip(family, results, strict=True):
            if measured.get("label") != expected.get("label") or measured.get(
                "formula_fingerprint"
            ) != "sha256:" + _fingerprint(expected.get("formula_ast") or {}):
                return "independent_final_challenger_evidence_invalid"
        returns = [_decimal(item["sealed_return"]) for item in results]
        formula_sources = binding.get("formula_comparators", {})
        formula_results = core.get("formula_comparator_results", [])
        if (
            not isinstance(formula_sources, Mapping)
            or not isinstance(formula_results, list)
            or len(formula_results) != len(formula_sources)
            or {item["label"] for item in formula_results} != set(formula_sources)
        ):
            return "independent_final_formula_comparator_evidence_invalid"
        reserved_labels = {
            "candidate",
            "frozen_baseline",
            "incumbent",
            *(item["label"] for item in family),
        }
        executions = set()
        if formula_sources:
            executions.update(
                {
                    _fingerprint(binding["baseline_formula_ast"]),
                    binding["champion_formula_fingerprint"].removeprefix("sha256:"),
                    *(_fingerprint(item["formula_ast"]) for item in family),
                }
            )
            if binding.get("incumbent"):
                executions.add(_fingerprint(binding["incumbent"]["formula_ast"]))
        for measured in formula_results:
            label = measured["label"]
            expected = formula_sources[label]
            formula = expected["formula_binding"]
            execution = _fingerprint(formula["formula_ast"])
            if (
                not isinstance(label, str)
                or not label.strip()
                or label != label.strip()
                or label in reserved_labels
                or execution in executions
                or expected["formula_fingerprint"] != "sha256:" + _fingerprint(formula)
                or any(
                    measured.get(key) != expected[key]
                    for key in (
                        "source_result_id",
                        "source_fingerprint",
                        "formula_fingerprint",
                    )
                )
            ):
                return "independent_final_formula_comparator_evidence_invalid"
            executions.add(execution)
        formula_returns = [_decimal(item["sealed_return"]) for item in formula_results]
        validation_policy = binding.get("simulation_policy") or binding.get(
            "publication_grant", {}
        )
        profile = validation_policy.get("statistical_policy", {})
        from server.contracts.recommendation_publication import (
            is_final_statistical_policy,
        )

        primary_comparator = is_final_statistical_policy(profile)
        benchmark = max(
            _decimal(core["baseline_sealed_return"]), *returns, *formula_returns
        )
        benchmark_matches = _decimal(evaluation["benchmark_return"]) == benchmark
        if primary_comparator:
            from analytics.deployment_validation import compare_session_curves

            curves = core["session_curves"]
            labels = {
                "frozen_baseline",
                *(item["label"] for item in family),
                *formula_sources,
            }
            if binding.get("incumbent"):
                labels.add("incumbent")
            if (
                not binding.get("deployment_scope")
                or set(curves["comparators"]) != labels
                or binding["partition"]["sealed_end"] != profile["decision_checkpoint"]
                or evaluation["benchmark_role"]
                != "frozen_primary_comparator:" + profile["primary_comparator"]
            ):
                return "independent_final_primary_binding_invalid"
            from server.contracts.recommendation_publication import (
                is_final_calendar_timing,
            )

            if is_final_calendar_timing(profile.get("calendar_verification_timing")):
                if (
                    binding.get("checkpoint_resolution")
                    != {
                        "calendar_verification_timing": profile[
                            "calendar_verification_timing"
                        ],
                        "last_session_on_or_before": profile["decision_checkpoint"],
                    }
                    or "effective_checkpoint" in binding
                ):
                    return "independent_final_primary_binding_invalid"
                checkpoint = core["deployment_assessment"]["effective_checkpoint"]
                if date.fromisoformat(checkpoint) > date.fromisoformat(
                    profile["decision_checkpoint"]
                ):
                    return "independent_final_primary_binding_invalid"
            else:
                if "checkpoint_resolution" in binding:
                    return "independent_final_primary_binding_invalid"
                checkpoint = binding["effective_checkpoint"]
            uncertainty = compare_session_curves(
                candidate=curves["candidate"],
                comparators=curves["comparators"],
                initial_cash=binding["initial_cash"],
                policy=profile,
                seed=core["sealed_test_id"],
                policy_fingerprint=validation_policy["statistical_policy_fingerprint"],
                comparator_bindings=profile["comparator_bindings"],
                effective_checkpoint=checkpoint,
            )
            if core["deployment_assessment"]["uncertainty"] != uncertainty:
                return "deployment_uncertainty_drift"
            cash = _decimal(binding["initial_cash"])
            primary_terminal = _decimal(
                curves["comparators"][profile["primary_comparator"]][-1][1]
            )
            candidate_terminal = _decimal(curves["candidate"][-1][1])
            sealed_return = _decimal(evaluation["sealed_return"])
            saved_benchmark = _decimal(evaluation["benchmark_return"])
            if (
                cash is None
                or cash <= 0
                or primary_terminal is None
                or candidate_terminal is None
                or sealed_return is None
                or saved_benchmark is None
            ):
                return "independent_final_primary_binding_invalid"
            if not _close_decimal(
                sealed_return,
                candidate_terminal / cash - 1,
            ):
                return "independent_final_primary_binding_invalid"
            reported_returns = {
                "frozen_baseline": core["baseline_sealed_return"],
                **{item["label"]: item["sealed_return"] for item in results},
                **{item["label"]: item["sealed_return"] for item in formula_results},
            }
            for label, reported in reported_returns.items():
                reported_return = _decimal(reported)
                terminal = _decimal(curves["comparators"][label][-1][1])
                if (
                    reported_return is None
                    or terminal is None
                    or not _close_decimal(reported_return, terminal / cash - 1)
                ):
                    return "independent_final_comparator_return_drift"
            benchmark_matches = _close_decimal(
                saved_benchmark, primary_terminal / cash - 1
            )
        if (
            _decimal(comparison["challenger_max_return"]) != max(returns)
            or not benchmark_matches
            or not binding.get("execution_cost_assumptions")
            or binding.get("sealed_book_policy")
            != "fresh_equal_notional_history_warmup_final_bar_target.v1"
        ):
            return "independent_final_challenger_evidence_invalid"
        code = dict(binding.get("code_binding") or {})
        code_fingerprint = code.pop("fingerprint", None)
        if (
            code_fingerprint != _fingerprint(code)
            or code.get("purpose") != "frozen_future_evaluation_implementation"
            or code.get("verifies_historical_research_code") is not False
            or not code.get("files")
        ):
            return "independent_final_execution_code_binding_invalid"
        if evaluation.get("passed_benchmark") is not True:
            return "independent_final_excess_not_positive"
        # A loss against a more negative comparator is not a positive net
        # return. Keep the original comparison intact for historical replay.
        net = _decimal(evaluation.get("sealed_return"))
        if net is None or net <= 0:
            return "independent_final_net_return_not_positive"
        if binding.get("deployment_scope"):
            assessment = dict(core.get("deployment_assessment") or {})
            assessment_fp = assessment.pop("evidence_fingerprint", None)
            if (
                assessment_fp != _fingerprint(assessment)
                or assessment.get("status") != "pass"
            ):
                return "deployment_validation_not_pass"
            if assessment.get("deployment_scope_fingerprint") != binding[
                "deployment_scope"
            ].get("deployment_scope_fingerprint"):
                return "deployment_scope_mismatch"
            return None
        if (
            correction.get("status") != "assessed"
            or correction.get("significant_at_0_95") is not True
        ):
            return "multiple_testing_correction_not_significant"
    except (TypeError, ValueError, KeyError, AttributeError):
        return "independent_final_evaluation_invalid"
    return None


def _session_day(stamp: datetime) -> date:
    from zoneinfo import ZoneInfo

    return (
        stamp.astimezone(ZoneInfo("Asia/Shanghai")).date()
        if stamp.tzinfo is not None
        else stamp.date()
    )
