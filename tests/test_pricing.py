import json
import pathlib
from decimal import Decimal

import pytest

from pricing import backward_max_bid, fee_at_price, forward_price, get_platforms, resolve_overrides

CONFIG = json.loads(
    (pathlib.Path(__file__).resolve().parents[1] / "config" / "config.json").read_text(encoding="utf-8")
)


@pytest.mark.parametrize("cost_basis", [60, 150, 400, 1200])
def test_forward_price_leaves_exactly_the_target(cost_basis):
    """At each tier's list price, the platform's fees come off and what's left covers
    cost basis + shipping + the profit target (to the cent)."""
    result = forward_price({"total_cost_basis_usd": cost_basis, "total_landed_cost_usd": cost_basis}, CONFIG)
    tax, ad, shipping, _ = resolve_overrides(CONFIG)
    plats = get_platforms(CONFIG)
    for tier in ("fast", "standard", "patient"):
        target = Decimal(str(result[tier]["profit_target"]))
        for pid, price in result[tier]["prices"].items():
            price = Decimal(str(price))
            net = price - fee_at_price(plats[pid], price, tax, ad)
            assert abs(net - (Decimal(cost_basis) + shipping + target)) <= Decimal("0.02"), (tier, pid)


def test_min_profit_floor_applies_to_cheap_watches():
    result = forward_price({"total_cost_basis_usd": 60}, CONFIG)
    floor = float(CONFIG["min_profit_usd"])
    assert result["fast"]["profit_target"] == floor          # 20% of $60 is below the floor
    assert result["patient"]["profit_target"] == floor


def test_roi_wins_on_expensive_watches():
    result = forward_price({"total_cost_basis_usd": 1000}, CONFIG)
    assert result["patient"]["profit_target"] == 500.0


def test_max_bid_never_promises_less_than_the_floor():
    result = backward_max_bid({"expected_sale_usd": 350, "fx_rate": 150}, CONFIG)
    floor = float(CONFIG["min_profit_usd"])
    for tier in ("fast", "standard", "patient"):
        assert result[tier]["profit_target"] >= floor - 0.01
        assert result[tier]["max_bid_jpy"] == pytest.approx(result[tier]["max_auction_usd"] * 150, abs=1)


def test_max_bid_lower_for_higher_roi():
    result = backward_max_bid({"expected_sale_usd": 900, "fx_rate": 150}, CONFIG)
    assert result["fast"]["max_bid_jpy"] >= result["standard"]["max_bid_jpy"] >= result["patient"]["max_bid_jpy"]
