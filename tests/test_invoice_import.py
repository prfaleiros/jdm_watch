import random

import pytest

from costs import recalc_landed
from invoice_import import (
    find_duplicates, imported_before, line_total, merge_patch, new_watch_payload, part_changes,
    plan_costs, record_notes, share_gaps, split,
)


def L(price, fees=0, charged=0):
    return {"price_jpy": price, "fees_jpy": fees, "charged_usd": charged}


SHARED = {"buyee": 1000, "clearance": 1200, "intl": 6000, "duty": 2500}


def cents(x):
    return round(x * 100)


# ── Allocation ────────────────────────────────────────────────────────────────

def test_shares_follow_item_price_not_item_count():
    plan = plan_costs([L(15000), L(5000)], SHARED, 150)
    a, b = plan["lines"]
    assert (a["clearance"], b["clearance"]) == (6.0, 2.0)
    assert (a["intl"], b["intl"]) == (30.0, 10.0)
    assert (a["auction"], a["source"], a["rate"]) == (100.0, "estimate", 150.0)


def test_remainder_goes_to_the_most_expensive_line():
    assert split(100, [1, 1, 1]) == [34, 33, 33]
    assert split(100, [1, 1, 4]) == [17, 17, 66]
    assert split(100, [0, 0]) == [50, 50]
    assert split(0, [3, 1]) == [0, 0]


def test_lines_always_add_up_to_the_invoice_total():
    rng = random.Random(7)
    for _ in range(500):
        lines = [L(rng.randint(0, 60000), rng.randint(0, 2000)) for _ in range(rng.randint(1, 7))]
        shared = {k: rng.randint(0, 9000) for k in SHARED}
        fx = rng.choice([149.37, 150, 155.5])
        total_jpy = sum(l["price_jpy"] + l["fees_jpy"] for l in lines) + sum(shared.values())
        plan = plan_costs(lines, shared, fx)
        assert abs(plan["total"] - total_jpy / fx) < 0.00501
        assert cents(sum(line_total(l) for l in plan["lines"])) == cents(plan["total"])
        assert share_gaps(plan["lines"], plan["shared"]) == {}
        if total_jpy:
            charge = round(total_jpy / 151.3, 2)
            assert plan_costs(lines, shared, fx, charge)["total"] == charge


# ── Actual charges ────────────────────────────────────────────────────────────

def test_item_charge_sets_its_own_rate():
    plan = plan_costs([L(6000, charged=45), L(3000)], SHARED, 150)
    a, b = plan["lines"]
    assert (a["auction"], a["source"], a["rate"]) == (45.0, "actual", 133.33)
    assert (b["auction"], b["source"]) == (20.0, "estimate")


def test_package_charge_covers_everything_without_an_item_charge():
    plan = plan_costs([L(6000, charged=45), L(3000)], SHARED, 150, package_usd=100)
    assert plan["source"] == "actual" and plan["rate"] == 137.0   # 13,700 yen for $100
    assert plan["total"] == 145.0
    assert plan["lines"][0]["auction"] == 45.0
    assert plan["lines"][1]["source"] == "actual"


def test_edited_shares_report_what_is_missing():
    plan = plan_costs([L(15000), L(5000)], SHARED, 150)
    plan["lines"][0]["intl"] = 29.5
    assert share_gaps(plan["lines"], plan["shared"]) == {"intl": 0.5}


# ── Records ───────────────────────────────────────────────────────────────────

ITEM = {
    "brand": "Seiko", "collection": "", "reference": "", "is_personal": False,
    "initial_status": "received", "record_notes": "n", "auction_price_jpy": 15000,
    "buyee_platform_jpy": 0, "buyee_inspection_jpy": 500, "domestic_shipping_jpy": 700,
}


def test_new_watch_landed_cost_equals_its_invoice_share():
    for package in (0, 210.55):
        plan = plan_costs([L(15000, 1200), L(5000)], SHARED, 150, package)
        payload = new_watch_payload(ITEM, plan["lines"][0], buyee_share_jpy=750)
        assert recalc_landed(payload) == line_total(plan["lines"][0])
        assert payload["reference"] == "UNKNOWN"
        assert payload["buyee_platform_jpy"] == 750
        assert (payload["auction_charged_usd"] > 0) == bool(package)


def test_merge_keeps_recorded_price_when_invoice_only_has_an_estimate():
    line = plan_costs([L(15000)], SHARED, 150)["lines"][0]
    current = {"auction_price_jpy": 15000, "auction_price_usd": 112.4, "notes": "Runs well"}
    patch = merge_patch(ITEM, line, current, "W1")
    assert "auction_price_usd" not in patch and "fx_rate_source" not in patch
    assert patch["customs_clearance_usd"] == 8.0
    assert patch["notes"] == "Runs well\nCosts updated from invoice W1"
    # A different yen price means the recorded USD belongs to something else.
    assert merge_patch(ITEM, line, {**current, "auction_price_jpy": 900})["auction_price_usd"] == 100.0


def test_merge_uses_actual_charge():
    line = plan_costs([L(15000, charged=118)], SHARED, 150)["lines"][0]
    patch = merge_patch(ITEM, line, {"auction_price_jpy": 15000, "auction_price_usd": 100})
    assert patch["auction_charged_usd"] == 118.0 and patch["fx_rate_source"] == "actual"


def test_part_adds_shares_on_top_of_existing_fees():
    line = plan_costs([L(15000, 300), L(5000)], SHARED, 150)["lines"][0]
    amount, patch = part_changes(line, {"intl_shipping_usd": 12.34, "customs_duty_usd": None})
    assert amount == 107.0            # part 100 + own fees 2 + Buyee service share 5
    assert patch == {"customs_clearance_usd": 6.0, "intl_shipping_usd": 42.34, "customs_duty_usd": 12.5}
    assert round(amount + 6 + 30 + 12.5, 2) == line_total(line)


def test_prefilled_notes():
    assert record_notes({"purchase_platform": "Yahoo Auctions", "purchase_date": "2026-12-10",
                         "notes": "Coupon used"}, "W1") == (
        "Imported from invoice W1. Bought on Yahoo Auctions 2026-12-10. Coupon used")
    assert record_notes({}, "") == ""


# ── Duplicates ────────────────────────────────────────────────────────────────

WATCHES = [{"watch_id": "a", "reference": "7B22-0AY0", "serial": "123456", "auction_price_jpy": 15000,
            "auction_price_usd": "oops", "auction_charged_usd": 101.5, "notes": "Imported from invoice W12."}]


@pytest.mark.parametrize("kwargs,hit", [
    ({"serial": "123456"}, True),
    ({"price_jpy": 15000}, True),
    ({"price_usd": 101.5}, True),
    ({}, False),                                 # same reference alone is normal
    ({"serial": "999", "price_jpy": 1}, False),
])
def test_duplicates_need_reference_plus_serial_or_price(kwargs, hit):
    assert bool(find_duplicates(WATCHES, "7b22 0ay0", **kwargs)) is hit
    assert find_duplicates(WATCHES, "7B24-0BH0", **kwargs) == []
    assert find_duplicates(WATCHES, "", **kwargs) == []


def test_invoice_imported_before():
    assert len(imported_before(WATCHES, "W12")) == 1
    assert imported_before(WATCHES, "W1") == []
    assert imported_before(WATCHES, "") == []
