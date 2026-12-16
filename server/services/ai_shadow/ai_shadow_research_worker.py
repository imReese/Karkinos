"""Independent lease-backed process for external shadow research."""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from server.ai_runtime.contracts import content_fingerprint
from server.ai_runtime.provider_call_window import (
    DEEPSEEK_PROVIDER_CALL_WINDOW_POLICY,
    ProviderExecutionFence,
    ProviderExecutionFenced,
)
from server.contracts.ai_shadow_research_automation import (
    SHADOW_RESEARCH_MINIMUM_OFF_PEAK_RUNWAY_SECONDS,
    SHADOW_RESEARCH_POLICY_ID,
    ShadowResearchPolicy,
)
from server.dependencies import AppState
from server.persistence.connection import is_sqlite_lock_contention
from server.release_activation import wait_for_release_activation
from server.services.ai_shadow.ai_shadow_research_job_scheduler import (
    shadow_research_provider_config_fingerprint,
)

logger = logging.getLogger(__name__)

AI_SHADOW_RESEARCH_WORKER_LEASE_SECONDS = 90
AI_SHADOW_RESEARCH_WORKER_HEARTBEAT_SECONDS = 30
AI_SHADOW_RESEARCH_WORKER_POLL_SECONDS = 5
AI_SHADOW_RESEARCH_WORKER_RETRY_SECONDS = 300
AI_SHADOW_RESEARCH_WORKER_MAX_RUNTIME_ATTEMPTS = 3

_FATAL_NON_RETRYABLE_FAILURE_CODES = frozenset(
    {
        "blocked_by_kill_switch",
        "shadow_research_policy_paused",
        "shadow_research_policy_changed",
        "simulation_policy_disabled",
        "research_worker_provider_config_changed",
        "research_worker_provider_window_policy_changed",
        "research_worker_job_deadline_elapsed",
        "research_worker_clock_timezone_missing",
        "research_worker_provider_window_blocked",
        "deepseek_peak_pricing_window",
        "deepseek_off_peak_runway_insufficient",
        "forward_seed_verified_job_failed",
    }
)


class ShadowResearchRunner(Protocol):
    async def run_once(self) -> dict[str, Any]: ...


class ShadowResearchWorkerJobStore(Protocol):
    def claim_next(self, **kwargs: Any) -> dict[str, Any] | None: ...

    def renew_lease(self, **kwargs: Any) -> bool: ...

    def complete(self, **kwargs: Any) -> bool: ...

    def fail(self, **kwargs: Any) -> bool: ...

    def reschedule(self, **kwargs: Any) -> bool: ...

    def lease_is_current(self, **kwargs: Any) -> bool: ...

    def begin_provider_send(self, **kwargs: Any) -> str | None: ...

    def finish_provider_send(self, **kwargs: Any) -> bool: ...

    def get(self, job_id: str) -> dict[str, Any] | None: ...


class AiShadowResearchWorkerLeaseLost(RuntimeError):
    """Raised when an old worker generation may no longer commit a result."""


class AiShadowResearchWorker:
    """Claim one durable job and run provider research outside the API process."""

    def __init__(
        self,
        *,
        state: AppState,
        store: ShadowResearchWorkerJobStore,
        service_builder: (
            Callable[[ProviderExecutionFence], ShadowResearchRunner] | None
        ) = None,
        lease_owner: str | None = None,
        now: Callable[[], datetime] | None = None,
        lease_seconds: int = AI_SHADOW_RESEARCH_WORKER_LEASE_SECONDS,
        heartbeat_seconds: int = AI_SHADOW_RESEARCH_WORKER_HEARTBEAT_SECONDS,
        retry_seconds: int = AI_SHADOW_RESEARCH_WORKER_RETRY_SECONDS,
    ) -> None:
        self._state = state
        self._db = state.require_database()
        self._store = store
        self._service_builder = service_builder or self._build_external_service
        self._lease_owner = lease_owner or (
            f"research-worker:{os.getpid()}:{uuid.uuid4().hex}"
        )
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._lease_seconds = lease_seconds
        self._heartbeat_seconds = heartbeat_seconds
        self._retry_seconds = retry_seconds

    async def run_one(self) -> dict[str, Any] | None:
        """Claim and execute at most one job, returning its bounded outcome."""

        claimed_at = self._now()
        job = await asyncio.to_thread(
            self._store.claim_next,
            lease_owner=self._lease_owner,
            claimed_at=claimed_at,
            lease_seconds=self._lease_seconds,
        )
        if job is None:
            return None
        job_id = str(job["run_id"])
        payload = dict(job["payload"])
        lease_generation = int(payload["lease_generation"])
        try:
            delay = self._admission_delay(payload)
            if delay is not None:
                result = delay
            else:
                execution_fence = _WorkerProviderExecutionFence(
                    worker=self,
                    job_id=job_id,
                    lease_generation=lease_generation,
                )
                runner = self._service_builder(execution_fence)
                result = await self._run_with_lease(
                    job_id=job_id,
                    lease_generation=lease_generation,
                    runner=runner,
                )
        except asyncio.CancelledError:
            # Do not release an uncertain attempt.  The durable lease expires and
            # a fresh worker generation may take it over without old-owner commit.
            raise
        except AiShadowResearchWorkerLeaseLost:
            raise
        except ProviderExecutionFenced as exc:
            raise AiShadowResearchWorkerLeaseLost(str(exc)) from exc
        except Exception as exc:
            logger.exception("AiShadowResearchWorker execution failed: %s", exc)
            result = {
                "run_status": "failed",
                "failure_code": _failure_code(exc),
            }

        now = self._now()
        run_status = str(result.get("run_status") or result.get("status") or "")
        deadline = datetime.fromisoformat(str(payload["deadline_at"]))
        latest_start = deadline - timedelta(
            seconds=SHADOW_RESEARCH_MINIMUM_OFF_PEAK_RUNWAY_SECONDS
        )
        if (
            run_status == "awaiting_verified_research_inputs"
            and _dependency_blocker(result).get("code")
            == "forward_seed_verified_job_failed"
        ):
            # A terminal capture failure needs evidence repair. Reclaiming the
            # same model job cannot turn the same failed input into a success.
            run_status = "failed"
            result = {
                "run_status": run_status,
                "failure_code": "forward_seed_verified_job_failed",
            }
        if run_status == "completed":
            committed = await asyncio.to_thread(
                self._store.complete,
                job_id=job_id,
                lease_owner=self._lease_owner,
                lease_generation=lease_generation,
                completed_at=now,
                result=result,
            )
            disposition = "completed"
        elif run_status in {
            "waiting_for_market_close",
            "blocked_by_market_evidence",
            "blocked_by_account_evidence",
            "deferred_for_provider_off_peak",
            "awaiting_verified_research_inputs",
            "awaiting_independent_validation",
        }:
            blocker = _dependency_blocker(result)
            next_at = _retry_at(result, now=now, retry_seconds=self._retry_seconds)
            reason = blocker.get("code") or result.get("failure_code") or run_status
            result = {
                **result,
                "failure_code": _safe_code(str(reason), run_status),
                "next_eligible_at": next_at.isoformat(),
            }
            # Data jobs can progress separately. Do not send or claim a model
            # batch in a window too short to complete the reviewed workload.
            expires = next_at >= latest_start
            committed = await asyncio.to_thread(
                self._store.reschedule,
                job_id=job_id,
                lease_owner=self._lease_owner,
                lease_generation=lease_generation,
                rescheduled_at=now,
                available_at=deadline if expires else next_at,
                result=result,
                failure_attempt_count=0,
            )
            disposition = "expired" if expires else "rescheduled"
        else:
            if run_status == "running" and result.get("reused") is True:
                result = {
                    **result,
                    "run_status": "failed",
                    "failure_code": "research_run_incomplete_requires_reconciliation",
                }
            failure_code = str(result.get("failure_code") or "")
            current_failures = int(payload.get("failure_attempt_count") or 0)
            next_failure_count = current_failures + 1
            backoff_seconds = min(300, 60 * (2 ** min(current_failures, 3)))
            next_at = now + timedelta(seconds=backoff_seconds)
            is_fatal = failure_code in _FATAL_NON_RETRYABLE_FAILURE_CODES

            if (
                not is_fatal
                and next_failure_count < AI_SHADOW_RESEARCH_WORKER_MAX_RUNTIME_ATTEMPTS
                and next_at < latest_start
            ):
                committed = await asyncio.to_thread(
                    self._store.reschedule,
                    job_id=job_id,
                    lease_owner=self._lease_owner,
                    lease_generation=lease_generation,
                    rescheduled_at=now,
                    available_at=next_at,
                    result=result,
                    failure_attempt_count=next_failure_count,
                )
                disposition = "rescheduled"
            else:
                committed = await asyncio.to_thread(
                    self._store.fail,
                    job_id=job_id,
                    lease_owner=self._lease_owner,
                    lease_generation=lease_generation,
                    failed_at=now,
                    result=result,
                )
                disposition = "failed"
        if not committed:
            raise AiShadowResearchWorkerLeaseLost(
                "research_worker_lease_lost_before_commit"
            )
        return {
            "job_id": job_id,
            "disposition": disposition,
            "run_status": result.get("run_status"),
            "failure_code": result.get("failure_code"),
            "provider_research_only": True,
            "broker_submission_enabled": False,
            "execution_authority_granted": False,
            "capital_authority_granted": False,
        }

    async def run_forever(
        self,
        *,
        poll_seconds: float = AI_SHADOW_RESEARCH_WORKER_POLL_SECONDS,
    ) -> None:
        while True:
            await wait_for_release_activation()
            try:
                outcome = await self.run_one()
            except asyncio.CancelledError:
                raise
            except AiShadowResearchWorkerLeaseLost:
                logger.warning("Shadow research worker lease was lost", exc_info=True)
                outcome = None
            except Exception:
                logger.warning("Shadow research worker failed closed", exc_info=True)
                outcome = None
            if outcome is None:
                await asyncio.sleep(max(0.1, poll_seconds))

    def _admission_delay(self, payload: Mapping[str, Any]) -> dict[str, Any] | None:
        self._require_current_authority(payload)
        now = self._now()
        decision = DEEPSEEK_PROVIDER_CALL_WINDOW_POLICY.evaluate(
            now,
            minimum_runway=timedelta(
                seconds=SHADOW_RESEARCH_MINIMUM_OFF_PEAK_RUNWAY_SECONDS
            ),
        )
        if decision.allowed:
            return None
        return {
            "run_status": "deferred_for_provider_off_peak",
            "failure_code": decision.failure_code
            or "research_worker_provider_window_blocked",
            "next_eligible_at": decision.next_eligible_at,
        }

    def _require_current_authority(self, payload: Mapping[str, Any]) -> None:
        now = self._now()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("research_worker_clock_timezone_missing")
        deadline = datetime.fromisoformat(str(payload["deadline_at"]))
        if now >= deadline:
            raise ValueError("research_worker_job_deadline_elapsed")
        policy = ShadowResearchPolicy.from_mapping(
            self._db.get_automation_policy_sync(SHADOW_RESEARCH_POLICY_ID)
        )
        if not policy.enabled:
            raise PermissionError("shadow_research_policy_paused")
        if content_fingerprint(policy.to_dict()) != payload.get("policy_fingerprint"):
            raise PermissionError("shadow_research_policy_changed")
        if policy.simulation_revoked:
            raise PermissionError("simulation_policy_disabled")
        controls = self._state.trading_controls
        if controls is None or controls.snapshot().kill_switch_enabled:
            raise PermissionError("blocked_by_kill_switch")
        ai_config = getattr(self._state.require_config(), "ai", None)
        if shadow_research_provider_config_fingerprint(ai_config) != payload.get(
            "provider_config_fingerprint"
        ):
            raise PermissionError("research_worker_provider_config_changed")
        if DEEPSEEK_PROVIDER_CALL_WINDOW_POLICY.fingerprint != payload.get(
            "provider_window_policy_fingerprint"
        ):
            raise PermissionError("research_worker_provider_window_policy_changed")

    def _require_current_execution(self, *, job_id: str, lease_generation: int) -> None:
        now = self._now()
        if not self._store.lease_is_current(
            job_id=job_id,
            lease_owner=self._lease_owner,
            lease_generation=lease_generation,
            checked_at=now,
        ):
            raise ProviderExecutionFenced("research_worker_lease_generation_fenced")
        job = self._store.get(job_id)
        if job is None:
            raise ProviderExecutionFenced("research_worker_job_missing")
        try:
            self._require_current_authority(job["payload"])
        except Exception as exc:
            raise ProviderExecutionFenced(_failure_code(exc)) from exc

    async def _run_with_lease(
        self,
        *,
        job_id: str,
        lease_generation: int,
        runner: ShadowResearchRunner,
    ) -> dict[str, Any]:
        job = await asyncio.to_thread(self._store.get, job_id)
        if job is None:
            raise AiShadowResearchWorkerLeaseLost("research_worker_job_missing")
        deadline = datetime.fromisoformat(str(job["payload"]["deadline_at"]))
        remaining = (deadline - self._now().astimezone(deadline.tzinfo)).total_seconds()
        if remaining <= 0:
            raise TimeoutError("research_worker_job_deadline_elapsed")
        runner_task = asyncio.create_task(runner.run_once())
        # Dataset verification and local research are allowed to perform
        # synchronous work. Their event loop must not own the lease's clock.
        stopped = threading.Event()
        lease_errors: list[Exception] = []
        loop = asyncio.get_running_loop()

        def heartbeat() -> None:
            interval = self._heartbeat_seconds
            while not stopped.wait(interval):
                try:
                    renewed = self._store.renew_lease(
                        job_id=job_id,
                        lease_owner=self._lease_owner,
                        lease_generation=lease_generation,
                        renewed_at=self._now(),
                        lease_seconds=self._lease_seconds,
                    )
                    if not renewed:
                        raise AiShadowResearchWorkerLeaseLost(
                            "research_worker_lease_renewal_failed"
                        )
                    interval = self._heartbeat_seconds
                except Exception as exc:
                    if is_sqlite_lock_contention(exc):
                        # A transient writer conflict is not a lease transfer.
                        # The store checks the original generation and expiry
                        # again with a fresh clock at the next renewal.
                        interval = min(1, self._heartbeat_seconds)
                        continue
                    lease_errors.append(exc)
                    loop.call_soon_threadsafe(runner_task.cancel)
                    return

        keeper = threading.Thread(
            target=heartbeat, name="shadow-research-lease", daemon=True
        )
        keeper.start()
        try:
            result = await asyncio.wait_for(runner_task, timeout=remaining)
        except asyncio.CancelledError:
            if lease_errors:
                raise AiShadowResearchWorkerLeaseLost(
                    "research_worker_lease_renewal_failed"
                ) from lease_errors[0]
            raise
        finally:
            stopped.set()
            await asyncio.to_thread(keeper.join)
        if lease_errors:
            raise AiShadowResearchWorkerLeaseLost(
                "research_worker_lease_renewal_failed"
            ) from lease_errors[0]
        return result

    def _build_external_service(
        self, execution_fence: ProviderExecutionFence
    ) -> ShadowResearchRunner:
        # This is the sole automatic composition edge allowed to construct the
        # external provider-backed strategy-research path.
        from server.composition.ai_application_services import (
            build_shadow_research_write_service,
        )

        return build_shadow_research_write_service(
            self._state,
            provider_execution_fence=execution_fence,
        )


class _WorkerProviderExecutionFence:
    def __init__(
        self,
        *,
        worker: AiShadowResearchWorker,
        job_id: str,
        lease_generation: int,
    ) -> None:
        self._worker = worker
        self._job_id = job_id
        self._lease_generation = lease_generation

    def require_current(self) -> None:
        self._worker._require_current_execution(
            job_id=self._job_id,
            lease_generation=self._lease_generation,
        )

    def begin_provider_send(self, *, timeout_seconds: float) -> object:
        self.require_current()
        token = self._worker._store.begin_provider_send(
            job_id=self._job_id,
            lease_owner=self._worker._lease_owner,
            lease_generation=self._lease_generation,
            started_at=self._worker._now(),
            timeout_seconds=timeout_seconds,
        )
        if token is None:
            raise ProviderExecutionFenced("research_worker_provider_send_fenced")
        return token

    def finish_provider_send(self, token: object) -> None:
        if not isinstance(token, str) or not self._worker._store.finish_provider_send(
            job_id=self._job_id,
            lease_owner=self._worker._lease_owner,
            lease_generation=self._lease_generation,
            token=token,
            finished_at=self._worker._now(),
        ):
            raise ProviderExecutionFenced("research_worker_provider_response_fenced")
        self.require_current()


def _dependency_blocker(result: Mapping[str, Any]) -> Mapping[str, Any]:
    forward = result.get("forward_validation")
    blocker = forward.get("last_blocker") if isinstance(forward, Mapping) else None
    return blocker if isinstance(blocker, Mapping) else {}


def _retry_at(
    result: Mapping[str, Any], *, now: datetime, retry_seconds: int
) -> datetime:
    times = []
    for value in (
        result.get("next_eligible_at"),
        _dependency_blocker(result).get("available_at"),
    ):
        if not value:
            continue
        try:
            instant = datetime.fromisoformat(str(value))
        except ValueError:
            continue
        if instant.utcoffset() is not None and instant > now:
            times.append(instant.astimezone(timezone.utc))
    return max(times) if times else now + timedelta(seconds=retry_seconds)


def _failure_code(exc: Exception) -> str:
    return _safe_code(str(exc), type(exc).__name__)


def _safe_code(value: str, fallback: str) -> str:
    value = value.strip()
    if (
        value
        and len(value) <= 160
        and all(character.isalnum() or character in "_:-." for character in value)
    ):
        return value
    return fallback
