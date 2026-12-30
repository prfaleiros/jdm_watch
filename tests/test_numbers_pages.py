"""App tab, Financials and Watch page show the same shared numbers, against a fake API."""
import pathlib
import sys
import types

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parents[1] / "streamlit_app"


def watch(wid, status, personal=False, cost=100, **kw):
    return {"watch_id": wid, "current_status": status, "is_personal": personal, "brand": "Seiko",
            "collection": "Brightz", "reference": f"REF-{wid}", "updated_at": "2026-01-01",
            "total_landed_cost_usd": cost, "total_cost_basis_usd": cost, **kw}


def sold(wid, price, profit, **kw):
    return watch(wid, "sold", sale_price_usd=price, net_profit_usd=profit, sale_platform="ebay",
                 listed_date="2026-01-01", sale_date="2026-01-11", **kw)


@pytest.fixture
def api(monkeypatch):
    import streamlit as st
    st.cache_data.clear()
    fake = types.ModuleType("api")
    fake.watches = [
        watch("a", "on_bench"), watch("b", "on_bench", personal=True, cost=900),
        watch("c", "listed", cost=50.5, listed_date="2020-01-01"),
        sold("d", 200, 60.25), sold("e", 100, 39.75, collection="Spirit"),
        sold("f", 999, 999, personal=True),
    ]
    fake.transitions, fake.updates = [], []
    history = [{"from_status": "received", "to_status": "on_bench", "event_date": "2026-01-05",
                "timestamp": "2026-01-05T00:00:00"}]

    def get_watch(wid):
        w = next(w for w in fake.watches if w["watch_id"] == wid)
        return {**w, "transitions": history, "additional_costs": []}

    def update_watch(wid, data):
        fake.updates.append(data)
        next(w for w in fake.watches if w["watch_id"] == wid).update(data)

    fake.get_watch, fake.update_watch = get_watch, update_watch
    fake.list_watches = fake.export_watches = lambda: [dict(w) for w in fake.watches]
    fake.add_transition = lambda *args: fake.transitions.append(args)
    fake.get_config = lambda: {}
    monkeypatch.setitem(sys.modules, "api", fake)
    # inventory.py imports `api` once; drop it so each test gets this fake
    monkeypatch.delitem(sys.modules, "inventory", raising=False)
    return fake


def run(page):
    at = AppTest.from_file(str(ROOT / page), default_timeout=30).run()
    assert not at.exception, at.exception
    return at


def values(at):
    return {m.label: m.value for m in at.metric}


def test_app_and_financials_agree(api):
    app, fin = values(run("app.py")), values(run("pages/9_Financials.py"))
    assert app["Active (business)"] == fin["Active pieces (business)"] == "2"
    assert app["Active cost (business)"] == fin["Capital tied up"] == "$150.50"
    assert app["Sold (business)"] == fin["Sold (business)"] == "2"
    assert app["Active (personal)"] == "1"
    assert (fin["Revenue"], fin["Profit"], fin["Avg days to sell"]) == ("$300.00", "$100.00", "10.0")


def test_app_status_table_adds_up(api):
    at = run("app.py")
    table = next(d.value for d in at.dataframe if "Business" in d.value.columns)
    assert list(table.iloc[-1]) == ["Total", 4, 2, 6]
    assert any("(2 business, 1 personal)" in c.value for c in at.caption)


def test_financials_groups_reconcile_for_every_grouping(api):
    at = run("pages/9_Financials.py")
    for choice in at.selectbox[0].options:
        at.selectbox[0].select(choice).run()
        assert not at.exception and not at.error
        assert any("add up to the totals above" in c.value for c in at.caption)


def test_financials_flags_a_slow_listing(api):
    assert any("REF-c" in w.value for w in run("pages/9_Financials.py").warning)


def test_financials_survives_unreadable_history(api):
    def broken(_):
        raise RuntimeError("down")
    api.get_watch = broken
    assert any("Couldn't read the history" in w.value for w in run("pages/9_Financials.py").warning)


@pytest.mark.parametrize("change", [True, False])
def test_personal_change_is_logged_with_a_date(api, change):
    at = AppTest.from_file(str(ROOT / "pages/2_Watch.py"), default_timeout=30)
    at.session_state["selected_watch_id"] = "a"
    at.run()
    assert not at.exception, at.exception
    if change:
        next(c for c in at.checkbox if c.label == "Personal piece").check()
    next(b for b in at.button if b.label == "Save Changes").click().run()
    assert not at.exception, at.exception
    assert api.updates == ([{"is_personal": True}] if change else [])  # only what was edited
    if change:
        (wid, status, hours, note, day), = api.transitions
        assert (wid, status, hours, note) == ("a", "on_bench", 0, "Moved to personal") and len(day) == 10
    else:
        assert api.transitions == []
