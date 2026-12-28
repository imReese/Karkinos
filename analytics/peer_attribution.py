"""One-period attribution against peers specified before observing returns."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class PeerAttribution:
    market: Decimal
    peer_effect: Decimal | None
    relative_to_peers: Decimal | None
    unexplained: Decimal
    missing_peers: tuple[str, ...]


def match_style_peers(
    *,
    symbol: str,
    universe: Collection[str],
    held: Collection[str],
    percentiles: Mapping[str, Sequence[Decimal]],
    count: int,
) -> tuple[str, ...]:
    """Match a fixed-size group from a decision-time industry universe.

    Ranks must use the same features and cross section for every symbol.
    Missing histories are ineligible. Never replace a match based on a
    subsequent return or fill.
    """
    if type(count) is not int or count < 2:
        raise ValueError("invalid_peer_count")
    if isinstance(universe, (str, bytes)) or isinstance(held, (str, bytes)):
        raise ValueError("invalid_peer_universe")
    target = percentiles.get(symbol)
    if target is None:
        return ()

    def validate(values: Sequence[Decimal]) -> None:
        if not values or any(not v.is_finite() or not 0 <= v <= 1 for v in values):
            raise ValueError("invalid_peer_percentiles")

    validate(target)
    distances = []
    for name in set(universe).difference(held, (symbol,)):
        values = percentiles.get(name)
        if values is None:
            continue
        validate(values)
        if len(values) != len(target):
            raise ValueError("inconsistent_peer_features")
        distance = sum((x - y) ** 2 for x, y in zip(values, target, strict=True))
        distances.append((distance, name))
    if len(distances) < count:
        return ()
    return tuple(name for _, name in sorted(distances)[:count])


def attribute_peer_pnl(
    *,
    opening_value: Decimal,
    gross_pnl: Decimal,
    market_return: Decimal,
    peers: Collection[str],
    returns: Mapping[str, Decimal | None],
) -> PeerAttribution:
    """Split gross P&L using an equal-weight reference, never a tradable target.

    Supply a frozen peer list excluding the position and aligned simple returns
    including distributions. A missing observation leaves the entire active
    amount unexplained. Never reweight the remaining names using hindsight.
    """
    if (
        not opening_value.is_finite()
        or opening_value <= 0
        or not gross_pnl.is_finite()
        or not market_return.is_finite()
        or market_return < -1
    ):
        raise ValueError("invalid_attribution_inputs")
    if isinstance(peers, (str, bytes)) or len(set(peers)) != len(peers):
        raise ValueError("invalid_peer_universe")

    market = opening_value * market_return
    total = Decimal(0)
    missing = []
    for symbol in sorted(peers):
        value = returns.get(symbol)
        if value is None:
            missing.append(symbol)
        elif not value.is_finite() or value < -1:
            raise ValueError("invalid_peer_return")
        else:
            total += value
    if missing or len(peers) < 2:
        return PeerAttribution(market, None, None, gross_pnl - market, tuple(missing))

    reference = opening_value * total / len(peers)
    return PeerAttribution(
        market, reference - market, gross_pnl - reference, Decimal(0), ()
    )
