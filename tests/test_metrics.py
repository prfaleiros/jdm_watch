"""Shared business numbers: every split must add up to the same totals."""
from datetime import date

import pytest

import metrics


def watch(wid="w", status="on_bench", personal=False, **kw):
    return {"watch_id": wid, "current_status": status, "is_personal": personal, **kw}


def sale(price=100, profit=20, collection="Brightz", listed="2026-01-01", sold="2026-01-11", **kw):
    return watch(status="sold", sale_price_usd=price, net_profit_usd=profit, collection=collection,
                 listed_date=listed, sale_date=sold, **kw)


STOCK = [
    watch("a", "on_bench", total_cost_basis_usd=100.10),
    watch("b", "on_bench", personal=True, total_cost_basis_usd=500),
    watch("c", "listed", total_landed_cost_usd=50.05),
    watch("d", "made_up_status", total_cost_basis_usd=1),
    sale(), sale(personal=True), watch("e", "shipped"),
]


def test_status_rows_partition_the_records():
    rows = metrics.status_table(STOCK)
    assert sum(r["total"] for r in rows) == len(STOCK)
    assert all(r["business"] + r["personal"] == r["total"] for r in rows)
    assert rows[0] == {"status": "On Bench", "business": 1, "personal": 1, "total": 2, "capital": 100.10}
    assert len(metrics.active(STOCK)) + len(metrics.sold(STOCK)) == len(STOCK)


def test_status_capital_adds_up_to_business_capital():
    stock = metrics.active(STOCK)
    total = metrics.capital(metrics.business(stock))
    assert total == 151.15
    assert round(sum(r["capital"] for r in metrics.status_table(stock)), 2) == total


@pytest.mark.parametrize("value,expected", [
    (True, True), (False, False), (None, False), ("true", True), ("false", False), (1, True)])
def test_is_personal(value, expected):
    assert metrics.is_personal({"is_personal": value}) is expected


def test_count_label_says_whether_personal_is_included():
    assert metrics.count_label([watch(), watch(personal=True)]) == "2 watches (1 business, 1 personal)"
    assert metrics.count_label([watch()]) == "1 watch (business only)"
    assert metrics.count_label([watch(personal=True)] * 2) == "2 watches (personal only)"


def test_groups_reconcile_to_the_headline():
    sales = [sale(99.99, 33.33), sale(0.1, 0.2, "brightz "), sale(200, -5.55, "Spirit"),
             sale(10, 1, None), sale(10, 1, "")]
    total = metrics.sales_summary(sales)
    rows = metrics.sales_by(sales, lambda w: w["collection"])
    assert metrics.reconciles(rows, total)
    assert [(r["group"], r["sold"]) for r in rows] == [("Brightz", 2), ("(Unspecified)", 2), ("Spirit", 1)]
    assert total["profit"] == 29.98
    assert not metrics.reconciles(rows[1:], total)


def test_days_to_sell_uses_listing_not_record_age():
    good = sale(created_at="2025-01-01")
    sales = [good, sale(listed=None), sale(listed="2026-02-01"), sale(sold=None)]
    s = metrics.sales_summary(sales)
    assert (s["avg_days"], s["timed"], s["sold"]) == (10, 1, 4)
    assert metrics.days_to_sell(sale(sold="2026-01-01")) == 0


def test_no_sales():
    s = metrics.sales_summary([])
    assert (s["sold"], s["avg_profit"], s["margin"], s["avg_days"]) == (0, 0, 0, None)


def move(frm, to, day, ts=None):
    return {"from_status": frm, "to_status": to, "event_date": day, "timestamp": ts or f"{day}T00:00:00"}


def test_status_since():
    w = watch(status="on_bench")
    log = [move("received", "on_bench", "2026-01-05"), move("on_bench", "listed", "2026-02-01"),
           move("listed", "on_bench", "2026-03-01"), move("on_bench", "on_bench", "2026-04-01")]
    assert metrics.status_since(w, log) == date(2026, 3, 1)      # latest move, not a note
    assert metrics.status_since(w, log[:2]) is None              # changed without logging
    assert metrics.status_since(w, None) is None
    no_date = [{"from_status": "won", "to_status": "on_bench", "timestamp": "2026-01-02T10:00:00"}]
    assert metrics.status_since(w, no_date) == date(2026, 1, 2)


def test_aging_puts_the_oldest_bench_piece_first_and_flags_slow_listings():
    stock = [watch("new", "on_bench"), watch("old", "on_bench"), watch("unknown", "on_bench"),
             watch("slow", "listed"), watch("limit", "listed", listed_date="2026-03-02"), sale()]
    log = {"new": [move("received", "on_bench", "2026-03-20")],
           "old": [move("received", "on_bench", "2026-01-01")],
           "slow": [move("on_bench", "listed", "2026-03-01")], "limit": None}
    rows = metrics.aging(stock, log, date(2026, 4, 1))
    assert [(r["watch"]["watch_id"], r["days"], r["slow"]) for r in rows] == [
        ("old", 90, False), ("new", 12, False), ("unknown", None, False),
        ("slow", 31, True), ("limit", 30, False)]


def test_record_issues():
    def problems(w):
        return [text for _, text in metrics.record_issues([w])]
    assert problems(sale()) == [] and problems(watch()) == []
    assert "isn't marked sold" in problems(watch(sale_price_usd=10))[0]
    assert problems(sale(price=None)) == ["sold without a sale price"]
    assert "no listed date" in problems(sale(listed=None))[0]
    assert "but listed 2026-02-01" in problems(sale(listed="2026-02-01"))[0]


def test_bad_text_in_a_number_counts_as_zero():
    assert metrics.capital([watch(total_cost_basis_usd="oops", total_landed_cost_usd=5)]) == 5
    assert metrics.sales_summary([sale(price="oops")])["revenue"] == 0
