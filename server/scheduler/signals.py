"""Signal persistence and notification projection for the trading scheduler."""

from __future__ import annotations

from core.events import SignalEvent
from core.types import AssetClass, Symbol
from server.scheduler.contracts import SchedulerNotifier, SchedulerSignalDatabase
from server.services.decision.recommendation_flow import build_recommendation_cycle


def handle_scheduler_signal(
    event: SignalEvent,
    *,
    watchlist: list[tuple[Symbol, AssetClass]],
    database: SchedulerSignalDatabase | None,
    notifier: SchedulerNotifier | None,
) -> None:
    """Persist a signal candidate and optionally notify without adding authority."""

    action_direction = "buy" if event.target_weight > 0 else "sell"
    asset_class = "stock"
    for symbol, configured_asset_class in watchlist:
        if symbol == event.symbol:
            asset_class = configured_asset_class.value
            break

    if database is not None:
        signal_id = database.save_signal_sync(
            timestamp=str(event.timestamp),
            strategy_id=event.strategy_id,
            symbol=str(event.symbol),
            direction=action_direction,
            target_weight=float(event.target_weight),
            price=float(event.price) if event.price else None,
            asset_class=asset_class,
        )
        cycle = build_recommendation_cycle(
            signals=[
                {
                    "id": signal_id,
                    "timestamp": str(event.timestamp),
                    "strategy_id": event.strategy_id,
                    "symbol": str(event.symbol),
                    "direction": action_direction,
                    "target_weight": float(event.target_weight),
                    "price": float(event.price) if event.price else None,
                    "asset_class": asset_class,
                }
            ],
        )
        for task in cycle.tasks:
            database.upsert_action_task_sync(
                source_signal_id=task.source_signal_id,
                symbol=task.symbol,
                title=task.title,
                detail=task.detail,
                direction=task.direction,
                urgency=(
                    "high"
                    if task.direction == "buy" and task.target_weight > 0
                    else "medium"
                ),
                target_weight=task.target_weight,
                price=task.price,
                strategy_id=task.strategy_id,
                timestamp=task.timestamp,
                asset_class=task.asset_class,
            )

    if notifier is None:
        return
    notifier.send(
        title="Karkinos · 本机信号更新",
        message="请在本机查看记录并核验当前条件。未提交订单。",
    )


__all__ = [
    "handle_scheduler_signal",
]
