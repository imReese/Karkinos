"""Backtest CLI for Karkinos.

This is a developer/operations tool. Use `./scripts/start_server.sh` for the
source Web service or the installed release's `karkinosctl` for the packaged
runtime.
"""

from __future__ import annotations

import argparse
import re
from datetime import datetime
from decimal import Decimal

from analytics.report import generate_report
from backtest.costs import RESEARCH_COST_STRESS_BPS, RESEARCH_MAX_VOLUME_PARTICIPATION
from backtest.engine import BacktestEngine, research_execution_config
from core.event_bus import EventBus
from server.bootstrap import (
    build_strategy,
    create_runtime_context,
    load_runtime_config,
    load_selected_runtime_environment_file,
)

DEFAULT_CAPITALS = tuple(map(Decimal, (16000, 50000, 100000, 200000, 500000)))


def _capital(value: str) -> Decimal:
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]{1,2})?", value) or Decimal(value) <= 0:
        raise argparse.ArgumentTypeError("本金必须为正数，最多两位小数")
    return Decimal(value)


def main(argv: list[str] | None = None) -> None:
    """Load runtime config, run a local backtest, and print the report."""
    parser = argparse.ArgumentParser(
        description="Run a local Karkinos backtest from ignored runtime config."
    )
    parser.add_argument(
        "--capital-grid",
        nargs="*",
        type=_capital,
        metavar="CNY",
        help="按本金分别从空仓回测，省略金额时使用 1.6、5、10、20、50 万元",
    )
    parser.add_argument(
        "--slippage-bps",
        type=int,
        choices=[int(bp) for bp in RESEARCH_COST_STRESS_BPS],
        help="指定单边滑点并启用研究成交量限制，本金对比默认 10 bp",
    )
    args = parser.parse_args(argv)
    grid = args.capital_grid
    if grid and len(set(grid)) != len(grid):
        parser.error("本金档位不能重复")

    load_selected_runtime_environment_file()
    config = load_runtime_config()
    runtime = create_runtime_context(config)
    manager = runtime.data_manager

    start = datetime.strptime(config.start_date, "%Y-%m-%d")
    end = datetime.strptime(config.end_date, "%Y-%m-%d")

    data_handlers = {}
    for sym, ac in runtime.watchlist:
        print(f"拉取数据: {sym} ({ac.value}) ...")
        handler = manager.get_bars(
            sym,
            start=start,
            end=end,
            asset_class=ac,
            instrument_type=runtime.instrument_types[sym],
        )
        data_handlers[sym] = handler

        print(f"  -> {handler.total_bars} 根K线")

    if not runtime.instruments:
        print("未配置任何标的，退出。")
        return

    # DataHandler restarts on iteration. Only market inputs are shared across runs.
    capitals = (config.initial_cash,) if grid is None else grid or DEFAULT_CAPITALS
    bps = args.slippage_bps
    if grid is not None and bps is None:
        bps = RESEARCH_COST_STRESS_BPS[0]
    if bps is not None:
        print(
            f"单边滑点 {bps} bp，单根 K 线成交量上限 "
            f"{RESEARCH_MAX_VOLUME_PARTICIPATION:.0%}，下一根 K 线收盘撮合"
        )
    rows = []
    for cash in capitals:
        engine = BacktestEngine(
            strategy=build_strategy(config, EventBus()),
            instruments=runtime.instruments,
            data_handlers=data_handlers,
            initial_cash=cash,
            execution_config=(
                research_execution_config(slippage_bps=Decimal(bps))
                if bps is not None
                else None
            ),
        )
        result = engine.run()
        print(generate_report(result))
        if grid is not None:
            rows.append(
                f"{cash:>14,.2f} {result.total_pnl:>14,.2f} "
                f"{result.total_return:>10.2%} {result.metrics.max_drawdown:>10.2%}"
                if result.equity_curve
                else f"{cash:>14,.2f}   无行情数据"
            )
    if rows:
        print("      本金 (元)      净盈亏 (元)     收益率   最大回撤")
        print(*rows, sep="\n")


if __name__ == "__main__":
    main()
