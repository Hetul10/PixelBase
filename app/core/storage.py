import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.config import settings

_seed_attempted = False


def client():
    return boto3.client(
        "s3",
        endpoint_url=settings.minio_endpoint,
        aws_access_key_id=settings.minio_access_key,
        aws_secret_access_key=settings.minio_secret_key,
        region_name="us-east-1",
        config=Config(connect_timeout=1, read_timeout=1, retries={"max_attempts": 0}),
    )


def ensure_bucket(storage) -> None:
    try:
        storage.head_bucket(Bucket=settings.minio_bucket)
    except ClientError:
        storage.create_bucket(Bucket=settings.minio_bucket)


def upload_object(key: str, contents: bytes, content_type: str) -> None:
    storage = client()
    ensure_bucket(storage)
    storage.put_object(Bucket=settings.minio_bucket, Key=key, Body=contents, ContentType=content_type)


def delete_object(key: str) -> None:
    client().delete_object(Bucket=settings.minio_bucket, Key=key)


def copy_object(source_key: str, destination_key: str) -> None:
    storage = client()
    ensure_bucket(storage)
    storage.copy_object(
        Bucket=settings.minio_bucket,
        CopySource={"Bucket": settings.minio_bucket, "Key": source_key},
        Key=destination_key,
    )


def read_object(key: str):
    return client().get_object(Bucket=settings.minio_bucket, Key=key)


def seed_default_avatars() -> None:
    global _seed_attempted
    if _seed_attempted:
        return
    _seed_attempted = True
    storage = client()
    ensure_bucket(storage)
    assets = __import__("pathlib").Path(__file__).resolve().parents[1] / "assets" / "default_avatars"
    for asset in assets.glob("*.svg"):
        key = f"defaults/{asset.name}"
        try:
            storage.head_object(Bucket=settings.minio_bucket, Key=key)
        except ClientError:
            storage.put_object(
                Bucket=settings.minio_bucket,
                Key=key,
                Body=asset.read_bytes(),
                ContentType="image/svg+xml",
            )
