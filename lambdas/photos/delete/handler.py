import os

import boto3

from db import get_item, update_fields, api_response
from models import now_iso
from photos import is_watch_photo_key, list_photo_keys, ordered_keys


def handler(event, context):
    """DELETE /watches/{id}/photos?key=photos/{id}/{filename}

    Deletes one photo from S3 and takes it out of the watch's photo order. If it was the lead
    (thumbnail), the next photo in order becomes the lead.
    """
    watch_id = event["pathParameters"]["id"]
    key = (event.get("queryStringParameters") or {}).get("key", "")

    if not is_watch_photo_key(watch_id, key):
        return api_response(400, {"error": "key must be a photo of this watch"})

    watch = get_item(f"W#{watch_id}", "META")
    if not watch:
        return api_response(404, {"error": "Watch not found"})

    bucket = os.environ["PHOTOS_BUCKET"]
    s3 = boto3.client("s3")
    s3.delete_object(Bucket=bucket, Key=key)

    remaining = [k for k in list_photo_keys(s3, bucket, watch_id) if k != key]
    old_order = watch.get("photo_order") or []
    old_thumb = watch.get("thumbnail_key", "")
    order = ordered_keys(remaining, [k for k in old_order if k != key],
                         "" if old_thumb == key else old_thumb)

    updates = {}
    if key in old_order:
        updates["photo_order"] = [k for k in old_order if k != key]
    if old_thumb == key:
        updates["thumbnail_key"] = order[0] if order else ""
    if updates:
        updates["updated_at"] = now_iso()
        update_fields(f"W#{watch_id}", "META", updates)

    return api_response(200, {
        "watch_id": watch_id,
        "deleted": key,
        "photo_order": order,
        "thumbnail_key": updates.get("thumbnail_key", old_thumb),
    })
