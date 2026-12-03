"""Private object storage for approved staff replacement artwork.

Uploads are stored outside Render's ephemeral filesystem, never inside the
Git repository or public static assets. Supplier URLs are generated just in
time; never save presigned URLs to the database.
"""
from __future__ import annotations
import hashlib
import io
import os
import uuid
from itsdangerous import BadData, URLSafeTimedSerializer
from .config import settings
from .models import ArtworkFile
from PIL import Image, UnidentifiedImageError
from .providers import ProviderError

MAX_UPLOAD_BYTES = 12 * 1024 * 1024
MAX_PIXELS = 100_000_000

def _storage():
    import boto3
    bucket = os.getenv("ARTWORK_S3_BUCKET", "").strip()
    access = os.getenv("ARTWORK_S3_ACCESS_KEY_ID", "").strip()
    secret = os.getenv("ARTWORK_S3_SECRET_ACCESS_KEY", "").strip()
    endpoint = os.getenv("ARTWORK_S3_ENDPOINT_URL", "").strip()
    region = os.getenv("ARTWORK_S3_REGION", "auto").strip() or "auto"
    if not all((bucket, access, secret, endpoint)) or not endpoint.startswith("https://"):
        raise ProviderError("Artwork storage is not configured: bucket, S3 endpoint and secret keys required.")
    return boto3.client("s3", endpoint_url=endpoint, region_name=region,
                        aws_access_key_id=access, aws_secret_access_key=secret), bucket

def validate_image_bytes(data: bytes) -> tuple[str, str]:
    if not data or len(data) > MAX_UPLOAD_BYTES:
        raise ProviderError("Only non-empty artwork files of at most 12 MB are supported.")
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.format not in ("PNG", "JPEG"):
                raise ProviderError("Upload a PNG or JPEG artwork file.")
            if im.width * im.height > MAX_PIXELS or im.width < 200 or im.height < 200:
                raise ProviderError("Artwork pixel dimensions are unsupported.")
            im.verify()
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            ext = "png" if im.format == "PNG" else "jpg"
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ProviderError("Image is invalid or corrupted.") from exc
    return "image/png" if ext == "png" else "image/jpeg", ext

DB_PREFIX = "database/"
LINK_TTL = 7 * 24 * 60 * 60


def upload_artwork(*, db, order_id: int, item_id: int, area: str, data: bytes):
    mime, ext = validate_image_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    version = uuid.uuid4().hex
    if all(os.getenv(name, "").strip() for name in (
            "ARTWORK_S3_BUCKET", "ARTWORK_S3_ENDPOINT_URL", "ARTWORK_S3_ACCESS_KEY_ID", "ARTWORK_S3_SECRET_ACCESS_KEY")):
        client, bucket = _storage()
        key = f"replacements/{order_id}/{item_id}/{version}/{area}.{ext}"
        client.put_object(Bucket=bucket, Key=key, Body=data, ContentType=mime, Metadata={"sha256": digest})
    else:
        key = f"{DB_PREFIX}{version}.{ext}"
        db.add(ArtworkFile(object_key=key, content=data))
    return {"key": key, "mime": mime, "sha256": digest, "size": len(data)}


def _signer():
    if not settings.secret_key:
        raise ProviderError("The signing key for print file links has not been configured.")
    return URLSafeTimedSerializer(settings.secret_key, salt="warmistry-supplier-artwork-v1")


def verify_delivery(file_id, token):
    try:
        return _signer().loads(token, max_age=LINK_TTL) == file_id
    except BadData:
        return False


def provider_artwork_url(object_key: str) -> str:
    if object_key.startswith(DB_PREFIX):
        file_id = object_key[len(DB_PREFIX):]
        token = _signer().dumps(file_id)
        return f"{settings.public_url}/artwork-files/{file_id}?signature={token}"
    if not object_key.startswith("replacements/") or ".." in object_key:
        raise ProviderError("Invalid private artwork storage key.")
    client, bucket = _storage()
    return client.generate_presigned_url(
        "get_object", Params={"Bucket": bucket, "Key": object_key}, ExpiresIn=604800
    )

def delete_artwork(object_key: str, db):
    if object_key.startswith(DB_PREFIX):
        data = db.get(ArtworkFile, object_key)
        if data:
            db.delete(data)
        return
    client, bucket = _storage()
    client.delete_object(Bucket=bucket, Key=object_key)

def read_artwork(object_key: str, db) -> bytes:
    """Fetch a staff preview through the authenticated app, not a public bucket."""
    if object_key.startswith(DB_PREFIX):
        data = db.get(ArtworkFile, object_key)
        if not data:
            raise ProviderError("The replacement file could not be found.")
        return data.content
    if not object_key.startswith("replacements/") or ".." in object_key:
        raise ProviderError("Invalid private artwork storage key.")
    client, bucket = _storage()
    response = client.get_object(Bucket=bucket, Key=object_key)
    if int(response.get("ContentLength", MAX_UPLOAD_BYTES + 1)) > MAX_UPLOAD_BYTES:
        raise ProviderError("Replacement artwork object is unexpectedly large.")
    return response["Body"].read(MAX_UPLOAD_BYTES + 1)
