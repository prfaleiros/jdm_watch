"""Photo keys and ordering for a watch.

Photos live in the photos bucket under `photos/{watch_id}/{filename}`. The watch record's
`photo_order` (a list of keys) holds the order Paulo chose; the first photo is the lead, which
is also the inventory thumbnail and the first photo in eBay exports. Keys that exist in S3 but
aren't in `photo_order` (new uploads, or records from before ordering existed) follow the
ordered ones by filename, which keeps the 01_dial, 02_caseback... slot order.
"""

MAX_FILENAME_LEN = 120


def photo_prefix(watch_id: str) -> str:
    return f"photos/{watch_id}/"


def is_valid_filename(filename) -> bool:
    """A bare file name: no folders, no parent references, no control characters."""
    if not isinstance(filename, str) or not filename or len(filename) > MAX_FILENAME_LEN:
        return False
    if "/" in filename or "\\" in filename or filename in (".", "..") or ".." in filename:
        return False
    return all(ch.isprintable() for ch in filename)


def is_watch_photo_key(watch_id: str, key) -> bool:
    """True only for a key directly inside this watch's photo folder."""
    prefix = photo_prefix(watch_id)
    return isinstance(key, str) and key.startswith(prefix) and is_valid_filename(key[len(prefix):])


def ordered_keys(existing, photo_order=None, thumbnail_key: str = "") -> list:
    """Existing keys in display order: the saved order first, then the rest by filename.

    Before any order was saved, the current thumbnail leads, so existing records keep the
    photo they already show in the inventory.
    """
    existing = list(dict.fromkeys(existing))
    present = set(existing)
    ordered = [k for k in dict.fromkeys(photo_order or []) if k in present]
    rest = sorted(k for k in existing if k not in set(ordered))
    if not ordered and thumbnail_key in rest:
        rest.remove(thumbnail_key)
        rest.insert(0, thumbnail_key)
    return ordered + rest


def list_photo_keys(s3, bucket: str, watch_id: str) -> list:
    """All photo keys for a watch, across pages."""
    keys = []
    paginator = s3.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=photo_prefix(watch_id)):
        keys += [o["Key"] for o in page.get("Contents", []) if is_watch_photo_key(watch_id, o["Key"])]
    return keys
