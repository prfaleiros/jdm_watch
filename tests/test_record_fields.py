"""Record fields and sale costs added in 2026-12 (JDM-02, JDM-06, JDM-09, JDM-10)."""
import importlib.util
import json
import pathlib
import sys
import types

import pytest

from costs import auction_usd, buyee_fees_usd, recalc_landed
from models import watch_field_error, watch_item

ROOT = pathlib.Path(__file__).resolve().parents[1]

NEW_FIELDS = {
    "customs_clearance_usd",
    "caliber", "case_code", "list_price_usd", "box_papers", "case_shape", "bracelet_type",
    "wrist_size_cm", "spare_links", "production_year", "production_month",
    "auction_charged_usd", "fx_rate_effective", "fx_rate_source",
    "ad_rate_pct",
}


# ── Landed cost ───────────────────────────────────────────────────────────────

def test_customs_clearance_joins_landed():
    # One line worth 15,000 of a 20,000 yen package carries 75% of the clearance fee.
    share = 15000 / 20000
    clearance = round(1200 * share / 150, 2)
    assert clearance == 6.0
    watch = {"auction_price_usd": 100, "buyee_fees_usd": 0, "intl_shipping_usd": 30,
             "customs_duty_usd": 12.5}
    assert recalc_landed(watch) == 142.5
    assert recalc_landed({**watch, "customs_clearance_usd": clearance}) == 148.5


def test_actual_charge_replaces_estimated_auction_price():
    # 6,000 yen is $40 at a 150 rate, but the card was charged $45.
    watch = {"auction_price_jpy": 6000, "auction_price_usd": 40, "buyee_fees_usd": 0}
    assert recalc_landed(watch) == 40
    assert recalc_landed({**watch, "auction_charged_usd": 45}) == 45


@pytest.mark.parametrize("unset", [None, "", 0, "abc"])
def test_unset_or_bad_charge_keeps_auction_price(unset):
    assert auction_usd({"auction_price_usd": 100, "auction_charged_usd": unset}) == 100


def test_estimated_buyee_fees_use_the_charged_rate():
    watch = {"auction_price_jpy": 15000, "auction_price_usd": 100, "auction_charged_usd": 120,
             "buyee_platform_jpy": 500, "buyee_inspection_jpy": 500}
    assert buyee_fees_usd(watch) == 8.0


def test_old_records_are_unchanged():
    watch = {"auction_price_usd": 100, "customs_duty_usd": 15, "intl_shipping_usd": 30,
             "buyee_fees_usd": 15.5}   # clearance still inside buyee_fees_usd
    assert recalc_landed(watch) == 160.5


@pytest.mark.parametrize("bad", ["abc", "", None, [], {}])
def test_bad_values_never_raise(bad):
    assert recalc_landed({"auction_price_usd": 10, "buyee_fees_usd": 0,
                          "customs_clearance_usd": bad, "auction_charged_usd": bad}) == 10


# ── Record shape and validation ───────────────────────────────────────────────

def test_new_fields_start_empty_and_are_kept():
    assert all(watch_item({})[f] in (None, "") for f in NEW_FIELDS)
    item = watch_item({"caliber": "7B22", "box_papers": "full_set", "spare_links": 0})
    assert (item["caliber"], item["box_papers"], item["spare_links"]) == ("7B22", "full_set", 0)


@pytest.mark.parametrize("data", [
    {}, {"box_papers": "none"}, {"box_papers": ""}, {"box_papers": None},
    {"fx_rate_source": "actual"}, {"production_month": 12}, {"production_month": None},
])
def test_valid_field_values(data):
    assert watch_field_error(data) is None


@pytest.mark.parametrize("data", [
    {"box_papers": "full set"}, {"box_papers": ["box"]}, {"fx_rate_source": "guess"},
    {"production_month": 13}, {"production_month": 0}, {"production_month": "May"},
])
def test_invalid_field_values(data):
    assert next(iter(data)) in watch_field_error(data)


# ── Handlers, with a fake DynamoDB ────────────────────────────────────────────

@pytest.fixture
def backend(monkeypatch):
    state = {"watch": {}, "items": [], "updates": {}}
    db = types.ModuleType("db")
    db.get_item = lambda pk, sk: state["watch"]
    db.put_item = state["items"].append
    db.query_pk = lambda pk, prefix=None: [i for i in state["items"] if i["SK"].startswith(prefix)]
    db.update_fields = lambda pk, sk, fields: state["updates"].update(fields)
    db.api_response = lambda code, body: {"statusCode": code, "body": json.dumps(body)}
    monkeypatch.setitem(sys.modules, "db", db)
    config = types.ModuleType("config")
    config.load_config = lambda: {"labor_rate": "1", "shipping_to_buyer": "6.00"}
    monkeypatch.setitem(sys.modules, "config", config)
    return state


def call(path, body):
    spec = importlib.util.spec_from_file_location(
        f"h_{path.replace('/', '_')}", ROOT / "lambdas" / path / "handler.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    resp = mod.handler({"pathParameters": {"id": "abc123"}, "body": json.dumps(body)}, None)
    return resp["statusCode"], json.loads(resp["body"])


def test_update_accepts_every_new_field(backend):
    backend["watch"] = {"auction_price_usd": 100, "buyee_fees_usd": 0}
    body = {f: 1 for f in NEW_FIELDS} | {"box_papers": "box", "fx_rate_source": "actual",
                                         "customs_clearance_usd": 8, "auction_charged_usd": 110}
    status, _ = call("watches/update", body)
    assert status == 200
    assert NEW_FIELDS <= set(backend["updates"])
    assert backend["updates"]["total_landed_cost_usd"] == 118


def test_update_and_create_reject_invalid_values(backend):
    backend["watch"] = {"auction_price_usd": 100}
    assert call("watches/update", {"box_papers": "maybe"})[0] == 400
    assert call("watches/create", {"box_papers": "maybe"})[0] == 400
    assert backend["updates"] == {} and backend["items"] == []


SALE = {"sale_price_usd": 400, "platform_fees_usd": 65.2}
OWNED = {"current_status": "listed", "auction_price_usd": 200, "buyee_fees_usd": 0}


def test_sale_with_ads_and_insured_shipping(backend):
    backend["watch"] = OWNED
    assert call("sales/close", SALE)[1]["net_profit_usd"] == 128.8

    _, body = call("sales/close", {**SALE, "ad_rate_pct": 8, "shipping_cost_usd": 20})
    assert body["ad_spend_usd"] == 32.0
    assert body["net_profit_usd"] == 82.8
    assert backend["updates"]["ad_rate_pct"] == 8
    ads = [i for i in backend["items"] if i.get("category") == "advertising"]
    assert [a["amount_usd"] for a in ads] == [32.0]


def test_entered_ad_spend_wins_over_rate(backend):
    backend["watch"] = OWNED
    _, body = call("sales/close", {**SALE, "ad_rate_pct": 8, "ad_spend_usd": 0})
    assert body["ad_spend_usd"] == 0      # sold organically: no ad fee charged
    assert body["net_profit_usd"] == 128.8


def test_extra_sale_cost_reduces_profit_not_cost_basis(backend):
    backend["watch"] = OWNED
    _, body = call("sales/close", {**SALE, "extra_cost_usd": 12.5, "extra_cost_notes": "Gift strap"})
    assert body["net_profit_usd"] == 116.3
    assert body["total_cost_basis_usd"] == 200
    extra = [i for i in backend["items"] if i["SK"].startswith("ADDCOST#")]
    assert [(e["amount_usd"], e["category"], e["notes"]) for e in extra] == [(12.5, "other", "Gift strap")]


def test_current_sale_form_payload_is_unchanged(backend):
    backend["watch"] = OWNED
    _, body = call("sales/close", {**SALE, "shipping_cost_usd": 6, "ad_spend_usd": 10, "ad_notes": "promo"})
    assert body["net_profit_usd"] == 118.8
    assert "ad_rate_pct" not in backend["updates"]


@pytest.mark.parametrize("bad", [{"ad_rate_pct": "abc"}, {"extra_cost_usd": -5}, {"ad_rate_pct": 101}])
def test_bad_sale_input_is_refused_before_any_write(backend, bad):
    backend["watch"] = OWNED
    assert call("sales/close", {**SALE, **bad})[0] == 400
    assert backend["items"] == [] and backend["updates"] == {}
