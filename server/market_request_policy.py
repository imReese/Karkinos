"""Validated local SDK ceilings. These values never imply provider entitlement."""

from __future__ import annotations

from typing import Any

ENDPOINTS = (
    "tushare.daily",
    "tushare.fund_daily",
    "tushare.dividend",
    "tushare.fund_nav",
    "tushare.trade_cal",
    "tushare.stock_basic",
    "baostock.query_history_k_data_plus",
    "eastmoney.stock_zh_a_hist",
    "eastmoney.fund_etf_hist_em",
    "eastmoney.index_zh_a_hist",
    "eastmoney.dividend",
    "tencent.stock_zh_a_hist_tx",
)
_DEFAULT_DAILY = {
    "daily": 4000,
    "minute": 40,
    "background_daily": 3200,
    "background_minute": 30,
}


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
        values = {**(_DEFAULT_DAILY if key == "tushare.daily" else {}), **custom}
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
