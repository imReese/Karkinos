"""Shanghai market trading hours and intraday session checks."""

from __future__ import annotations

from datetime import datetime, time
from zoneinfo import ZoneInfo

_SH_TZ = ZoneInfo("Asia/Shanghai")
_MORNING_OPEN = time(9, 30)
_MORNING_CLOSE = time(11, 30)
_AFTERNOON_OPEN = time(13, 0)
_AFTERNOON_CLOSE = time(15, 0)


def get_shanghai_now(now: datetime | None = None) -> datetime:
    """Return the current or localized datetime in Asia/Shanghai timezone."""
    if now is None:
        return datetime.now(_SH_TZ)
    if now.tzinfo is None:
        return now.replace(tzinfo=_SH_TZ)
    return now.astimezone(_SH_TZ)


def cn_session_close(now: datetime | None = None) -> datetime | None:
    """End of the current continuous session. A quote cannot span the lunch break."""
    current = get_shanghai_now(now)
    if current.weekday() >= 5:
        return None
    for start, end in (
        (_MORNING_OPEN, _MORNING_CLOSE),
        (_AFTERNOON_OPEN, _AFTERNOON_CLOSE),
    ):
        if start <= current.time() <= end:
            return datetime.combine(current.date(), end, tzinfo=_SH_TZ)
    return None


def is_cn_trading_session(now: datetime | None = None) -> bool:
    """Check whether the given timestamp falls within standard A-share trading hours."""
    return cn_session_close(now) is not None


__all__ = [
    "cn_session_close",
    "get_shanghai_now",
    "is_cn_trading_session",
]
