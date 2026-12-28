import os
import boto3
from db import get_item, api_response


def handler(event, context):
    watch_id = event["pathParameters"]["id"]
    params = event.get("queryStringParameters") or {}

    watch = get_item(f"W#{watch_id}", "META")
    if not watch:
        return api_response(404, {"error": "Watch not found"})

    filename = params.get("filename", "photo.jpg")
    content_type = params.get("content_type", "image/jpeg")
    bucket = os.environ["PHOTOS_BUCKET"]
    key = f"photos/{watch_id}/{filename}"

    s3 = boto3.client("s3")
    url = s3.generate_presigned_url("put_object", Params={
        "Bucket": bucket,
        "Key": key,
        "ContentType": content_type,
    }, ExpiresIn=3600)

    return api_response(200, {
        "upload_url": url,
        "key": key,
        "expires_in": 3600,
        "usage": f"curl -X PUT -H 'Content-Type: {content_type}' --upload-file <your_file> '{url}'",
    })
