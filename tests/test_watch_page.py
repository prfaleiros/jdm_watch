"""Watch page: record fields, Close Sale and the eBay helper, plus eBay Drafts, on a fake API."""
import json
import pathlib
import sys
import types

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

REPO = pathlib.Path(__file__).resolve().parents[1]
PAGES = REPO / "streamlit_app" / "pages"


@pytest.fixture
def api(monkeypatch):
    import streamlit as st
    st.cache_data.clear()
    fake = types.ModuleType("api")
    fake.watch = {
        "watch_id": "a", "brand": "Seiko", "collection": "Brightz", "reference": "7B24-0BH0",
        "jdm_model": "SAGZ000", "current_status": "ready_to_list", "case_material": "Ceramic",
        "diameter_mm": 39, "color": "Black", "auction_price_usd": 200, "buyee_fees_usd": 10,
        "buyee_platform_jpy": 0, "total_landed_cost_usd": 210, "total_cost_basis_usd": 210,
        "notes": "Invoice W1", "caliber": "7B24",
    }
    fake.updates, fake.sales = [], []
    cfg = json.loads((REPO / "config" / "config.json").read_text(encoding="utf-8"))
    fake.get_config = lambda: cfg
    fake.get_watch = lambda wid: {**fake.watch, "transitions": [], "additional_costs": []}
    fake.export_watches = fake.list_watches = lambda: [dict(fake.watch)]
    fake.get_listing_report = lambda wid: {
        "title": "T", "description": "D", "specs": {"Jewels": 24}, "photos": [{"key": "photos/a/01_dial.jpg", "url": "https://photos.test/1.jpg"}],
        "pricing": {"patient": {"ebay_price": 432.1}, "breakdown": {}}}

    def update_watch(wid, data):
        fake.updates.append(data)
        fake.watch.update(data)

    def close_sale(wid, payload):
        fake.sales.append(payload)
        fake.watch["current_status"] = "sold"
        return {**payload, "net_profit_usd": 1.0}

    fake.update_watch, fake.close_sale = update_watch, close_sale
    monkeypatch.setitem(sys.modules, "api", fake)
    # fees.py and inventory.py keep the `api` they were first imported with
    for name in ("fees", "inventory"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    return fake


def page(name="2_Watch.py"):
    at = AppTest.from_file(str(PAGES / name), default_timeout=30)
    at.session_state["selected_watch_id"] = "a"
    at.run()
    assert not at.exception, at.exception
    return at


def by_label(items, label):
    return next(i for i in items if i.label == label)


def press(at, label):
    by_label(at.button, label).click().run()
    assert not at.exception, at.exception


def test_edit_saves_only_the_new_details(api):
    at = page()
    by_label(at.text_input, "Case code").input("0BH0")
    by_label(at.selectbox, "Box and papers").select("box")
    by_label(at.number_input, "Spare links").set_value(0)
    press(at, "Save Changes")
    assert api.updates == [{"case_code": "0BH0", "box_papers": "box", "spare_links": 0}]


def test_edit_can_clear_a_field(api):
    at = page()
    by_label(at.number_input, "Diameter (mm)").set_value(0)
    by_label(at.text_input, "Dial Color").input("")
    press(at, "Save Changes")
    assert api.updates == [{"diameter_mm": None, "color": ""}]


def close_metrics(at):
    return {m.label: m.value for m in at.metric if m.label.startswith(("Platform fee", "Ads", "Net profit"))}


def test_close_sale_estimates_from_platform_defaults(api):
    at = page()
    by_label(at.number_input, "Sale Price (USD) *").set_value(400).run()
    # eBay: 400 × 1.08 × 15% + 0.40 = 65.20; ads 5% = 20; 400 − 65.20 − 20 − 6 − 210 = 98.80
    assert close_metrics(at) == {"Platform fee (estimated)": "$65.20", "Ads (estimated)": "$20.00",
                                 "Net profit": "$98.80"}
    press(at, "Close Sale 💰")
    sale, = api.sales
    assert (sale["platform_fees_usd"], sale["ad_spend_usd"], sale["ad_rate_pct"]) == (65.2, 20.0, 5.0)
    assert "Platform fee $65.20 is an estimate" in sale["notes"]
    assert any("Sale closed" in s.value for s in at.success)


def test_close_sale_with_actual_amounts(api):
    at = page()
    by_label(at.number_input, "Sale Price (USD) *").set_value(400)
    by_label(at.number_input, "Actual platform fee ($)").set_value(60)
    by_label(at.number_input, "Actual ad charge ($)").set_value(0)
    by_label(at.number_input, "Shipping Paid (USD)").set_value(20)
    by_label(at.number_input, "Gift or surprise cost (USD)").set_value(10)
    at.run()
    assert close_metrics(at) == {"Platform fee": "$60.00", "Ads": "$0.00", "Net profit": "$100.00"}
    press(at, "Close Sale 💰")
    assert api.sales[0]["notes"] == "" and api.sales[0]["extra_cost_usd"] == 10


def test_platform_switch_changes_the_defaults(api):
    at = page()
    by_label(at.selectbox, "Platform").select("chrono24").run()
    assert not at.exception
    assert by_label(at.number_input, "Platform fee %").value == 6.5
    assert any((n.key or "").startswith("close_ad_a_chrono24") and n.value == 0 for n in at.number_input)


def test_preview_matches_what_the_backend_records(api, monkeypatch):
    """The form's profit and the close-sale Lambda's profit come out the same."""
    import importlib.util
    items, saved = [], {}
    db = types.ModuleType("db")
    db.get_item = lambda *a: api.watch
    db.put_item = items.append
    db.query_pk = lambda pk, prefix=None: [i for i in items if i["SK"].startswith(prefix)]
    db.update_fields = lambda pk, sk, fields: saved.update(fields)
    db.api_response = lambda code, body: body
    monkeypatch.setitem(sys.modules, "db", db)
    config = types.ModuleType("config")
    config.load_config = api.get_config
    monkeypatch.setitem(sys.modules, "config", config)
    at = page()
    by_label(at.number_input, "Sale Price (USD) *").set_value(333.33)
    by_label(at.number_input, "Hours (listing + packing)").set_value(1.5)
    by_label(at.number_input, "Gift or surprise cost (USD)").set_value(3.21)
    at.run()
    shown = close_metrics(at)["Net profit"]
    press(at, "Close Sale 💰")
    spec = importlib.util.spec_from_file_location("h_close", REPO / "lambdas/sales/close/handler.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    result = mod.handler({"pathParameters": {"id": "a"}, "body": json.dumps(api.sales[0])}, None)
    assert shown == f"${result['net_profit_usd']:,.2f}"


def test_ebay_helper_warns_then_saves_condition(api):
    at = page()
    assert any("Condition left out" in w.value for w in at.warning)
    by_label(at.text_area, "Condition (buyers see this)").input("Light wear.").run()
    assert not any("Condition left out" in w.value for w in at.warning)
    html = next(c.value for c in at.code if c.value.startswith("<div"))
    assert "Light wear." in html and "W1" not in html
    press(at, "Save condition and specs 💾")
    assert api.updates == [{"condition_notes": "Light wear."}]


def test_ebay_helper_hides_the_copy_blocks_until_fixed(api):
    at = page()
    by_label(at.text_area, "Condition (buyers see this)").input("See www.example.com").run()
    assert any("links to other sites" in e.value for e in at.error)
    assert not any(c.value.startswith("<div") for c in at.code)


def test_picker_filters_by_details(api):
    second = {**api.watch, "watch_id": "b", "caliber": "9011"}
    api.export_watches = lambda: [dict(api.watch), second]
    at = AppTest.from_file(str(REPO / "streamlit_app" / "app.py"), default_timeout=30).run()
    next(m for m in at.multiselect if m.key == "inv__caliber").select("9011").run()
    assert not at.exception, at.exception
    table = next(d.value for d in at.dataframe if "Reference" in d.value.columns)
    assert list(table["ID"]) == ["b"]


def test_ebay_drafts_use_the_same_builder(api, monkeypatch):
    import streamlit as st
    import watch_picker
    monkeypatch.setattr(watch_picker, "watch_picker", lambda *a, **kw: ["a"])
    downloads = []
    monkeypatch.setattr(st, "download_button", lambda label, data, **kw: downloads.append(data.decode()))
    api.watch.update(list_price_usd=450, condition_notes="Light wear.")
    at = page("8_eBay_Drafts.py")
    press(at, "Generate CSV for 1 watch(es)")
    csv, = downloads
    assert "Seiko Brightz SAGZ000 7B24-0BH0" in csv and "450.00" in csv and "Light wear." in csv
    assert "Invoice W1" not in csv
    assert any("What's included left out" in w.value for w in at.warning)
