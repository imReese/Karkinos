"""Calendar capacity for new forward tests. A forecast cannot certify sessions."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo


def required_sessions(profile):
    return max(
        profile["minimum_observations"],
        profile.get("block_length", 1) * profile.get("minimum_effective_blocks", 1),
    )


def next_start(now: datetime) -> date:
    return now.astimezone(ZoneInfo("Asia/Shanghai")).date() + timedelta(days=1)


def forward_window(db, *, start: date, checkpoint: date, minimum: int):
    """Count verified dates when possible and weekdays only for unverified years."""
    from server.services.market.market_universe_automation import verified_trading_dates

    if type(minimum) is not int or not 1 <= minimum <= 2000:
        raise ValueError("forward_window_out_of_range")
    available = 0
    verified = True
    earliest = None
    weekdays = 0
    for year in range(start.year, checkpoint.year + 1):
        low = max(start, date(year, 1, 1))
        high = min(checkpoint, date(year, 12, 31))
        if low > high:
            continue
        weeks, remainder = divmod((high - low).days + 1, 7)
        possible = 5 * weeks + sum(
            (low.weekday() + i) % 7 < 5 for i in range(remainder)
        )
        weekdays += possible
        try:
            dates = verified_trading_dates(
                db, start_date=low.isoformat(), end_date=high.isoformat()
            )
        except ValueError as exc:
            if not str(exc).startswith("research_calendar_incomplete:"):
                raise
            verified = False
            available += possible
        else:
            if verified and available < minimum <= available + len(dates):
                earliest = dates[minimum - available - 1]
            available += len(dates)
        if available > 2000:
            raise ValueError("forward_window_out_of_range")
    return {
        "start_date": start.isoformat(),
        "checkpoint": checkpoint.isoformat(),
        "minimum_observations": minimum,
        "available_sessions": available,
        "remaining_weekdays": weekdays,
        "calendar_verified": verified,
        "earliest_verified_checkpoint": earliest,
        "status": ("insufficient_sessions" if verified else "insufficient_weekdays")
        if available < minimum
        else ("sufficient_sessions" if verified else "calendar_required"),
    }


def require_forward_capacity(db, *, start: date, profile):
    plan = forward_window(
        db,
        start=start,
        checkpoint=date.fromisoformat(profile["decision_checkpoint"]),
        minimum=required_sessions(profile),
    )
    if plan["available_sessions"] < plan["minimum_observations"]:
        raise ValueError("simulation_checkpoint_insufficient_sessions")
    return plan
