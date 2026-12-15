"""Durable admission for managed daily-bar Provider attempts."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Callable
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from data.market.contracts import MarketDataProviderDescriptor
from server.contracts.jobs import JobLease, job_time
from server.persistence.connection import connect_sqlite
from server.persistence.jobs import (
    SCHEDULABLE_JOB_FILTER,
    pending_market_inputs,
    require_job_lease,
)
from server.persistence.market_request_budget import MarketRequestBudget

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_REVIEWED_UPSTREAM_GROUPS = frozenset(
    {"baostock", "tencent", "eastmoney", "tushare", "bse_official"}
)
DEFAULT_DAILY_PROVIDER_ATTEMPT_LIMIT = 100
_HISTORY_JOB_PROVIDER_LIMIT = 3
BUDGET_DEFERRED_CODE = "market_daily_provider_call_budget_exhausted"


class MarketDailyProviderBudgetDeferred(RuntimeError):
    """The job was atomically returned to the queue for the next budget day."""

    def __init__(self, upstream_group: str, available_at: datetime) -> None:
        self.upstream_group = upstream_group
        self.available_at = available_at
        super().__init__(BUDGET_DEFERRED_CODE)


class MarketDailyProviderBudgetExhausted(RuntimeError):
    """This upstream has no budget; the job lease remains valid for fallback."""

    def __init__(
        self, upstream_group: str, available_at: datetime, used: int, limit: int
    ) -> None:
        self.upstream_group = upstream_group
        self.available_at = available_at
        self.used = used
        self.limit = limit
        super().__init__(BUDGET_DEFERRED_CODE)


def priority_demand(conn: sqlite3.Connection, *, reset_at: datetime) -> dict[str, int]:
    """Protect queued forward work before allocating spare capacity to backfills.

    Source selection can fail over. Leave one slot per potential independent
    upstream per verified input, and reserve distribution queries only on
    their bound upstream. Full-scope active work still has exclusive priority.
    """
    demand = dict.fromkeys(_REVIEWED_UPSTREAM_GROUPS, 0)
    day = (reset_at.astimezone(_SHANGHAI).date() - timedelta(days=1)).isoformat()
    for kind, raw in pending_market_inputs(conn, before=reset_at):
        payload = json.loads(raw)
        if kind == "research_corporate_action_day":
            if payload.get("date", "") <= day:
                group = (
                    "eastmoney"
                    if payload.get("provider") == "eastmoney_datacenter"
                    else "tushare"
                )
                demand[group] += 4
        elif "observation_automation" in payload or payload.get("trade_date") == day:
            for group in demand:
                demand[group] += 1
    return demand


def history_allowance(
    conn: sqlite3.Connection,
    *,
    group: str,
    job_id: str,
    now: datetime,
    daily_limit: int = DEFAULT_DAILY_PROVIDER_ATTEMPT_LIMIT,
) -> tuple[int, int]:
    day = now.astimezone(_SHANGHAI).date()
    reset_at = datetime.combine(day + timedelta(days=1), time.min, _SHANGHAI)
    calls = conn.execute(
        "SELECT COUNT(*) FROM market_daily_provider_call_reservations "
        "WHERE shanghai_date=? AND upstream_group=? AND job_id=?",
        (day.isoformat(), group, job_id),
    ).fetchone()[0]
    reserve = max(daily_limit // 5, priority_demand(conn, reset_at=reset_at)[group])
    return int(calls), max(0, daily_limit - reserve)


def check_history_capacity(
    conn: sqlite3.Connection, group: str, job_id: str, now: datetime
) -> bool:
    """Early pair check. The actual reservation always rechecks under its lock."""
    count, ceiling = history_allowance(conn, group=group, job_id=job_id, now=now)
    used = conn.execute(
        "SELECT COUNT(*) FROM market_daily_provider_call_reservations WHERE shanghai_date=? AND upstream_group=?",
        (now.astimezone(_SHANGHAI).date().isoformat(), group),
    ).fetchone()[0]
    return count < _HISTORY_JOB_PROVIDER_LIMIT and used < ceiling


def reserve_market_daily_provider_call(
    db_path: str | Path,
    lease: JobLease,
    descriptor: MarketDataProviderDescriptor,
    *,
    now: datetime,
    daily_limit: int = DEFAULT_DAILY_PROVIDER_ATTEMPT_LIMIT,
    guard: Callable[[sqlite3.Connection], None] | None = None,
    defer_job: bool = True,
    background_history: bool = False,
) -> None:
    """Count one canonical fetch attempt before I/O under the admission lock.

    A reservation remains spent when Provider I/O fails, times out, or the process
    exits. Daily bars count canonical fetch calls; the prospective dividend
    adapter explicitly reserves each of its four actual date-query SDK calls.
    Verified selection sets ``defer_job=False``: exhaustion leaves its lease
    intact so the caller can exhaust eligible pairs before deferring the job.
    """
    if not isinstance(lease, JobLease):
        raise TypeError("market_daily_provider_budget_lease_invalid")
    if not isinstance(descriptor, MarketDataProviderDescriptor):
        raise TypeError("market_daily_provider_budget_descriptor_invalid")
    group = descriptor.upstream_group.strip().lower()
    if group not in _REVIEWED_UPSTREAM_GROUPS:
        raise ValueError("market_daily_provider_budget_upstream_unreviewed")
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("market_daily_provider_budget_clock_invalid")
    if (
        isinstance(daily_limit, bool)
        or not isinstance(daily_limit, int)
        or daily_limit < 1
    ):
        raise ValueError("market_daily_provider_budget_limit_invalid")

    local_now = now.astimezone(_SHANGHAI)
    local_day = local_now.date().isoformat()
    next_day = local_now.date() + timedelta(days=1)
    available_at = datetime.combine(next_day, time.min, _SHANGHAI).astimezone(
        timezone.utc
    )
    deferred = False
    conn = connect_sqlite(Path(db_path), timeout=2)
    try:
        conn.execute("BEGIN IMMEDIATE")
        require_job_lease(conn, lease, now=now)
        if guard is not None:
            guard(conn)
        used = conn.execute(
            "SELECT COUNT(*) FROM market_daily_provider_call_reservations "
            "WHERE shanghai_date=? AND upstream_group=?",
            (local_day, group),
        ).fetchone()[0]
        if background_history:
            job_calls, daily_limit = history_allowance(
                conn, group=group, job_id=lease.job_id, now=now, daily_limit=daily_limit
            )
            if job_calls >= _HISTORY_JOB_PROVIDER_LIMIT and defer_job:
                daily_limit = 0
            elif job_calls >= _HISTORY_JOB_PROVIDER_LIMIT:
                raise MarketDailyProviderBudgetExhausted(
                    group, available_at, job_calls, _HISTORY_JOB_PROVIDER_LIMIT
                )
        if used >= daily_limit and defer_job:
            # Keep attempt monotonic for lease fencing. One budget deferral adds
            # one claim slot, preserving the existing finite failure allowance.
            conn.execute(
                "UPDATE job_runs SET status='queued', max_attempts=max_attempts+1, "
                "available_at=?, error=?, lease_owner=NULL, lease_expires_at=NULL, "
                "updated_at=? WHERE job_id=?",
                (
                    job_time(available_at),
                    BUDGET_DEFERRED_CODE,
                    job_time(now),
                    lease.job_id,
                ),
            )
            deferred = True
        elif used < daily_limit:
            conn.execute(
                "INSERT INTO market_daily_provider_call_reservations "
                "(shanghai_date, upstream_group, job_id, job_attempt, reserved_at) "
                "VALUES (?,?,?,?,?)",
                (local_day, group, lease.job_id, lease.attempt, job_time(now)),
            )
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
    if deferred:
        raise MarketDailyProviderBudgetDeferred(group, available_at)
    if used >= daily_limit:
        raise MarketDailyProviderBudgetExhausted(group, available_at, used, daily_limit)


def _delayed_jobs(conn: sqlite3.Connection, now: datetime) -> dict[str, object]:
    count, next_at, capped = conn.execute(
        """
        WITH capped AS (
            SELECT job_id FROM market_daily_provider_call_reservations
            WHERE shanghai_date=?
            GROUP BY job_id,upstream_group HAVING COUNT(*)>=?
        )
        SELECT COUNT(*), MIN(available_at),
               COUNT(CASE WHEN kind='market_daily_verified'
                   AND json_valid(payload_json)
                   AND json_extract(payload_json,'$.range_start_date') IS NOT NULL
                   AND job_id IN (SELECT job_id FROM capped) THEN 1 END)
        FROM job_runs WHERE status='queued' AND available_at>?
        AND kind IN ('market_daily_verified','market_daily_collection','research_corporate_action_day')
        AND error IN (?, 'tushare_dividend_rate_limited','VerifiedDailyMarketDataUnavailable')
        """
        + SCHEDULABLE_JOB_FILTER,
        (
            now.astimezone(_SHANGHAI).date().isoformat(),
            _HISTORY_JOB_PROVIDER_LIMIT,
            job_time(now),
            BUDGET_DEFERRED_CODE,
        ),
    ).fetchone()
    return {
        "count": count,
        "next_at": next_at,
        "history_jobs_at_provider_limit": capped,
        "attempt_limit_per_job_provider": _HISTORY_JOB_PROVIDER_LIMIT,
    }


def market_daily_provider_call_budget_status(
    db_path: str | Path,
    *,
    now: datetime,
    daily_limit: int = DEFAULT_DAILY_PROVIDER_ATTEMPT_LIMIT,
    config: object = None,
) -> dict[str, object]:
    """Read today's durable usage without creating a database or reservations."""
    if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("market_daily_provider_budget_clock_invalid")
    if (
        isinstance(daily_limit, bool)
        or not isinstance(daily_limit, int)
        or daily_limit < 1
    ):
        raise ValueError("market_daily_provider_budget_limit_invalid")
    local_date = now.astimezone(_SHANGHAI).date()
    local_day = local_date.isoformat()
    reset_at = datetime.combine(
        local_date + timedelta(days=1), time.min, _SHANGHAI
    ).astimezone(timezone.utc)
    try:
        conn = connect_sqlite(Path(db_path), readonly=True)
        try:
            conn.execute("BEGIN")
            demand = priority_demand(conn, reset_at=reset_at)
            delayed = _delayed_jobs(conn, now)
            sdk = MarketRequestBudget(Path(db_path), config).status(now, conn=conn)
            rows = conn.execute(
                "SELECT upstream_group, COUNT(*) FROM "
                "market_daily_provider_call_reservations WHERE shanghai_date=? "
                "GROUP BY upstream_group",
                (local_day,),
            ).fetchall()
        finally:
            conn.close()
    except sqlite3.Error as exc:
        raise OSError("market_daily_provider_budget_unreadable") from exc
    used_by_group = {str(group): int(used) for group, used in rows}
    if set(used_by_group) - _REVIEWED_UPSTREAM_GROUPS:
        raise ValueError("market_daily_provider_budget_upstream_unreviewed")
    return {
        "scope": "managed_daily_market_jobs",
        "sdk": sdk,
        "delayed": delayed,
        "priority_demand": demand,
        "history_remaining": {
            group: max(
                0,
                daily_limit
                - used_by_group.get(group, 0)
                - max(daily_limit // 5, planned),
            )
            for group, planned in demand.items()
        },
        "shanghai_date": local_day,
        "reset_at": reset_at.isoformat(),
        "groups": {
            group: {
                "used": used_by_group.get(group, 0),
                "limit": daily_limit,
                "remaining": max(0, daily_limit - used_by_group.get(group, 0)),
            }
            for group in sorted(_REVIEWED_UPSTREAM_GROUPS)
        },
    }


__all__ = [
    "BUDGET_DEFERRED_CODE",
    "DEFAULT_DAILY_PROVIDER_ATTEMPT_LIMIT",
    "MarketDailyProviderBudgetDeferred",
    "MarketDailyProviderBudgetExhausted",
    "market_daily_provider_call_budget_status",
    "reserve_market_daily_provider_call",
]
