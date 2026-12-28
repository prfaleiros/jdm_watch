import pytest

from costs import (
    buyee_fees_usd, recalc_landed, recalc_profit, split_addcost_totals, total_cost_basis,
)


def test_buyee_fees_prefers_actual_charge():
    watch = {"buyee_fees_usd": "7.5", "buyee_platform_jpy": 500, "auction_price_usd": 100,
             "auction_price_jpy": 15000}
    assert buyee_fees_usd(watch) == 7.5


def test_buyee_fees_estimated_from_auction_rate_when_no_actual():
    # ¥1,900 of fees at the auction's own ¥150/$ rate
    watch = {"buyee_platform_jpy": 500, "buyee_inspection_jpy": 500, "domestic_shipping_jpy": 900,
             "auction_price_usd": 150, "auction_price_jpy": 22500}
    assert buyee_fees_usd(watch) == 12.67


def test_landed_is_acquisition_only():
    watch = {"auction_price_usd": 100, "customs_duty_usd": 15, "intl_shipping_usd": 30,
             "buyee_fees_usd": 7.5, "total_additional_costs_usd": 99}
    assert recalc_landed(watch) == 152.5


def test_addcost_split_presale_vs_all():
    items = [
        {"amount_usd": 10, "category": "part"},
        {"amount_usd": 2.5, "category": "consumable"},
        {"amount_usd": 8, "category": "advertising"},
        {"amount_usd": 4, "category": "shipping"},
    ]
    assert split_addcost_totals(items) == (12.5, 24.5)
    assert total_cost_basis(152.5, 12.5) == 165.0


def test_profit_formula():
    watch = {"sale_price_usd": 300, "platform_fees_usd": 45.4, "shipping_cost_usd": 6,
             "total_landed_cost_usd": 152.5, "total_additional_costs_usd": 10,
             "total_labor_hours": 2}
    assert recalc_profit(watch, {"labor_rate": "1"}) == 84.1


def test_no_profit_before_sale():
    assert recalc_profit({"sale_price_usd": None}, {}) is None


@pytest.mark.parametrize("bad", ["abc", "", None, [], {}])
def test_bad_values_never_raise(bad):
    # The Admin tab can patch any text into these fields; recalcs must not crash.
    watch = {"auction_price_usd": bad, "customs_duty_usd": bad, "intl_shipping_usd": bad,
             "buyee_fees_usd": bad, "total_labor_hours": bad, "sale_price_usd": "abc"}
    recalc_landed(watch)
    recalc_profit(watch, {"labor_rate": bad})
