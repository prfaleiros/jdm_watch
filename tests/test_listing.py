"""eBay listing builder: the approved sample, and nothing printed that isn't recorded."""
import pytest

import listing
import record_fields

# The approved NB1051-56W sample, as record fields.
SAMPLE = {
    "brand": "Citizen", "collection": "Collection", "reference": "NB1051-56W", "jdm_model": "NB1051-56W",
    "caliber": "9011", "movement_type": "Automatic", "jewel_count": 24, "power_reserve": "42h",
    "diameter_mm": 38, "thickness_mm": 10.5, "lug_width_mm": 19, "case_material": "Stainless Steel",
    "bracelet_material": "Stainless Steel", "bracelet_type": "Bracelet", "crystal_type": "Sapphire",
    "color": "Emerald Green Sunburst", "water_resistance": "100m", "box_papers": "full_set",
    "serial": "SERIAL1", "notes": "Imported from invoice W1", "total_cost_basis_usd": 123.45,
}
TEXT = dict(hero="The dial is the reason this watch exists.", condition="Light hairlines on the clasp.",
            extra="Beat rate: 28,800 vph\nOrigin: Made in Japan")


def test_approved_sample():
    out = listing.build(SAMPLE, **TEXT)
    html = out["html"]
    assert out["warnings"] == [] and out["errors"] == []
    assert listing.accent_for(SAMPLE["color"]) == "#0f3d2e"
    for text in ("NB1051-56W — Emerald Green Sunburst", "Caliber 9011 · 38mm", "Japan Domestic Market",
                 "Specifications", "Condition", "What&#x27;s included", "Shipping &amp; returns",
                 "28,800 vph", "Made in Japan", "Watch, box and papers.", "I source JDM watches"):
        assert text in html
    order = [html.index(t) for t in ("The dial is", ">Specifications<", ">Condition<", "I source JDM")]
    assert order == sorted(order)


def test_sample_title_fits_ebays_limit():
    title = listing.build_title(SAMPLE)
    assert title == "Citizen Collection NB1051-56W Cal.9011 Emerald Green Sunburst 38mm Sapphire JDM"
    assert len(title) <= listing.TITLE_MAX and listing.title_errors(title) == []


def test_private_fields_never_appear():
    html = listing.build(SAMPLE, **TEXT)["html"]
    for secret in ("SERIAL1", "W1", "123.45"):
        assert secret not in html


def test_missing_data_drops_the_section_and_warns():
    out = listing.build({"brand": "Seiko", "reference": "R1"}, shipping="", seller="")
    assert len(out["warnings"]) == len(listing.SECTIONS)
    assert "<h3" not in out["html"] and "None" not in out["html"] and "<table" not in out["html"]


def test_unticked_sections_are_left_out_without_a_warning():
    out = listing.build({"brand": "Seiko"}, sections=("shipping",))
    assert out["warnings"] == [] and "Condition" not in out["html"]


def test_typed_text_cant_inject_html():
    html = listing.build(SAMPLE, hero="<script>alert(1)</script>", condition="a < b")["html"]
    assert "<script" not in html and "a &lt; b" in html


@pytest.mark.parametrize("text", ["see www.example.com", "https://x.y", "mail me@example.com", "call 555-123-4567"])
def test_links_and_contact_details_are_errors(text):
    assert listing.build(SAMPLE, condition=text)["errors"]
    assert listing.title_errors(text)


def test_references_and_specs_arent_mistaken_for_contact_details():
    assert listing.build({**SAMPLE, "reference": "7B24-0BH0"}, hero="Runs at 28,800 vph, 10.5 mm thick.")["errors"] == []


def test_title_keeps_what_buyers_search_for():
    long = {**SAMPLE, "color": "Blue banded agate oval with black surround and gold-tone baton indices",
            "solar": True, "radio_sync": True, "case_material": "Titanium", "jdm_model": "SAGZ000"}
    title = listing.build_title(long)
    assert len(title) <= 80
    assert all(w in title.split() for w in ("Citizen", "SAGZ000", "NB1051-56W", "Titanium", "Solar", "Radio", "JDM"))
    assert listing.title_errors("x" * 81) == ["The title is 1 character(s) too long."]


def test_extra_lines_need_a_label():
    out = listing.build(SAMPLE, **{**TEXT, "extra": "Beat rate: 28,800 vph\nhacking seconds"})
    assert out["warnings"] == ["Extra spec ignored, write it as Label: value — hacking seconds"]


@pytest.mark.parametrize("value,papers,box", [("none", "No", "No"), ("box", "No", "Yes"), ("full_set", "Yes", "Yes")])
def test_item_specifics_box_and_papers(value, papers, box):
    s = listing.item_specifics({**SAMPLE, "box_papers": value})
    assert (s["With Papers"], s["With Original Box/Packaging"]) == (papers, box)
    assert "With Papers" not in listing.item_specifics({**SAMPLE, "box_papers": ""})


def test_spare_links_only_with_box_papers_known():
    assert listing.included({"box_papers": "none", "spare_links": 2}) == "Watch only. No box or papers.\n2 spare links."
    assert listing.included({"spare_links": 2}) == ""


# ── Which edits get saved ─────────────────────────────────────────────────────

def test_changes_only_reports_real_edits():
    watch = {"color": "Blue", "diameter_mm": 38, "buyee_platform_jpy": 0, "spare_links": None, "solar": False}
    same = {"color": "Blue", "diameter_mm": 38.0, "buyee_platform_jpy": 0.0, "spare_links": None,
            "solar": False, "caliber": "", "thickness_mm": None}
    assert record_fields.changes(same, watch) == {}
    assert record_fields.changes({"color": "", "diameter_mm": None, "spare_links": 0}, watch) == {
        "color": "", "diameter_mm": None, "spare_links": 0}


def test_production():
    assert record_fields.production({"production_year": 2019, "production_month": 5}) == "May 2019"
    assert record_fields.production({"production_year": 2019}) == "2019"
    assert record_fields.production({"production_month": 5}) == ""
