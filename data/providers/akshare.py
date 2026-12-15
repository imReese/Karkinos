"""AKShare 多资产数据适配器。"""

from __future__ import annotations

import json
import logging
import math
import re
from datetime import datetime, timedelta
from functools import lru_cache
from typing import Callable, Protocol

import pandas as pd

from core.types import AssetClass, BarFrequency, InstrumentType, Symbol
from data.market.contracts import DailyBarCapability, MarketDataProviderDescriptor
from data.providers import eastmoney as eastmoney_upstream
from data.providers import sge as sge_upstream
from data.providers import sina as sina_upstream
from data.providers import tencent as tencent_upstream
from data.providers.akshare_sdk import (
    CHINA_MARKET_TZ as _CHINA_MARKET_TZ,
)
from data.providers.akshare_sdk import (
    OPEN_END_FUND_NOISE as _OPEN_END_FUND_NOISE,
)
from data.providers.akshare_sdk import (
    call_with_retry as _retry_provider_call,
)
from data.providers.akshare_sdk import (
    date_from_epoch_ms as _date_from_epoch_ms,
)
from data.providers.akshare_sdk import (
    dict_float as _dict_float,
)
from data.providers.akshare_sdk import (
    looks_like_open_end_fund_code as _looks_like_open_end_fund_code,
)
from data.providers.akshare_sdk import (
    previous_weekday as _previous_weekday,
)
from data.providers.akshare_sdk import (
    row_float as _row_float,
)
from data.source import DataSource, normalize_provider_quote

logger = logging.getLogger(__name__)


class _FundProviderCall(Protocol):
    def __call__(
        self,
        func: Callable[..., pd.DataFrame],
        *,
        retry_delay_seconds: float | None = None,
        max_retries: int | None = None,
        **kwargs: object,
    ) -> pd.DataFrame: ...


class _FundQuoteNormalizer(Protocol):
    def __call__(
        self,
        symbol: Symbol,
        asset_class: AssetClass,
        payload: dict | None,
        provider_symbol: str | None = None,
    ) -> dict | None: ...


class OpenEndFundMixin:
    """Resolve and fetch exchange-unlisted open-end fund NAV evidence."""

    _call_with_retry: _FundProviderCall
    _normalize_latest_quote: _FundQuoteNormalizer

    @staticmethod
    @lru_cache(maxsize=1)
    def _open_end_fund_name_map() -> dict[str, str]:
        import akshare as ak

        df = eastmoney_upstream.fetch_eastmoney_fund_name_map(ak)
        mapping: dict[str, str] = {}
        if "基金简称" not in df.columns or "基金代码" not in df.columns:
            return mapping
        for _, row in df.iterrows():
            name = str(row["基金简称"]).strip()
            code = str(row["基金代码"]).strip()
            if name and code:
                mapping[name] = code
        return mapping

    @staticmethod
    def _normalize_open_end_fund_name(name: str) -> str:
        normalized = str(name).strip()
        for token in _OPEN_END_FUND_NOISE:
            normalized = normalized.replace(token, "")
        return normalized

    @classmethod
    def _open_end_fund_alias_map(cls) -> dict[str, str]:
        aliases: dict[str, str] = {}
        for name, code in cls._open_end_fund_name_map().items():
            aliases.setdefault(name, code)
            normalized = cls._normalize_open_end_fund_name(name)
            if normalized:
                aliases.setdefault(normalized, code)
        return aliases

    def _resolve_open_end_fund_name(self, symbol: Symbol) -> str | None:
        symbol_str = str(symbol).strip()
        name_map = self._open_end_fund_name_map()
        if symbol_str in name_map:
            return symbol_str
        fund_code = self._resolve_open_end_fund_code(symbol)
        if not fund_code:
            return None
        for name, code in name_map.items():
            if code == fund_code:
                return name
        return None

    def _resolve_open_end_fund_code(self, symbol: Symbol) -> str | None:
        symbol_str = str(symbol).strip()
        if symbol_str[:1].isdigit():
            return symbol_str if _looks_like_open_end_fund_code(symbol_str) else None
        if code := self._open_end_fund_name_map().get(symbol_str):
            return code
        normalized = self._normalize_open_end_fund_name(symbol_str)
        if not normalized:
            return None
        return self._open_end_fund_alias_map().get(normalized)

    def fetch_open_end_fund_bars(
        self,
        symbol: Symbol,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        import akshare as ak

        # The caller has already resolved an open-end instrument. Older fund
        # codes need not start with zero and cannot use the exchange ETF path.
        code = str(symbol).strip()
        fund_code = (
            code
            if code.isdigit() and len(code) == 6
            else self._resolve_open_end_fund_code(symbol)
        )
        if not fund_code:
            return pd.DataFrame(
                columns=[
                    "timestamp",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "amount",
                ]
            )
        df = eastmoney_upstream.fetch_eastmoney_open_end_fund_info(
            ak,
            self._call_with_retry,
            symbol=fund_code,
        )
        if df.empty:
            return pd.DataFrame(
                columns=[
                    "timestamp",
                    "open",
                    "high",
                    "low",
                    "close",
                    "volume",
                    "amount",
                ]
            )
        df = df.rename(
            columns={
                "净值日期": "timestamp",
                "单位净值": "close",
            }
        )
        df["timestamp"] = pd.to_datetime(df["timestamp"])
        df["close"] = pd.to_numeric(df["close"], errors="coerce")
        df["open"] = df["close"]
        df["high"] = df["close"]
        df["low"] = df["close"]
        df["volume"] = 0.0
        start_ts = (
            pd.Timestamp(start).tz_localize(None)
            if getattr(start, "tzinfo", None) is not None
            else pd.Timestamp(start)
        )
        end_ts = (
            pd.Timestamp(end).tz_localize(None)
            if getattr(end, "tzinfo", None) is not None
            else pd.Timestamp(end)
        )
        return df[
            (df["timestamp"] >= start_ts) & (df["timestamp"] <= end_ts)
        ].reset_index(drop=True)

    def _fetch_open_end_fund_latest(self, symbol: Symbol) -> dict | None:
        import akshare as ak

        fund_code = self._resolve_open_end_fund_code(symbol)
        if not fund_code:
            return None

        if _looks_like_open_end_fund_code(str(symbol).strip()):
            for loader in (
                self._fetch_open_end_fund_latest_from_estimate,
                self._fetch_open_end_fund_latest_from_page,
            ):
                try:
                    snapshot = loader(fund_code)
                except Exception:
                    logger.warning(
                        "AKShare single fund fallback failed for %s",
                        fund_code,
                        exc_info=True,
                    )
                    continue
                if snapshot is not None:
                    return snapshot

        canonical_name = None
        if not _looks_like_open_end_fund_code(str(symbol).strip()):
            canonical_name = self._resolve_open_end_fund_name(symbol)
        try:
            df = eastmoney_upstream.fetch_eastmoney_open_end_fund_daily(
                ak, self._call_with_retry
            )
        except Exception:
            logger.warning(
                "AKShare open-end fund daily table failed for %s; falling back to single fund page",
                fund_code,
                exc_info=True,
            )
            return self._fetch_open_end_fund_latest_from_page(fund_code)
        row = df[df["基金代码"].astype(str) == fund_code]
        if row.empty and canonical_name:
            row = df[df["基金简称"].astype(str).str.strip() == canonical_name]
        if row.empty:
            return self._fetch_open_end_fund_latest_from_page(fund_code)

        row = row.iloc[0]
        if not canonical_name and "基金简称" in row.index:
            name_value = str(row["基金简称"]).strip()
            canonical_name = name_value or None
        nav_columns = sorted(
            (str(column) for column in row.index if str(column).endswith("-单位净值")),
            reverse=True,
        )
        if not nav_columns:
            return None
        nav_column = nav_columns[0]
        price = pd.to_numeric(row[nav_column], errors="coerce")
        if pd.isna(price):
            return None
        trade_day = str(nav_column).replace("-单位净值", "")
        payload = {
            "price": float(price),
            "volume": None,
            "timestamp": trade_day,
            "metadata": {
                "upstream_group": "eastmoney",
                "transport_sdk": "akshare",
            },
        }
        if canonical_name:
            payload["name"] = canonical_name
            payload["display_name"] = canonical_name
        if len(nav_columns) > 1:
            previous_nav_column = nav_columns[1]
            previous_close = pd.to_numeric(row[previous_nav_column], errors="coerce")
            if not pd.isna(previous_close):
                payload["previous_close"] = float(previous_close)
                payload["previous_close_date"] = str(previous_nav_column).replace(
                    "-单位净值", ""
                )
        growth_rate = pd.to_numeric(row.get("日增长率"), errors="coerce")
        growth_value = pd.to_numeric(row.get("日增长值"), errors="coerce")
        if not pd.isna(growth_rate):
            payload["day_change_pct"] = float(growth_rate) / 100
        if not pd.isna(growth_value):
            payload["day_change_value"] = float(growth_value)
        return payload

    def _fetch_open_end_fund_latest_from_estimate(self, fund_code: str) -> dict | None:
        payload = sina_upstream.fetch_sina_fund_estimate(fund_code=fund_code)
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(result, dict):
            return None
        status = result.get("status")
        if not isinstance(status, dict) or status.get("code") != 0:
            return None

        data = result.get("data")
        if not isinstance(data, dict):
            return None
        raw_points = data.get("networth")
        if not isinstance(raw_points, list):
            return None

        session_close = None
        time_ranges = data.get("time_range")
        if isinstance(time_ranges, list):
            session_ends = [
                str(period[-1]).strip()
                for period in time_ranges
                if isinstance(period, list) and period and str(period[-1]).strip()
            ]
            if session_ends:
                session_close = max(session_ends)

        estimates: list[tuple[datetime, dict]] = []
        for point in raw_points:
            if not isinstance(point, dict):
                continue
            estimate_date = str(point.get("pre_date") or "").strip()
            estimate_time = str(point.get("min_time") or "").strip()
            if not estimate_date or not estimate_time:
                continue
            if session_close and estimate_time[:5] > session_close[:5]:
                continue
            try:
                estimate_timestamp = datetime.fromisoformat(
                    f"{estimate_date}T{estimate_time}"
                ).replace(tzinfo=_CHINA_MARKET_TZ)
            except ValueError:
                continue
            if _dict_float(point, "pre_nav") is None:
                continue
            estimates.append((estimate_timestamp, point))
        if not estimates:
            return None

        estimate_timestamp, latest = max(estimates, key=lambda item: item[0])
        price = _dict_float(latest, "pre_nav")
        if price is None:
            return None
        previous_close = _dict_float(data, "worth")
        previous_close_date = str(data.get("worth_date") or "").strip()
        if len(previous_close_date) == 8 and previous_close_date.isdigit():
            previous_close_date = (
                f"{previous_close_date[:4]}-{previous_close_date[4:6]}-"
                f"{previous_close_date[6:]}"
            )

        snapshot = {
            "price": price,
            "volume": None,
            "timestamp": estimate_timestamp.isoformat(),
            "source": "sina",
            "provider_name": "sina",
            "quote_source": "sina_fund_estimate",
            "quote_status": "estimated",
            "metadata": {
                "estimate_model": "pre_nav",
                "session_close": session_close,
            },
        }
        if previous_close is not None:
            snapshot["previous_close"] = previous_close
            snapshot["day_change_value"] = price - previous_close
        if previous_close_date:
            snapshot["previous_close_date"] = previous_close_date
            snapshot["nav_date"] = previous_close_date
        growth_rate = _dict_float(latest, "nav_pct")
        if growth_rate is not None:
            snapshot["day_change_pct"] = growth_rate / 100
        return snapshot

    def _fetch_open_end_fund_latest_from_page(self, fund_code: str) -> dict | None:
        text = eastmoney_upstream.fetch_eastmoney_fund_page(fund_code=fund_code)

        name_match = re.search(r'fS_name\s*=\s*"([^"]+)"', text)
        trend_match = re.search(
            r"Data_netWorthTrend\s*=\s*(\[.*?\]);",
            text,
            flags=re.S,
        )
        if trend_match is None:
            return None

        trend = json.loads(trend_match.group(1))
        if not trend:
            return None
        latest = trend[-1]
        previous = trend[-2] if len(trend) > 1 else {}
        price = _dict_float(latest, "y")
        if price is None:
            return None

        published_timestamp = _date_from_epoch_ms(latest.get("x"))
        payload: dict[str, object] = {
            "price": price,
            "volume": None,
            "timestamp": published_timestamp,
            "source": "akshare",
            "quote_source": "eastmoney_fund_page",
        }
        if published_timestamp is None:
            payload["quote_status"] = "stale"
            payload["stale_reason"] = "missing_nav_date"
        if name_match:
            display_name = name_match.group(1).strip()
            if display_name:
                payload["name"] = display_name
                payload["display_name"] = display_name

        previous_close = _dict_float(previous, "y")
        if previous_close is not None:
            payload["previous_close"] = previous_close
            payload["previous_close_date"] = _date_from_epoch_ms(previous.get("x"))
            payload["day_change_value"] = price - previous_close
        growth_rate = _dict_float(latest, "equityReturn")
        if growth_rate is not None:
            payload["day_change_pct"] = growth_rate / 100
        return payload

    def fetch_confirmed_fund_nav(self, symbol: Symbol) -> dict | None:
        """Fetch the latest published open-end fund NAV, never an estimate."""
        fund_code = self._resolve_open_end_fund_code(symbol)
        if not fund_code:
            return None

        snapshot = self._fetch_open_end_fund_latest_from_page(fund_code)
        if snapshot is None:
            return None

        nav_date = str(snapshot.get("timestamp") or "").strip()
        try:
            published_date = datetime.fromisoformat(
                nav_date.replace("Z", "+00:00")
            ).date()
        except ValueError:
            return None
        snapshot["timestamp"] = datetime.combine(
            published_date,
            datetime.min.time().replace(hour=15),
            tzinfo=_CHINA_MARKET_TZ,
        ).isoformat()
        snapshot["nav_date"] = published_date.isoformat()
        snapshot["source"] = "akshare"
        snapshot["quote_source"] = "eastmoney_fund_page"

        normalized = self._normalize_latest_quote(
            symbol,
            AssetClass.FUND,
            snapshot,
            provider_symbol=fund_code,
        )
        if normalized is not None:
            normalized["nav_date"] = published_date.isoformat()
        return normalized


AKSHARE_PROVIDER_DESCRIPTOR = MarketDataProviderDescriptor(
    provider="akshare",
    upstream_group="eastmoney",
    adapter_version="karkinos.akshare.source.v2",
    daily_bar_capabilities=(
        DailyBarCapability(
            endpoint="stock_zh_a_hist",
            instrument_types=(InstrumentType.STOCK,),
            price_basis="unadjusted",
        ),
        DailyBarCapability(
            endpoint="fund_etf_hist_em",
            instrument_types=(InstrumentType.ETF,),
            price_basis="qfq",
        ),
        DailyBarCapability(
            endpoint="fund_open_fund_info_em",
            instrument_types=(InstrumentType.OPEN_END_FUND,),
            price_basis="published_unit_nav",
        ),
    ),
)


def _clean_stock_master_text(value: object) -> str | None:
    if value is None or pd.isna(value):
        return None
    normalized = str(value).strip()
    return normalized or None


# 资产类别 → (日线函数名, 列名映射, 是否有成交量)
_HIST_CONFIG: dict[AssetClass, tuple[str, dict, bool]] = {
    AssetClass.STOCK: (
        "stock_zh_a_hist",
        {
            "日期": "timestamp",
            "开盘": "open",
            "最高": "high",
            "最低": "low",
            "收盘": "close",
            "成交量": "volume",
            "成交额": "amount",
        },
        True,
    ),
    AssetClass.FUND: (
        "fund_etf_hist_em",
        {
            "日期": "timestamp",
            "开盘": "open",
            "最高": "high",
            "最低": "low",
            "收盘": "close",
            "成交量": "volume",
            "成交额": "amount",
        },
        True,
    ),
    AssetClass.GOLD: (
        "spot_hist_sge",
        {
            "date": "timestamp",
            "open": "open",
            "close": "close",
            "high": "high",
            "low": "low",
        },
        False,
    ),
    AssetClass.BOND: (
        "bond_zh_hs_daily",
        {
            "date": "timestamp",
            "open": "open",
            "high": "high",
            "low": "low",
            "close": "close",
        },
        False,
    ),
    AssetClass.INDEX: (
        "index_zh_a_hist",
        {
            "日期": "timestamp",
            "开盘": "open",
            "最高": "high",
            "最低": "low",
            "收盘": "close",
            "成交量": "volume",
            "成交额": "amount",
        },
        True,
    ),
}

_QUOTE_UPSTREAM: dict[str, tuple[str, str | None]] = {
    "akshare_stock_bid_ask": ("eastmoney", "akshare"),
    "akshare_fund_etf_spot": ("eastmoney", "akshare"),
    "akshare_sge_spot": ("sge", "akshare"),
    "akshare_bond_spot": ("sina", "akshare"),
    "akshare_index_daily_tx": ("tencent", "akshare"),
    "akshare_index_spot_em": ("eastmoney", "akshare"),
    "akshare_index_spot_sina": ("sina", "akshare"),
    "eastmoney_fund_page": ("eastmoney", None),
    "sina_fund_estimate": ("sina", None),
}


class AKShareSource(OpenEndFundMixin, DataSource):
    """AKShare 多资产数据源适配器。

    根据 asset_class 调用不同的 AKShare 函数，统一列名映射。
    """

    @property
    def descriptor(self) -> MarketDataProviderDescriptor:
        return AKSHARE_PROVIDER_DESCRIPTOR

    _MAX_RETRIES = 3
    _RETRY_DELAY = 2  # seconds

    @staticmethod
    def _stock_bid_ask_payload(
        frame: pd.DataFrame,
        *,
        observed_at: datetime,
    ) -> dict | None:
        """Normalize AKShare's single-stock quote response.

        ``stock_zh_a_spot_em`` downloads the complete A-share market and is not
        suitable for one request per watched symbol.  The single-stock endpoint
        has no exchange timestamp, so the client observation time is explicit in
        both the quote timestamp and metadata instead of being presented as a
        provider-supplied timestamp.
        """

        if (
            frame is None
            or frame.empty
            or not {"item", "value"}.issubset(frame.columns)
        ):
            return None
        values = pd.Series(
            {
                str(row["item"]): row["value"]
                for _, row in frame[["item", "value"]].iterrows()
            }
        )
        price = _row_float(values, "最新")
        if price is None or price <= 0:
            return None
        total_lots = _row_float(values, "总手")
        previous_close = _row_float(values, "昨收")
        change = _row_float(values, "涨跌")
        change_percent = _row_float(values, "涨幅")
        payload: dict[str, object] = {
            "price": price,
            "volume": None if total_lots is None else total_lots * 100,
            "turnover": _row_float(values, "金额"),
            "timestamp": observed_at.isoformat(timespec="seconds"),
            "quote_source": "akshare_stock_bid_ask",
            "metadata": {
                "timestamp_source": "client_observed_at",
                "provider_timestamp_available": False,
            },
        }
        if previous_close is not None:
            payload["previous_close"] = previous_close
            # This endpoint identifies the value as yesterday's close but does
            # not identify the owning trading session. A weekday guess is not
            # authoritative across exchange holidays, so leave the date
            # unclaimed until calendar-backed evidence can bind it.
        if change is not None:
            payload["change"] = change
        if change_percent is not None:
            payload["change_percent"] = change_percent / 100
        return payload

    def supports_bars(
        self,
        asset_class: AssetClass = AssetClass.STOCK,
        frequency: BarFrequency = BarFrequency.DAILY,
    ) -> bool:
        if frequency == BarFrequency.DAILY:
            return asset_class in _HIST_CONFIG
        if frequency in (BarFrequency.MIN_1, BarFrequency.MIN_5):
            return asset_class in (AssetClass.STOCK, AssetClass.FUND)
        return False

    def _call_with_retry(
        self,
        func,
        *,
        retry_delay_seconds: float | None = None,
        max_retries: int | None = None,
        **kwargs,
    ):
        """带重试的 AKShare API 调用。"""
        return _retry_provider_call(
            func,
            max_retries=self._MAX_RETRIES if max_retries is None else max_retries,
            retry_delay_seconds=(
                self._RETRY_DELAY
                if retry_delay_seconds is None
                else retry_delay_seconds
            ),
            logger=logger,
            **kwargs,
        )

    def fetch_bars(
        self,
        symbol: Symbol,
        start: datetime,
        end: datetime,
        frequency: BarFrequency = BarFrequency.DAILY,
        asset_class: AssetClass = AssetClass.STOCK,
    ) -> pd.DataFrame:
        import akshare as ak

        # 分钟线 — 仅支持 A股/ETF
        if frequency in (BarFrequency.MIN_1, BarFrequency.MIN_5):
            return self._fetch_minute_bars(
                ak, symbol, start, end, frequency, asset_class
            )

        if frequency != BarFrequency.DAILY:
            raise NotImplementedError(
                f"AKShare does not support frequency: {frequency}"
            )

        config = _HIST_CONFIG.get(asset_class)
        if config is None:
            raise NotImplementedError(
                f"AKShare does not support asset class: {asset_class}"
            )

        func_name, col_map, has_volume = config

        # A股/ETF/指数支持日期范围参数；黄金/债券需全量拉取后过滤
        if asset_class in (AssetClass.STOCK, AssetClass.FUND, AssetClass.INDEX):
            if asset_class == AssetClass.FUND and self._resolve_open_end_fund_code(
                symbol
            ):
                df = self.fetch_open_end_fund_bars(symbol, start, end)
            elif asset_class == AssetClass.INDEX:
                return self._index_daily_bars(ak, symbol, start, end)
            else:
                df = eastmoney_upstream.fetch_eastmoney_daily_bars(
                    ak,
                    self._call_with_retry,
                    endpoint=func_name,
                    symbol=str(symbol),
                    start_date=start.strftime("%Y%m%d"),
                    end_date=end.strftime("%Y%m%d"),
                    adjust="" if asset_class == AssetClass.STOCK else "qfq",
                )
        else:
            # 黄金/债券：全量拉取
            if asset_class == AssetClass.GOLD:
                df = sge_upstream.fetch_sge_gold_daily(
                    ak, self._call_with_retry, symbol=str(symbol)
                )
            else:
                df = sina_upstream.fetch_sina_bond_daily(
                    ak, self._call_with_retry, symbol=str(symbol)
                )

        if not {"timestamp", "open", "high", "low", "close", "volume"}.issubset(
            df.columns
        ):
            df = self._normalize_bars(df, col_map, has_volume)

        if asset_class == AssetClass.STOCK:
            from data.providers.eastmoney import normalize_akshare_stock_daily_units

            df = normalize_akshare_stock_daily_units(df)

        # 按日期范围过滤
        if "timestamp" in df.columns and len(df) > 0:
            start_ts = (
                pd.Timestamp(start).tz_localize(None)
                if getattr(start, "tzinfo", None) is not None
                else pd.Timestamp(start)
            )
            end_ts = (
                pd.Timestamp(end).tz_localize(None)
                if getattr(end, "tzinfo", None) is not None
                else pd.Timestamp(end)
            )
            ts_series = df["timestamp"]
            if getattr(ts_series.dt, "tz", None) is not None:
                ts_series = ts_series.dt.tz_localize(None)
            df = df[(ts_series >= start_ts) & (ts_series <= end_ts)]

        return df.reset_index(drop=True)

    def _index_daily_bars(
        self, ak, symbol: Symbol, start: datetime, end: datetime
    ) -> pd.DataFrame:
        """Use a single upstream per index range and preserve unavailable turnover."""
        endpoint, mapping, _ = _HIST_CONFIG[AssetClass.INDEX]
        lower = pd.Timestamp(start).tz_localize(None).normalize()
        upper = pd.Timestamp(end).tz_localize(None).normalize()
        from data.market.provider_requests import deprioritized_endpoints, provider_call

        def eastmoney():
            # One attempt on each upstream before declaring the range unavailable.
            frame = eastmoney_upstream.fetch_eastmoney_daily_bars(
                ak,
                lambda method, **kw: self._call_with_retry(method, max_retries=1, **kw),
                endpoint=endpoint,
                symbol=str(symbol),
                start_date=lower.strftime("%Y%m%d"),
                end_date=upper.strftime("%Y%m%d"),
                adjust=None,
            )
            return self._normalize_bars(frame, mapping)

        def sina():
            prefix = tencent_upstream.resolve_tencent_market_prefix(
                symbol, AssetClass.INDEX
            )
            frame = provider_call(
                "sina.stock_zh_index_daily",
                sina_upstream.fetch_sina_index_daily,
                ak,
                symbol=f"{prefix}{symbol}",
            )
            return self._normalize_bars(frame, {"date": "timestamp"})

        sources = {
            "eastmoney.index_zh_a_hist": eastmoney,
            "sina.stock_zh_index_daily": sina,
        }
        low = deprioritized_endpoints(set(sources))
        errors = {}
        for name in sorted(sources, key=low.__contains__):
            try:
                bars = sources[name]()
                bars = bars[bars["timestamp"].between(lower, upper)].sort_values(
                    "timestamp"
                )
                values = bars[["open", "high", "low", "close", "volume"]]
                if (
                    bars.empty
                    or bars["timestamp"].duplicated().any()
                    or values.isna().any().any()
                    or not values.map(math.isfinite).all().all()
                    or (values["volume"] < 0).any()
                    or (values["low"] <= 0).any()
                    or (values["low"] > values[["open", "close"]].min(axis=1)).any()
                    or (values["high"] < values[["open", "close"]].max(axis=1)).any()
                ):
                    raise ValueError("index_daily_history_invalid")
            except Exception as exc:
                errors[name] = type(exc).__name__
                if len(errors) == len(sources):
                    logger.warning(
                        "Index history unavailable for %s after all sources: %s",
                        symbol,
                        errors,
                    )
                    raise
                continue
            bars.attrs["upstream"] = name.split(".")[0]
            if errors or low:
                logger.info(
                    "Index history resolved for %s via %s, prior failures=%s",
                    symbol,
                    name,
                    errors,
                )
            return bars.reset_index(drop=True)
        raise ValueError("index_daily_history_invalid")

    def _fetch_minute_bars(
        self,
        ak,
        symbol: Symbol,
        start: datetime,
        end: datetime,
        frequency: BarFrequency,
        asset_class: AssetClass,
    ) -> pd.DataFrame:
        """获取分钟线数据（仅 A股/ETF）。"""
        if asset_class not in (AssetClass.STOCK, AssetClass.FUND):
            raise NotImplementedError(f"Minute bars not supported for {asset_class}")

        period = "1" if frequency == BarFrequency.MIN_1 else "5"
        df = eastmoney_upstream.fetch_eastmoney_minute_bars(
            ak,
            self._call_with_retry,
            asset_class=asset_class.value,
            symbol=str(symbol),
            period=period,
        )

        col_map = {
            "时间": "timestamp",
            "开盘": "open",
            "最高": "high",
            "最低": "low",
            "收盘": "close",
            "成交量": "volume",
            "成交额": "amount",
        }
        df = self._normalize_bars(df, col_map, has_volume=True)

        if "timestamp" in df.columns and len(df) > 0:
            df = df[
                (df["timestamp"] >= pd.Timestamp(start))
                & (df["timestamp"] <= pd.Timestamp(end))
            ]

        return df.reset_index(drop=True)

    def fetch_ticks(
        self,
        symbol: Symbol,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        raise NotImplementedError("AKShare tick data not supported")

    def list_symbols(self) -> list[Symbol]:
        return [
            Symbol(str(item["symbol"])) for item in self.list_symbol_metadata() or []
        ]

    def list_symbol_metadata(self) -> list[dict[str, object]]:
        """Return codes and names from the same AKShare stock-master response."""
        import akshare as ak

        df = eastmoney_upstream.fetch_eastmoney_stock_master(ak)
        rows: list[dict[str, object]] = []
        for _, row in df.iterrows():
            symbol = _clean_stock_master_text(row.get("代码"))
            if not symbol:
                continue
            rows.append(
                {
                    "symbol": symbol,
                    "asset_class": AssetClass.STOCK.value,
                    "display_name": _clean_stock_master_text(row.get("名称")),
                    "provider_symbol": symbol,
                    "provider_name": "akshare",
                    "market": "cn",
                    "source": "stock_master",
                }
            )
        return rows

    def capture_symbol_metadata(self, store, *, trade_date):
        """Return complete official active rosters with replayable raw captures."""
        return eastmoney_upstream.capture_official_stock_master(
            store, trade_date=trade_date
        )

    def refresh_symbol_status(self, store, *, trade_date, roster_capture_ids):
        """Retry only BaoStock when its first post-close roster was empty."""
        from data.market.capture import read_provider_capture

        status = eastmoney_upstream.capture_baostock_stock_status(
            store, trade_date=trade_date
        )
        if not read_provider_capture(store, store.resolve_ref(status)).record_count:
            return None
        refs = tuple(sorted([*roster_capture_ids, status]))
        rows, started, completed = (
            eastmoney_upstream.read_official_stock_master_captures(
                store, refs, trade_date=trade_date
            )
        )
        return rows, refs, started, completed

    @staticmethod
    def _latest_completed_index_daily_row(
        ak,
        symbol: Symbol,
        *,
        display_name: str | None,
        now: datetime | None = None,
    ):
        current = now or datetime.now(_CHINA_MARKET_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=_CHINA_MARKET_TZ)
        completed_date = current.date()
        if (current.hour, current.minute) < (15, 0):
            completed_date -= timedelta(days=1)
        provider_symbol = (
            f"sz{symbol}" if str(symbol).startswith("399") else f"sh{symbol}"
        )
        start_date = (completed_date - timedelta(days=14)).strftime("%Y%m%d")
        end_date = completed_date.strftime("%Y%m%d")
        daily = tencent_upstream.fetch_tencent_index_daily(
            ak,
            symbol=provider_symbol,
            start_date=start_date,
            end_date=end_date,
        )
        if daily.empty or not {"date", "close"}.issubset(daily.columns):
            return None
        rows = daily.copy()
        rows["date"] = pd.to_datetime(rows["date"], errors="coerce").dt.date
        rows = rows[rows["date"] <= completed_date].sort_values("date")
        if rows.empty:
            return None
        latest = rows.iloc[-1]
        previous = rows.iloc[-2] if len(rows) > 1 else None
        latest_close = float(latest["close"])
        previous_close = None if previous is None else float(previous["close"])
        payload = {
            "代码": provider_symbol,
            "名称": display_name,
            "最新价": latest_close,
            "成交额": _row_float(latest, "amount", "volume"),
            "时间": datetime.combine(
                latest["date"],
                datetime.min.time().replace(hour=15),
                tzinfo=_CHINA_MARKET_TZ,
            ).isoformat(),
        }
        if previous_close is not None:
            change = latest_close - previous_close
            payload.update(
                {
                    "昨收": previous_close,
                    "涨跌额": change,
                    "涨跌幅": (
                        0.0 if previous_close == 0 else change / previous_close * 100
                    ),
                }
            )
        return pd.Series(payload)

    @classmethod
    def _fetch_index_latest_row(cls, ak, symbol: Symbol):
        """Return one index row from bounded, vendor-diverse AKShare feeds."""
        symbol_text = str(symbol)
        provider_symbol = (
            f"sz{symbol_text}" if symbol_text.startswith("399") else f"sh{symbol_text}"
        )
        provisional_sina_row = None
        try:
            sina = sina_upstream.fetch_sina_index_spot(ak)
            rows = sina[sina["代码"].astype(str) == provider_symbol]
            if not rows.empty:
                provisional_sina_row = rows.iloc[0]
                daily_row = cls._latest_completed_index_daily_row(
                    ak,
                    symbol,
                    display_name=(
                        str(provisional_sina_row.get("名称") or "").strip() or None
                    ),
                )
                if daily_row is not None:
                    return daily_row, "akshare_index_daily_tx"
        except Exception as exc:
            logger.warning(
                "AKShare Sina index evidence failed for %s; trying Eastmoney: %s",
                symbol_text,
                exc,
            )

        index_series = (
            "深证系列指数" if symbol_text.startswith("399") else "上证系列指数"
        )
        try:
            eastmoney = eastmoney_upstream.fetch_eastmoney_index_spot(
                ak, symbol=index_series
            )
            rows = eastmoney[eastmoney["代码"].astype(str) == symbol_text]
            if not rows.empty:
                return rows.iloc[0], "akshare_index_spot_em"
        except Exception as exc:
            logger.warning(
                "AKShare Eastmoney index spot failed for %s: %s",
                symbol_text,
                exc,
            )
        if provisional_sina_row is not None:
            return provisional_sina_row, "akshare_index_spot_sina"
        return None

    def fetch_latest(
        self,
        symbol: Symbol,
        asset_class: AssetClass = AssetClass.STOCK,
    ) -> dict | None:
        """获取最新行情快照。"""
        import akshare as ak

        try:
            if asset_class == AssetClass.STOCK:
                frame = eastmoney_upstream.fetch_eastmoney_stock_bid_ask(
                    ak, self._call_with_retry, symbol=str(symbol)
                )
                observed_at = datetime.now(_CHINA_MARKET_TZ)
                payload = self._stock_bid_ask_payload(
                    frame,
                    observed_at=observed_at,
                )
                return self._normalize_latest_quote(symbol, asset_class, payload)

            elif asset_class == AssetClass.FUND:
                if open_end_snapshot := self._fetch_open_end_fund_latest(symbol):
                    return self._normalize_latest_quote(
                        symbol,
                        asset_class,
                        open_end_snapshot,
                        provider_symbol=self._resolve_open_end_fund_code(symbol),
                    )

                df = eastmoney_upstream.fetch_eastmoney_etf_spot(
                    ak, self._call_with_retry
                )
                row = df[df["代码"] == str(symbol)]
                if row.empty:
                    return None
                row = row.iloc[0]
                payload = {
                    "price": float(row["最新价"]),
                    "volume": float(row["成交额"]) if "成交额" in row else None,
                    "timestamp": str(row.get("时间", "")),
                    "quote_source": "akshare_fund_etf_spot",
                }
                if "名称" in row and str(row["名称"]).strip():
                    payload["name"] = str(row["名称"]).strip()
                    payload["display_name"] = str(row["名称"]).strip()
                return self._normalize_latest_quote(symbol, asset_class, payload)

            elif asset_class == AssetClass.GOLD:
                df = sge_upstream.fetch_sge_gold_spot(
                    ak, self._call_with_retry, symbol=str(symbol)
                )
                if df.empty:
                    return None
                row = df.iloc[0]
                return self._normalize_latest_quote(
                    symbol,
                    asset_class,
                    {
                        "price": (
                            float(row["最新价"])
                            if "最新价" in row
                            else float(row.iloc[0])
                        ),
                        "volume": None,
                        "timestamp": str(row.get("时间", "")),
                        "quote_source": "akshare_sge_spot",
                    },
                )

            elif asset_class == AssetClass.BOND:
                df = sina_upstream.fetch_sina_bond_spot(ak, self._call_with_retry)
                row = df[df["代码"] == str(symbol)]
                if row.empty:
                    return None
                row = row.iloc[0]
                return self._normalize_latest_quote(
                    symbol,
                    asset_class,
                    {
                        "price": (
                            float(row["最新价"])
                            if "最新价" in row
                            else float(row.iloc[0])
                        ),
                        "volume": None,
                        "timestamp": str(row.get("时间", "")),
                        "quote_source": "akshare_bond_spot",
                    },
                )

            elif asset_class == AssetClass.INDEX:
                index_result = self._fetch_index_latest_row(ak, symbol)
                if index_result is None:
                    return None
                row, quote_source = index_result
                payload = {
                    "price": float(row["最新价"]),
                    "volume": _row_float(row, "成交额", "成交量"),
                    "timestamp": str(row.get("时间", "")),
                    "quote_source": quote_source,
                }
                previous_close = _row_float(row, "昨收", "昨收价", "昨日收盘")
                change = _row_float(row, "涨跌额")
                change_percent = _row_float(row, "涨跌幅")
                if previous_close is not None:
                    payload["previous_close"] = previous_close
                    payload["previous_close_date"] = _previous_weekday(
                        datetime.now().date()
                    ).isoformat()
                if change is not None:
                    payload["change"] = change
                if change_percent is not None:
                    payload["change_percent"] = change_percent / 100
                if "名称" in row and str(row["名称"]).strip():
                    payload["name"] = str(row["名称"]).strip()
                    payload["display_name"] = str(row["名称"]).strip()
                return self._normalize_latest_quote(symbol, asset_class, payload)

        except Exception as exc:
            logger.warning(
                "fetch_latest failed for %s (%s): %s", symbol, asset_class, exc
            )
            return None

    @staticmethod
    def _normalize_latest_quote(
        symbol: Symbol,
        asset_class: AssetClass,
        payload: dict | None,
        provider_symbol: str | None = None,
    ) -> dict | None:
        if payload is not None:
            route = _QUOTE_UPSTREAM.get(str(payload.get("quote_source") or ""))
            if route is not None:
                upstream_group, transport_sdk = route
                metadata = payload.get("metadata")
                provenance = dict(metadata) if isinstance(metadata, dict) else {}
                provenance["upstream_group"] = upstream_group
                if transport_sdk is not None:
                    provenance["transport_sdk"] = transport_sdk
                payload = {**payload, "metadata": provenance}
        quote = normalize_provider_quote(
            symbol,
            asset_class,
            payload,
            provider_name="akshare",
            provider_symbol=provider_symbol or str(symbol),
        )
        return None if quote is None else quote.to_payload()

    @staticmethod
    def _normalize_bars(
        df: pd.DataFrame,
        col_map: dict,
        has_volume: bool = True,
    ) -> pd.DataFrame:
        """将 AKShare 返回的列名映射到统一格式。"""
        # 只映射存在的列
        existing = {k: v for k, v in col_map.items() if k in df.columns}
        df = df.rename(columns=existing)

        if "timestamp" in df.columns:
            df["timestamp"] = pd.to_datetime(df["timestamp"])

        if not has_volume:
            df["volume"] = 0
            df["amount"] = 0

        # 确保关键列存在且为 float
        for col in ("open", "high", "low", "close", "volume"):
            if col in df.columns:
                df[col] = pd.to_numeric(df[col], errors="coerce")

        return df
