"""pytest shared configuration."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

import pytest

from core.types import Symbol


def pytest_addoption(parser) -> None:
    parser.addoption(
        "--ci-shard",
        metavar="INDEX/TOTAL",
        help="Run one deterministic, file-preserving shard of the collected tests",
    )


def pytest_collection_modifyitems(config, items) -> None:
    """Apply coarse test layers from stable paths instead of per-test boilerplate."""
    for item in items:
        path = str(item.path).replace("\\", "/")
        name = item.name
        if _is_api_contract_test(path):
            item.add_marker(pytest.mark.api_contract)
        else:
            item.add_marker(pytest.mark.unit)

        if _is_trading_safety_test(path):
            item.add_marker(pytest.mark.trading_safety)

        if _is_slow_test(path, name):
            item.add_marker(pytest.mark.slow)

    shard = config.getoption("--ci-shard")
    if shard is None:
        return
    try:
        index, total = map(int, shard.split("/"))
        if not 1 <= index <= total:
            raise ValueError
    except ValueError:
        raise pytest.UsageError(
            "--ci-shard must be INDEX/TOTAL with 1 <= INDEX <= TOTAL"
        ) from None

    # Keep all tests from a file together, as xdist's loadfile already does.
    # Test counts provide a deterministic workload proxy without depending on
    # mutable past timing artifacts or a manually maintained test inventory.
    counts: dict[str, int] = {}
    for item in items:
        path = item.path.relative_to(config.rootpath).as_posix()
        counts[path] = counts.get(path, 0) + 1
    if total > len(counts):
        raise pytest.UsageError("--ci-shard total exceeds the collected test files")
    assignments: dict[str, int] = {}
    loads = [0] * total
    for path, count in sorted(counts.items(), key=lambda entry: (-entry[1], entry[0])):
        target = min(range(total), key=lambda slot: (loads[slot], slot))
        assignments[path] = target + 1
        loads[target] += count
    selected, deselected = [], []
    for item in items:
        path = item.path.relative_to(config.rootpath).as_posix()
        (selected if assignments[path] == index else deselected).append(item)
    items[:] = selected
    config.hook.pytest_deselected(items=deselected)


def _is_api_contract_test(path: str) -> bool:
    filename = path.rsplit("/", 1)[-1]
    return filename in {
        "test_server_db.py",
        "test_server_routes.py",
    } or (
        "/tests/server/" in path
        and filename
        in {
            "test_bridge.py",
            "test_account_truth_routes.py",
            "test_fund_nav_sync.py",
            "test_ledger_repository.py",
            "test_ledger_routes.py",
            "test_projection_service.py",
            "test_scheduler_quote_fetch_runs.py",
            "test_signal_journal_routes.py",
            "test_trading_routes.py",
        }
    )


def _is_slow_test(path: str, name: str) -> bool:
    filename = path.rsplit("/", 1)[-1]
    return filename == "test_benchmark_fixtures.py" or name in {
        "test_poll_all_times_out_slow_symbols_without_blocking_fast_quotes",
        "test_tushare_default_realtime_timeout_waits_for_slow_valid_quote",
        "test_scheduler_waits_between_poll_iterations",
    }


def _is_trading_safety_test(path: str) -> bool:
    filename = path.rsplit("/", 1)[-1]
    return filename in {
        "test_account_truth_gate.py",
        "test_automation_control.py",
        "test_controlled_submission_reconciliation_clearance.py",
        "test_execution_batch_reconciliation.py",
        "test_oms_service.py",
        "test_paper_shadow_run_service.py",
        "test_strategy_broker_boundary.py",
        "test_trading_controls.py",
    }


@pytest.fixture
def symbol_600519() -> Symbol:
    return Symbol("600519")


@pytest.fixture
def symbol_510300() -> Symbol:
    return Symbol("510300")


@pytest.fixture
def now() -> datetime:
    return datetime(2024, 1, 15, 10, 0, 0)


@pytest.fixture
def decimal_close() -> Decimal:
    return Decimal("1850.00")
