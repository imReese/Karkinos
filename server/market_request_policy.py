"""Validated local SDK ceilings. These values never imply provider entitlement."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any

BAOSTOCK_DENIED_CODE = "10001011"
BAOSTOCK_DENIAL_DELAY = timedelta(hours=24)

ENDPOINTS = (
    "tushare.daily",
    "tushare.fund_daily",
    "tushare.dividend",
    "tushare.fund_nav",
    "tushare.trade_cal",
    "tushare.stock_basic",
    "baostock.login",
    "baostock.query_history_k_data_plus",
    "sse.suspension",
    "szse.memo",
    "bse_official.dayKline",
    "eastmoney.stock_zh_a_hist",
    "sina.closing_status",
    "tencent.closing_status",
    "eastmoney.stock_tfp_em",
    "eastmoney.fund_etf_hist_em",
    "eastmoney.index_zh_a_hist",
    "sina.stock_zh_index_daily",
    "eastmoney.dividend",
    "tencent.stock_zh_a_hist_tx",
)
_DEFAULT_DAILY = {
    "daily": 4000,
    "minute": 40,
    "background_daily": 3200,
    "background_minute": 30,
}


BSE_HISTORY_REQUESTS_PER_MINUTE = 20
_ENDPOINT_DEFAULTS = {
    "tushare.daily": _DEFAULT_DAILY,
    "sse.suspension": {"minute": 15, "daily": 180},
    "szse.memo": {"minute": 15, "daily": 180},
    "sina.closing_status": {"minute": 1, "daily": 30},
    "tencent.closing_status": {"minute": 1, "daily": 30},
    "eastmoney.stock_tfp_em": {"minute": 1, "daily": 30},
    "bse_official.dayKline": {
        "daily": 480,
        "minute": 30,
        "background_daily": 400,
        "background_minute": BSE_HISTORY_REQUESTS_PER_MINUTE,
    },
}


def latest_baostock_status(db) -> tuple[dict[str, Any], datetime | None]:
    """Read the last roster attempt across restarts and session changes."""
    for row in db.list_automation_runs_sync(run_type="market_universe_sync", limit=48):
        try:
            previous = json.loads(row["payload_json"]).get("session_status")
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
        if not isinstance(previous, dict) or not previous.get("primary"):
            continue
        try:
            until = datetime.fromisoformat(previous["retry_at"])
        except (KeyError, TypeError, ValueError):
            return previous, None
        return previous, until if until.utcoffset() is not None else None
    return {}, None


def request_limits(config: object) -> tuple[str, dict[str, dict[str, int]]]:
    raw: Any = getattr(config, "market_request_limits", {})
    if not isinstance(raw, dict) or set(raw) - set(ENDPOINTS) - {"mode"}:
        raise ValueError("market_data.request_limits contains unknown endpoints")
    mode = raw.get("mode", "next_day")
    if mode not in ("next_day", "observe", "enforce"):
        raise ValueError("invalid market_data.request_limits.mode")
    limits: dict[str, dict[str, int]] = {}
    for key in ENDPOINTS:
        custom = raw.get(key, {})
        if not isinstance(custom, dict) or set(custom) - {
            "daily",
            "minute",
            "hour",
            "background_daily",
            "background_minute",
        }:
            raise ValueError(f"invalid request limits for {key}")
        if any(type(n) is not int or not 1 <= n <= 1_000_000 for n in custom.values()):
            raise ValueError(f"request limits for {key} must be positive integers")
        values = {**_ENDPOINT_DEFAULTS.get(key, {}), **custom}
        for window in ("daily", "minute"):
            background = "background_" + window
            if background in custom and (
                window not in values or custom[background] > values[window]
            ):
                raise ValueError(f"invalid background limit for {key}")
            if background in values:
                values[background] = min(values[background], values[window])
        limits[key] = values
    return mode, limits
