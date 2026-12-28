from decimal import Decimal as D

import pytest

from analytics.peer_attribution import attribute_peer_pnl, match_style_peers


def attribute(peers, returns):
    return attribute_peer_pnl(
        opening_value=D(1000),
        gross_pnl=D(-30),
        market_return=D("-0.01"),
        peers=peers,
        returns=returns,
    )


def test_opening_exposure_separates_market_peer_and_position_effects():
    result = attribute(["b", "a"], {"a": D("-0.05"), "b": D("0.01"), "new": D(1)})
    assert result.market == -10
    assert result.peer_effect == -10
    assert result.relative_to_peers == -10
    assert result.unexplained == 0


@pytest.mark.parametrize("peers", [[], ["a"], ["a", "b", "missing", "suspended"]])
def test_missing_or_thin_peers_preserve_unexplained_amount(peers):
    result = attribute(peers, {"a": D(0), "b": D("0.02"), "suspended": None})
    assert result.market == -10
    assert result.unexplained == -20
    assert result.peer_effect is result.relative_to_peers is None
    assert result.missing_peers == (("missing", "suspended") if len(peers) > 1 else ())


def test_duplicate_peers_cannot_inflate_coverage():
    with pytest.raises(ValueError, match="invalid_peer_universe"):
        attribute(["a", "a"], {"a": D(0)})


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-1.01"])
def test_invalid_return_is_not_a_missing_quote(bad):
    with pytest.raises(ValueError, match="invalid_peer_return"):
        attribute(["a", "b"], {"a": D(bad)})


def test_peer_matching_uses_only_prior_ranks_and_keeps_missing_return():
    ranks = {
        "stock": (D(".5"), D(".3")),
        "held": (D(".5"), D(".3")),
        "a": (D(".4"), D(".3")),
        "b": (D(".6"), D(".3")),
        "c": (D(".5"), D(".31")),
    }
    peers = match_style_peers(
        symbol="stock",
        held=["held"],
        universe=["stock", "held", "b", "a", "c", "a"],
        percentiles=ranks,
        count=2,
    )
    assert peers == ("c", "a")
    result = attribute(peers, {"a": D(0), "b": D(".02")})
    assert result.missing_peers == ("c",)
    assert result.unexplained == -20


def test_incomplete_match_does_not_use_a_smaller_group():
    ranks = {"a": (D(0),), "b": (D(1),)}
    for target in ("a", "missing"):
        assert (
            match_style_peers(
                symbol=target,
                held=[],
                universe=["a", "b", "b", "missing"],
                percentiles=ranks,
                count=2,
            )
            == ()
        )


@pytest.mark.parametrize("bad", [(), (D("NaN"),), (D("1.01"),), (D(0), D(".1"))])
def test_rejects_invalid_or_inconsistent_style_inputs(bad):
    with pytest.raises(ValueError):
        match_style_peers(
            symbol="stock",
            held=[],
            universe=["a", "b"],
            percentiles={"stock": (D(0),), "a": bad, "b": (D(1),)},
            count=2,
        )
