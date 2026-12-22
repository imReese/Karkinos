"""Evidence-bound, human-only post-decision reviews.

The review target is rebuilt exclusively from persisted signal, risk, order,
fill, ledger, and valuation facts.  Recording a review appends audit evidence;
it never mutates those facts or grants trading authority.
"""

from __future__ import annotations

from typing import Any

from server.contracts.decision_outcome_review import (
    DECISION_OUTCOME_REVIEW_CONFIRMATION,
    DECISION_OUTCOME_REVIEW_CONTRACT_VERSION,
    DecisionOutcomeReviewRejected,
    DecisionOutcomeReviewReplay,
    DecisionOutcomeReviewRequest,
    DecisionOutcomeReviewResult,
    DecisionOutcomeReviewTarget,
    DecisionOutcomeReviewTargetDrift,
    StoredDecisionOutcomeReview,
)
from server.contracts.idempotency import IdempotencyConflict
from server.persistence.decision_outcome_reviews import DecisionOutcomeReviewStore
from server.services.decision.daily_decision_report import (
    get_daily_decision_report,
    ticket_publication,
)
from server.services.decision.decision_review_target import (
    build_decision_outcome_review_target,
)


class DecisionOutcomeReviewService:
    """Preview, record, and revalidate one human post-decision review."""

    def __init__(self, *, db: Any, store: DecisionOutcomeReviewStore, now) -> None:
        self._db = db
        self._store = store
        self._now = now

    def preview(self, signal_id: int) -> DecisionOutcomeReviewTarget:
        return build_decision_outcome_review_target(db=self._db, signal_id=signal_id)

    def review(
        self,
        signal_id: int,
        request: DecisionOutcomeReviewRequest,
    ) -> DecisionOutcomeReviewResult:
        existing = self._store.get_by_idempotency_key(request.idempotency_key)
        target = self.preview(signal_id)
        if existing is not None:
            if (
                existing.signal_id != signal_id
                or existing.request_fingerprint != request.fingerprint
                or existing.target_fingerprint != request.expected_target_fingerprint
            ):
                raise IdempotencyConflict(
                    "decision review idempotency key was reused with different input"
                )
            return self._result(existing, reused=True)
        if request.expected_target_fingerprint != target.fingerprint:
            raise DecisionOutcomeReviewTargetDrift(
                "decision review target changed; preview the persisted evidence again"
            )
        _validate_review_semantics(request=request, target=target)
        if request.ticket_feedback:
            _validate_ticket_feedback(self._db, request, target)
        review, reused = self._store.record(
            signal_id=signal_id,
            target=target,
            request=request,
            created_at=self._now(),
        )
        return self._result(review, reused=reused)

    def get(self, review_id: str) -> DecisionOutcomeReviewResult:
        return self._result(self._store.get(review_id), reused=True)

    def replay(self, review_id: str) -> DecisionOutcomeReviewReplay:
        return self._store.verify_replay(review_id)

    def _result(
        self,
        review: StoredDecisionOutcomeReview,
        *,
        reused: bool,
    ) -> DecisionOutcomeReviewResult:
        current_target = self.preview(review.signal_id)
        return DecisionOutcomeReviewResult(
            review=review,
            current_target=current_target,
            audit_replay=self._store.verify_replay(review.review_id),
            reused=reused,
        )


def _validate_review_semantics(
    *,
    request: DecisionOutcomeReviewRequest,
    target: DecisionOutcomeReviewTarget,
) -> None:
    if request.outcome not in target.allowed_outcomes:
        raise DecisionOutcomeReviewRejected(
            f"outcome is not supported by current evidence: {request.outcome}"
        )
    if request.outcome in {"evidence_supported", "evidence_not_supported"}:
        if request.user_decision != "acted":
            raise DecisionOutcomeReviewRejected(
                "evidence outcome requires user_decision=acted"
            )
    elif request.outcome == "risk_gate_validated":
        if request.user_decision not in {"blocked", "ignored"}:
            raise DecisionOutcomeReviewRejected(
                "risk-gate outcome requires a blocked or ignored decision"
            )
    elif request.outcome == "not_executed":
        if request.user_decision not in {"ignored", "deferred", "blocked"}:
            raise DecisionOutcomeReviewRejected(
                "not-executed outcome cannot be recorded as acted"
            )


def _validate_ticket_feedback(
    db: Any, request: DecisionOutcomeReviewRequest, target: DecisionOutcomeReviewTarget
) -> None:
    # Reopen the exact daily publication. The journal alone has no ticket terms.
    feedback = request.ticket_feedback
    assert feedback is not None
    report = get_daily_decision_report(db, feedback.report_date, formal_only=True)
    rows = [c for c in report["candidates"] if c["signal_id"] == target.signal_id]
    if len(rows) != 1 or not ticket_publication(report):
        raise DecisionOutcomeReviewRejected("unique published ticket required")
    review = rows[0].get("account_review") or {}
    binding = review.get("feedback_target") or {}
    if (
        binding.get("ticket_fingerprint") != feedback.ticket_fingerprint
        or binding.get("target_fingerprint") != target.fingerprint
        or binding.get("previous_review_id") != feedback.previous_review_id
    ):
        raise DecisionOutcomeReviewTargetDrift("ticket or feedback changed")
    if feedback.status == "not_executed":
        if request.outcome != "not_executed":
            raise DecisionOutcomeReviewRejected("explicit non-execution required")
        return
    planned = review["plan"]["quantity"]
    if (
        request.user_decision != "acted"
        or request.outcome != "inconclusive"
        or feedback.quantity is None
        or feedback.quantity > planned
        or (feedback.quantity == planned) != (feedback.status == "filled")
    ):
        raise DecisionOutcomeReviewRejected("reported fill does not match ticket terms")
