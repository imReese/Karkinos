"""Process-shared SDK admission. Operational counters never certify market data."""

from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from data.market.provider_requests import ProviderRequestDeferred
from server.contracts.jobs import job_time
from server.market_request_policy import (
    BAOSTOCK_DENIAL_DELAY,
    BAOSTOCK_DENIED_CODE,
    ENDPOINTS,
    latest_baostock_status,
    request_limits,
)
from server.persistence.automation_runs import AutomationRunRepository
from server.persistence.connection import connect_sqlite, immediate_transaction

_SH = ZoneInfo("Asia/Shanghai")
_PREFIX = "market_sdk:"
_START = _PREFIX + "first_day"
_JobGuard = Callable[[sqlite3.Connection, datetime], None]
_CapacityCheck = Callable[[sqlite3.Connection, str, datetime], bool]
_job: ContextVar[tuple[bool, _JobGuard | None, _CapacityCheck | None]] = ContextVar(
    "market_sdk_job", default=(False, None, None)
)


@contextmanager
def request_job(
    *, background: bool, guard: _JobGuard, capacity: _CapacityCheck | None = None
) -> Iterator[None]:
    token = _job.set((background, guard, capacity))
    try:
        yield
    finally:
        _job.reset(token)


def _day(now: datetime) -> str:
    return now.astimezone(_SH).date().isoformat()


def _midnight(now: datetime) -> datetime:
    return datetime.combine(
        now.astimezone(_SH).date() + timedelta(days=1), time.min, _SH
    ).astimezone(timezone.utc)


def _read(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    row = conn.execute(
        "SELECT value_json FROM runtime_controls WHERE key=?", (key,)
    ).fetchone()
    return json.loads(row[0]) if row else {}


def _save(
    conn: sqlite3.Connection, key: str, state: dict[str, Any], now: datetime
) -> None:
    conn.execute(
        """
        INSERT INTO runtime_controls(key,value_json,updated_at) VALUES(?,?,?)
        ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json,
        updated_at=excluded.updated_at
        """,
        (key, json.dumps(state, separators=(",", ":")), job_time(now)),
    )


def _roll(state: dict[str, Any], now: datetime) -> None:
    if state.get("day", "") > _day(now):
        raise ValueError("market_sdk_clock_moved_backwards")
    if state.get("day") != _day(now):
        state.update(day=_day(now), used=0, completed=0, failed=0, deferred=0)
    state["starts"] = [t for t in state.get("starts", []) if t > now.timestamp() - 3600]


def _enforcing(mode: str, first: dict[str, Any], now: datetime) -> bool:
    return mode == "enforce" or (
        mode == "next_day" and bool(first) and _day(now) > first["day"]
    )


def _blocked(
    state: dict[str, Any], limits: dict[str, int], now: datetime, background: bool
) -> tuple[datetime, str] | None:
    reasons = []
    until = state.get("cooldown_until")
    if until and datetime.fromisoformat(until) > now:
        reasons.append((datetime.fromisoformat(until), state["cooldown_reason"]))
    for key, seconds in (("daily", 0), ("hour", 3600), ("minute", 60)):
        cap = (
            limits.get("background_" + key, limits.get(key))
            if background
            else limits.get(key)
        )
        if not cap:
            continue
        if not seconds:
            if state["used"] >= cap:
                reasons.append((_midnight(now), "sdk_day_limit"))
        elif len(state["starts"]) >= cap:
            release = state["starts"][-cap] + seconds
            if release > now.timestamp():
                reasons.append(
                    (
                        datetime.fromtimestamp(release, timezone.utc),
                        "sdk_" + key + "_limit",
                    )
                )
    return max(reasons, default=None)


def _provider_failure(
    endpoint: str, exc: Exception, now: datetime
) -> tuple[str, datetime | None]:
    if (
        endpoint == "baostock.login"
        and getattr(exc, "provider_code", None) == BAOSTOCK_DENIED_CODE
    ):
        return "provider_permission_denied", now + BAOSTOCK_DENIAL_DELAY
    # Never persist SDK messages, URLs or authentication parameters.
    msg = str(exc).lower()
    if any(
        word in msg
        for word in (
            "没有接口",
            "没有访问",
            "权限不足",
            "无权限",
            "no permission",
            "permission denied",
        )
    ):
        return "provider_permission_denied", _midnight(now)
    response = getattr(exc, "response", None)
    retry = (getattr(response, "headers", {}) or {}).get("Retry-After", "")
    if getattr(response, "status_code", None) == 429 or re.search(
        r"频率超限|访问频次|每(?:分钟|小时|天)最多|限频|rate limit|too many requests|\b429\b",
        msg,
    ):
        delay = (
            3600
            if "小时" in msg or "hour" in msg
            else 86400
            if "天" in msg or "per day" in msg
            else 60
        )
        if str(retry).isdigit() and len(str(retry)) <= 8:
            delay = max(1, int(retry))
        return "provider_rate_limited", now + timedelta(seconds=delay)
    return "provider_request_failed", None


def _cooldown(
    conn: sqlite3.Connection,
    endpoint: str,
    state: dict,
    limits: dict,
    now: datetime,
    background: bool,
):
    local = _blocked(state, limits, now, background)
    shared = _read(conn, _PREFIX + "account:" + endpoint.split(".")[0])
    account = _blocked(shared, {}, now, background)
    # Transient transport failures are scoped to history on this endpoint.
    # Never impose this local backoff on a live or forward-priority request.
    history = None
    if background and state.get("history_retry_at"):
        retry_at = datetime.fromisoformat(state["history_retry_at"])
        if retry_at > now:
            history = retry_at, "history_transport_backoff"
    return max((b for b in (local, account, history) if b), default=None)


class MarketRequestBudget:
    """One local counter per endpoint for all clients in the same workspace."""

    def __init__(
        self, path: Path, config: object, *, clock: Callable[[], datetime] | None = None
    ):
        self.path = path
        self.mode, self.limits = request_limits(config)
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def start(self) -> None:
        """Pin rollout to the workspace's first managed startup, including quiet days."""
        with (
            closing(connect_sqlite(self.path, timeout=2)) as conn,
            immediate_transaction(conn),
        ):
            now = self.clock()
            if not _read(conn, _START):
                _save(conn, _START, {"day": _day(now), "since": job_time(now)}, now)

            # A roster denial recorded before login accounting must survive upgrade.
            key = _PREFIX + "baostock.login"
            if _read(conn, key):
                return
            status, until = latest_baostock_status(AutomationRunRepository(self.path))
            if (
                until
                and until > now
                and status.get("code") == BAOSTOCK_DENIED_CODE
                and status.get("primary") == "access_denied"
            ):
                _save(
                    conn,
                    key,
                    {
                        "cooldown_until": job_time(until),
                        "cooldown_reason": "provider_permission_denied",
                    },
                    now,
                )

    def _admit(self, endpoint: str, *, reserve: bool) -> datetime:
        background, guard, capacity = _job.get()
        if endpoint not in self.limits:
            raise ValueError("market_sdk_endpoint_unknown")
        with closing(
            connect_sqlite(self.path, readonly=not reserve, timeout=2)
        ) as conn:
            if reserve:
                conn.execute("BEGIN IMMEDIATE")
            now = self.clock()
            job_time(now)
            if reserve and guard:
                guard(conn, now)
            if (
                not reserve
                and capacity
                and not capacity(conn, endpoint.split(".")[0], now)
            ):
                raise ProviderRequestDeferred(
                    endpoint, "background_attempt_limit", _midnight(now)
                )
            first = _read(conn, _START)
            if not first and reserve:
                first = {"day": _day(now), "since": job_time(now)}
                _save(conn, _START, first, now)
            state = _read(conn, _PREFIX + endpoint)
            _roll(state, now)
            limits = self.limits[endpoint] if _enforcing(self.mode, first, now) else {}
            blocked = _cooldown(conn, endpoint, state, limits, now, background)
            if reserve:
                if blocked:
                    state["deferred"] += 1
                else:
                    state["used"] += 1
                    state["starts"].append(now.timestamp())
                    state["last_request_at"] = job_time(now)
                _save(conn, _PREFIX + endpoint, state, now)
                conn.commit()
        if blocked:
            raise ProviderRequestDeferred(endpoint, blocked[1], blocked[0])
        return now

    def deprioritized(self, endpoints: set[str]) -> frozenset[str]:
        """A routing hint only. Every dispatch still requires normal admission."""
        now = self.clock()
        with closing(connect_sqlite(self.path, readonly=True, timeout=2)) as conn:
            conn.execute("BEGIN")
            return frozenset(
                endpoint
                for endpoint in endpoints
                if (until := _read(conn, _PREFIX + endpoint).get("deprioritized_until"))
                and datetime.fromisoformat(until) > now
            )

    def check(self, endpoint: str) -> None:
        """Advisory early check. Each actual SDK call still reserves under lock."""
        self._admit(endpoint, reserve=False)

    def _finish(
        self, endpoint: str, started: datetime, error: Exception | None
    ) -> None:
        retry_at = None
        reason = ""
        with (
            closing(connect_sqlite(self.path, timeout=2)) as conn,
            immediate_transaction(conn),
        ):
            now = self.clock()
            state = _read(conn, _PREFIX + endpoint)
            if state["day"] == _day(started):
                state["completed" if error is None else "failed"] += 1
            if error is None:
                state["last_success_at"] = job_time(now)
                state.pop("transport_failures", None)
                state.pop("deprioritized_until", None)
                state.pop("history_failures", None)
                state.pop("history_retry_at", None)
            else:
                reason, retry_at = _provider_failure(endpoint, error, now)
                state.update(last_error=reason, last_error_at=job_time(now))
                if retry_at is None and isinstance(error, OSError):
                    failures = min(
                        7,
                        state.get(
                            "transport_failures", state.get("history_failures", 0)
                        )
                        + 1,
                    )
                    state["transport_failures"] = failures
                    if failures >= 3:
                        delay = min(3600, 300 * 2 ** (failures - 3))
                        until = job_time(now + timedelta(seconds=delay))
                        state["deprioritized_until"] = until
                        if _job.get()[0]:
                            state["history_retry_at"] = until
                else:
                    state.pop("transport_failures", None)
                    state.pop("history_failures", None)
                if retry_at:
                    deadline = job_time(retry_at)
                    if deadline > state.get("cooldown_until", ""):
                        state.update(cooldown_reason=reason, cooldown_until=deadline)
                    # Only explicit account-wide throttling may suppress sibling APIs.
                    if reason == "provider_rate_limited" and re.search(
                        r"account[- ]wide|全账号|账户总量|账号总量|所有接口",
                        str(error),
                        re.I,
                    ):
                        key = _PREFIX + "account:" + endpoint.split(".")[0]
                        if deadline > _read(conn, key).get("cooldown_until", ""):
                            _save(
                                conn,
                                key,
                                {
                                    "cooldown_reason": "provider_account_limited",
                                    "cooldown_until": deadline,
                                },
                                now,
                            )
            _save(conn, _PREFIX + endpoint, state, now)
        if error is not None and retry_at:
            raise ProviderRequestDeferred(endpoint, reason, retry_at) from error

    def __call__(self, endpoint: str, call: Callable[[], Any]) -> Any:
        started = self._admit(endpoint, reserve=True)
        try:
            result = call()
        except Exception as exc:
            self._finish(endpoint, started, exc)
            raise
        self._finish(endpoint, started, None)
        return result

    def status(
        self, now: datetime, *, conn: sqlite3.Connection | None = None
    ) -> dict[str, Any]:
        result: dict[str, Any] = {}
        with (
            nullcontext(conn)
            if conn is not None
            else closing(connect_sqlite(self.path, readonly=True))
        ) as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN")
            first = _read(conn, _START)
            active = _enforcing(self.mode, first, now)
            for key in ENDPOINTS:
                state = _read(conn, _PREFIX + key)
                _roll(state, now)
                limits = self.limits[key]
                if (
                    not limits
                    and not state.get("last_request_at")
                    and not state.get("cooldown_until")
                    and not state["deferred"]
                ):
                    continue
                item = {
                    k: state.get(k)
                    for k in (
                        "used",
                        "completed",
                        "failed",
                        "deferred",
                        "last_success_at",
                        "last_error",
                        "last_error_at",
                    )
                }
                item.update(
                    limits=limits,
                    minute_used=sum(t > now.timestamp() - 60 for t in state["starts"]),
                    hour_used=len(state["starts"]),
                )
                for background, prefix in ((False, ""), (True, "background_")):
                    blocked = _cooldown(
                        conn, key, state, limits if active else {}, now, background
                    )
                    item[prefix + "retry_at"] = (
                        job_time(blocked[0]) if blocked else None
                    )
                    item[prefix + "reason"] = blocked[1] if blocked else None
                until = state.get("deprioritized_until")
                item["deprioritized_until"] = (
                    until if until and datetime.fromisoformat(until) > now else None
                )
                item["transport_failures"] = state.get("transport_failures", 0)
                result[key] = item
        return {
            "mode": self.mode,
            "enforcing": active,
            "first_day": first.get("day"),
            "since": first.get("since"),
            "endpoints": result,
        }
