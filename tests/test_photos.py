import importlib.util
import json
import pathlib
import sys
import types

import pytest

from photos import is_valid_filename, is_watch_photo_key, ordered_keys

ROOT = pathlib.Path(__file__).resolve().parents[1]
P = "photos/abc123/"


# ── Ordering ──────────────────────────────────────────────────────────────────

def test_saved_order_first_then_new_uploads_by_name():
    existing = [P + "01_dial.jpg", P + "02_caseback.jpg", P + "03_crown.jpg", P + "05_bracelet.jpg"]
    order = [P + "03_crown.jpg", P + "01_dial.jpg"]
    assert ordered_keys(existing, order) == [
        P + "03_crown.jpg", P + "01_dial.jpg", P + "02_caseback.jpg", P + "05_bracelet.jpg",
    ]


def test_without_saved_order_current_thumbnail_leads():
    existing = [P + "01_dial.jpg", P + "02_caseback.jpg", P + "04_side.jpg"]
    assert ordered_keys(existing, None, P + "04_side.jpg")[0] == P + "04_side.jpg"


def test_saved_order_wins_over_thumbnail():
    existing = [P + "01_dial.jpg", P + "04_side.jpg"]
    assert ordered_keys(existing, [P + "01_dial.jpg"], P + "04_side.jpg")[0] == P + "01_dial.jpg"


def test_deleted_and_duplicate_keys_are_dropped():
    existing = [P + "01_dial.jpg", P + "01_dial.jpg"]
    assert ordered_keys(existing, [P + "gone.jpg", P + "01_dial.jpg", P + "01_dial.jpg"]) == [P + "01_dial.jpg"]


# ── Key validation ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["01_dial.jpg", "custom shot.png", "07_box_papers.heic"])
def test_valid_filenames(name):
    assert is_valid_filename(name)
    assert is_watch_photo_key("abc123", P + name)


@pytest.mark.parametrize("key", [
    "photos/other/01_dial.jpg",          # another watch
    "photos/abc123/",                    # folder only
    "photos/abc123/sub/01_dial.jpg",     # nested
    "photos/abc123/../x/01.jpg",         # parent reference
    "config.json",
    None, 5, "",
])
def test_rejected_keys(key):
    assert not is_watch_photo_key("abc123", key)


# ── Handlers, with fake S3 and DynamoDB ───────────────────────────────────────

class FakeS3:
    def __init__(self, keys):
        self.keys = set(keys)
        self.deleted = []

    def delete_object(self, Bucket, Key):
        self.deleted.append(Key)
        self.keys.discard(Key)

    def get_paginator(self, name):
        s3 = self

        class Pager:
            def paginate(self, Bucket, Prefix):
                yield {"Contents": [{"Key": k} for k in sorted(s3.keys) if k.startswith(Prefix)]}
        return Pager()


@pytest.fixture
def fake_backend(monkeypatch):
    state = {"watch": None, "updates": []}
    db = types.ModuleType("db")
    db.get_item = lambda pk, sk: state["watch"]
    db.update_fields = lambda pk, sk, fields: state["updates"].append(fields)
    db.api_response = lambda code, body: {"statusCode": code, "body": json.dumps(body)}
    monkeypatch.setitem(sys.modules, "db", db)
    config = types.ModuleType("config")
    config.load_config = lambda: {"labor_rate": "1"}
    monkeypatch.setitem(sys.modules, "config", config)
    monkeypatch.setenv("PHOTOS_BUCKET", "bucket")
    return state


def load_handler(path):
    spec = importlib.util.spec_from_file_location(f"h_{path.replace('/', '_')}", ROOT / "lambdas" / path / "handler.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def delete_event(key):
    return {"pathParameters": {"id": "abc123"}, "queryStringParameters": {"key": key}}


def test_delete_lead_promotes_next_photo(fake_backend, monkeypatch):
    s3 = FakeS3([P + "01_dial.jpg", P + "02_caseback.jpg", P + "03_crown.jpg"])
    monkeypatch.setattr("boto3.client", lambda name: s3)
    fake_backend["watch"] = {"photo_order": [P + "03_crown.jpg", P + "01_dial.jpg"],
                             "thumbnail_key": P + "03_crown.jpg"}
    resp = load_handler("photos/delete").handler(delete_event(P + "03_crown.jpg"), None)
    body = json.loads(resp["body"])
    assert resp["statusCode"] == 200
    assert s3.deleted == [P + "03_crown.jpg"]
    assert fake_backend["updates"][0]["photo_order"] == [P + "01_dial.jpg"]
    assert fake_backend["updates"][0]["thumbnail_key"] == P + "01_dial.jpg"
    assert body["photo_order"] == [P + "01_dial.jpg", P + "02_caseback.jpg"]


def test_delete_last_photo_clears_thumbnail(fake_backend, monkeypatch):
    s3 = FakeS3([P + "01_dial.jpg"])
    monkeypatch.setattr("boto3.client", lambda name: s3)
    fake_backend["watch"] = {"thumbnail_key": P + "01_dial.jpg"}
    load_handler("photos/delete").handler(delete_event(P + "01_dial.jpg"), None)
    assert fake_backend["updates"][0]["thumbnail_key"] == ""


def test_delete_non_lead_leaves_thumbnail_alone(fake_backend, monkeypatch):
    s3 = FakeS3([P + "01_dial.jpg", P + "02_caseback.jpg"])
    monkeypatch.setattr("boto3.client", lambda name: s3)
    fake_backend["watch"] = {"thumbnail_key": P + "01_dial.jpg"}
    load_handler("photos/delete").handler(delete_event(P + "02_caseback.jpg"), None)
    assert fake_backend["updates"] == []          # nothing on the record pointed at it
    assert s3.deleted == [P + "02_caseback.jpg"]


@pytest.mark.parametrize("key", ["photos/other/01.jpg", "photos/abc123/../../config.json", ""])
def test_delete_refuses_other_keys(fake_backend, monkeypatch, key):
    s3 = FakeS3([])
    monkeypatch.setattr("boto3.client", lambda name: s3)
    fake_backend["watch"] = {}
    resp = load_handler("photos/delete").handler(delete_event(key), None)
    assert resp["statusCode"] == 400
    assert s3.deleted == []


@pytest.mark.parametrize("body,ok", [
    ({"photo_order": [P + "01_dial.jpg", P + "02_caseback.jpg"]}, True),
    ({"photo_order": [], "thumbnail_key": ""}, True),
    ({"photo_order": "01_dial.jpg"}, False),
    ({"photo_order": [P + "01_dial.jpg", P + "01_dial.jpg"]}, False),
    ({"photo_order": ["photos/other/01_dial.jpg"]}, False),
    ({"thumbnail_key": "photos/other/01_dial.jpg"}, False),
])
def test_update_validates_photo_fields(fake_backend, body, ok):
    fake_backend["watch"] = {"watch_id": "abc123"}
    event = {"pathParameters": {"id": "abc123"}, "body": json.dumps(body)}
    resp = load_handler("watches/update").handler(event, None)
    assert (resp["statusCode"] == 200) is ok
    assert bool(fake_backend["updates"]) is ok


@pytest.mark.parametrize("filename,ctype,code", [
    ("01_dial.jpg", "image/jpeg", 200),
    ("01_dial.png", "image/png", 200),
    ("../evil.jpg", "image/jpeg", 400),
    ("01_dial.jpg", "text/html", 400),
])
def test_presign_validates_input(fake_backend, monkeypatch, filename, ctype, code):
    class S3:
        def generate_presigned_url(self, op, Params, ExpiresIn):
            return f"https://example.invalid/{Params['Key']}"
    monkeypatch.setattr("boto3.client", lambda name: S3())
    fake_backend["watch"] = {"watch_id": "abc123"}
    event = {"pathParameters": {"id": "abc123"},
             "queryStringParameters": {"filename": filename, "content_type": ctype}}
    resp = load_handler("photos/presign").handler(event, None)
    assert resp["statusCode"] == code


def test_listing_report_returns_photos_in_saved_order(fake_backend, monkeypatch):
    s3 = FakeS3([P + "01_dial.jpg", P + "02_caseback.jpg", P + "03_crown.jpg"])
    s3.generate_presigned_url = lambda op, Params, ExpiresIn: "https://example.invalid/" + Params["Key"]
    monkeypatch.setattr("boto3.client", lambda name: s3)
    fake_backend["watch"] = {"watch_id": "abc123", "brand": "Seiko", "total_cost_basis_usd": 100,
                             "photo_order": [P + "02_caseback.jpg"], "thumbnail_key": P + "02_caseback.jpg"}
    resp = load_handler("reports/listing").handler({"pathParameters": {"id": "abc123"}}, None)
    keys = [p["key"] for p in json.loads(resp["body"])["photos"]]
    assert keys == [P + "02_caseback.jpg", P + "01_dial.jpg", P + "03_crown.jpg"]
