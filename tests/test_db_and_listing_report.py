"""Clearing fields, reading past DynamoDB's 1 MB page, and what the listing text may contain."""
import importlib.util
import json
import pathlib
import sys
import types

import pytest

pytest.importorskip("boto3")
ROOT = pathlib.Path(__file__).resolve().parents[1]
SHARED = ROOT / "lambdas" / "shared" / "python"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Table:
    def __init__(self, pages=()):
        self.pages, self.calls = list(pages), []

    def update_item(self, **kw):
        self.calls.append(kw)

    def scan(self, **kw):
        self.calls.append(kw)
        return self.pages[len(self.calls) - 1]

    query = scan


@pytest.fixture
def db():
    return load("real_db", SHARED / "db.py")


def test_none_removes_a_field(db):
    db._table = Table()
    db.update_fields("W#1", "META", {"color": "Blue", "diameter_mm": None})
    call, = db._table.calls
    assert call["UpdateExpression"] == "SET #f0 = :v0 REMOVE #r0"
    assert call["ExpressionAttributeNames"] == {"#f0": "color", "#r0": "diameter_mm"}
    assert call["ExpressionAttributeValues"] == {":v0": "Blue"}


def test_only_removals_send_no_values(db):
    db._table = Table()
    db.update_fields("W#1", "META", {"diameter_mm": None})
    assert db._table.calls[0]["UpdateExpression"] == "REMOVE #r0"
    assert "ExpressionAttributeValues" not in db._table.calls[0]


def test_reads_follow_every_page(db):
    db._table = Table([{"Items": [{"n": 1}], "LastEvaluatedKey": {"PK": "a"}}, {"Items": [{"n": 2}]}])
    assert db.query_pk("W#1") == [{"n": 1}, {"n": 2}]
    assert db._table.calls[1]["ExclusiveStartKey"] == {"PK": "a"}


def test_clearing_the_sale_price_clears_the_profit(monkeypatch):
    saved = {}
    fake = types.ModuleType("db")
    fake.get_item = lambda *a: {"auction_price_usd": 10, "sale_price_usd": 50, "net_profit_usd": 40}
    fake.update_fields = lambda pk, sk, fields: saved.update(fields)
    fake.api_response = lambda code, body: {"statusCode": code}
    monkeypatch.setitem(sys.modules, "db", fake)
    config = types.ModuleType("config")
    config.load_config = lambda: {}
    monkeypatch.setitem(sys.modules, "config", config)
    handler = load("h_update", ROOT / "lambdas/watches/update/handler.py").handler
    event = {"pathParameters": {"id": "1"}, "body": json.dumps({"sale_price_usd": None})}
    assert handler(event, None)["statusCode"] == 200
    assert saved["sale_price_usd"] is None and saved["net_profit_usd"] is None


@pytest.fixture
def report(monkeypatch):
    def run(**watch):
        fake = types.ModuleType("db")
        fake.get_item = lambda *a: {"brand": "Seiko", "reference": "R1", **watch}
        fake.api_response = lambda code, body: body
        monkeypatch.setitem(sys.modules, "db", fake)
        config = types.ModuleType("config")
        config.load_config = lambda: {}
        monkeypatch.setitem(sys.modules, "config", config)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        monkeypatch.delenv("PHOTOS_BUCKET", raising=False)
        return load("h_report", ROOT / "lambdas/reports/listing/handler.py").handler(
            {"pathParameters": {"id": "1"}}, None)["description"]
    return run


def test_private_notes_stay_out_of_the_listing_text(report):
    text = report(notes="Imported from invoice W123. Paid 9,000 JPY", condition_notes="Light wear on clasp.")
    assert "W123" not in text and "9,000" not in text
    assert "Pre-owned. Light wear on clasp." in text


@pytest.mark.parametrize("value,expected", [
    ("none", "no box or papers"), ("box", "Watch and box (no papers)"),
    ("full_set", "Watch, box and papers"), ("", "• Watch\n"), (None, "• Watch\n")])
def test_included_follows_box_papers(report, value, expected):
    assert expected in report(box_papers=value)
