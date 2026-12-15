"""Account entry economics for manual candidates and read-only observations."""

from decimal import Decimal

from backtest.costs import RESEARCH_SLIPPAGE_BPS
from execution.manual_trade_fees import resolve_manual_trade_fee_breakdown

# Account screening assumption, not an expected return or a broker rate.
MAX_ROUND_TRIP_COST_RATE = Decimal("0.02")
SLIPPAGE = RESEARCH_SLIPPAGE_BPS / Decimal(10_000)


def modeled_stock_amount(
    config, symbol: str, price: Decimal, quantity: Decimal, *, direction: str
) -> Decimal | None:
    """Cash paid to buy or received on sale, including adverse price movement."""
    if direction not in {"buy", "sell"} or not all(
        value.is_finite() and value > 0 for value in (price, quantity)
    ):
        return None
    sign = 1 if direction == "buy" else -1
    slipped = price * (1 + sign * SLIPPAGE)
    fee = resolve_manual_trade_fee_breakdown(
        config,
        asset_class="stock",
        direction=direction,
        quantity=float(quantity),
        price=float(slipped),
        symbol=symbol,
    )
    if fee is None:
        return None
    amount = Decimal(str(fee.total_fee))
    if not amount.is_finite() or amount < 0:
        return None
    return slipped * quantity + sign * amount


def entry_cost_blocker(
    config, symbol: str, price: Decimal, quantity: Decimal
) -> str | None:
    """Compare a flat-price round trip with the notional of the sized order."""
    paid = modeled_stock_amount(config, symbol, price, quantity, direction="buy")
    received = modeled_stock_amount(config, symbol, price, quantity, direction="sell")
    if paid is None or received is None:
        return "cost_quote_unavailable"
    if paid - received > price * quantity * MAX_ROUND_TRIP_COST_RATE:
        return "round_trip_cost_exceeds_limit"
    return None
