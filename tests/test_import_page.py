"""Import Shipment and New Watch pages, run headlessly against a fake API."""
import pathlib
import sys
import types

import pytest

pytest.importorskip("streamlit")
from streamlit.testing.v1 import AppTest  # noqa: E402

from costs import recalc_landed  # noqa: E402

PAGES = pathlib.Path(__file__).resolve().parents[1] / "streamlit_app" / "pages"


@pytest.fixture
def api(monkeypatch):
    import streamlit as st
    st.cache_data.clear()
    fake = types.ModuleType("api")
    fake.watches = {
        "old1": {"watch_id": "old1", "brand": "Seiko", "collection": "Brightz", "reference": "7B24-0BH0",
                 "auction_price_jpy": 15000, "auction_price_usd": 104.2, "intl_shipping_usd": 10,
                 "notes": "Runs well", "current_status": "on_bench"},
    }
    fake.created, fake.costs = [], []

    def create_watch(data):
        fake.created.append(data)
        return {"watch_id": f"new{len(fake.created)}", "total_landed_cost_usd": recalc_landed(data)}

    fake.create_watch = create_watch
    fake.export_watches = lambda: [dict(w) for w in fake.watches.values()]
    fake.get_watch = lambda wid: dict(fake.watches[wid])
    fake.update_watch = lambda wid, data: fake.watches[wid].update(data)
    fake.add_cost = lambda wid, amount_usd, category, notes: fake.costs.append((wid, amount_usd, category))
    monkeypatch.setitem(sys.modules, "api", fake)
    return fake


def item(**kw):
    return {
        "item_type": "watch", "action": "import", "description_en": "Watch", "description_ja": "",
        "reference": "7B22-0AY0", "brand": "Seiko", "collection": "", "serial": "", "notes": "",
        "record_notes": "Imported from invoice W1.", "auction_price_jpy": 15000,
        "buyee_platform_jpy": 0, "buyee_inspection_jpy": 0, "domestic_shipping_jpy": 0,
        "charged_usd": 0.0, "initial_status": "received", "is_personal": False,
        "part_assign_to": "", "merge_into": "", **kw,
    }


PART = dict(item_type="part", action="part", description_en="Bracelet", reference="", auction_price_jpy=5000)


def review(items, **meta):
    at = AppTest.from_file(str(PAGES / "6_Import_Shipment.py"), default_timeout=30)
    at.session_state["import_parsed"] = {}
    at.session_state["import_items"] = items
    at.session_state["import_meta"] = {
        "invoice_id": "W1", "buyee_service_jpy": 1000, "clearance_jpy": 1200, "intl_shipping_jpy": 6000,
        "customs_duty_jpy": 2500, "other_fees_jpy": 0, "grand_total_jpy": 30700, "fx_rate": 150.0,
        "package_usd": 0.0, **meta,
    }
    at.run()
    assert not at.exception
    return at


def press(at, label):
    next(b for b in at.button if b.label.startswith(label)).click()
    at.run()
    assert not at.exception
    return at


def texts(elements):
    return " | ".join(e.value for e in elements)


def test_new_watch_and_part_are_recorded_to_the_cent(api):
    at = review([item(), item(**PART)])
    assert not at.error and not at.warning
    assert "204.67" in texts(at.markdown)          # 30,700 yen at 150
    at.selectbox(key="partwatch_1").select_index(1).run()
    press(at, "Import now")

    assert len(api.created) == 1
    assert api.created[0]["current_status"] == "received"
    assert api.created[0]["customs_clearance_usd"] == 6.0
    assert api.created[0]["fx_rate_source"] == "estimate"
    (wid, amount, category), = api.costs
    assert (wid, category) == ("old1", "part")
    assert api.watches["old1"]["intl_shipping_usd"] == 20.0     # 10 already there + 10 share
    part_total = amount + 2.0 + 10.0 + api.watches["old1"]["customs_duty_usd"]
    assert round(recalc_landed(api.created[0]) + part_total, 2) == 204.67


def test_part_line_can_become_a_new_watch(api):
    at = review([item(**PART)])
    at.radio(key="action_0").set_value("create new watch").run()
    at.text_input(key="ref_0").set_value("H610-0001").run()
    press(at, "Import now")
    assert [w["reference"] for w in api.created] == ["H610-0001"]
    assert api.costs == []


def test_actual_charge_is_recorded(api):
    at = review([item()], package_usd=190.0, grand_total_jpy=25700)
    press(at, "Import now")
    w = api.created[0]
    assert recalc_landed(w) == 190.0
    assert w["fx_rate_source"] == "actual" and w["auction_charged_usd"] == w["auction_price_usd"]


def test_unusual_rate_and_invoice_mismatch_warn(api):
    at = review([item()], package_usd=19.0)
    assert "unusual rate" in texts(at.warning)
    assert "the invoice says" in texts(at.warning)


def test_merge_shows_changes_and_keeps_notes(api):
    at = review([item(action="merge")])
    at.selectbox(key="mergewatch_0").select_index(1).run()
    assert "intl_shipping_usd" in at.dataframe[0].value["Field"].tolist()
    press(at, "Import now")
    w = api.watches["old1"]
    assert w["auction_price_usd"] == 104.2          # recorded charge kept
    assert w["notes"].startswith("Runs well")
    assert w["customs_clearance_usd"] == 8.0


def test_import_warns_on_duplicate_and_repeat_invoice_without_blocking(api):
    api.watches["old1"]["notes"] = "Imported from invoice W1."
    at = review([item(reference="7B24-0BH0")])
    assert "Possible duplicate" in texts(at.warning)
    assert "already imported" in texts(at.warning)
    press(at, "Import now")
    assert len(api.created) == 1


def test_failed_share_update_says_what_was_written(api):
    def fail(wid, data):
        raise RuntimeError("boom")
    at = review([item(**PART)])
    at.selectbox(key="partwatch_0").select_index(1).run()
    api.update_watch = fail
    press(at, "Import now")
    assert len(api.costs) == 1
    assert "instead of importing again" in texts(at.markdown)


def test_new_watch_page_warns_then_creates(api):
    at = AppTest.from_file(str(PAGES / "3_New_Watch.py"), default_timeout=30).run()
    next(t for t in at.text_input if t.label == "Reference *").set_value("7b24-0bh0")
    next(n for n in at.number_input if n.label == "Auction JPY *").set_value(15000.0)
    press(at, "Create Watch")
    assert api.created == [] and "Nothing has been created yet" in texts(at.warning)
    press(at, "Create anyway")
    assert len(api.created) == 1 and "Watch created" in texts(at.success)


def test_import_waits_until_every_line_has_a_watch(api):
    at = review([item(), item(**PART)])
    button = next(b for b in at.button if b.label.startswith("Import now"))
    assert button.disabled and "line 2" in texts(at.info)
