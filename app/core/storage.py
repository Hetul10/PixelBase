import boto3
from botocore.exceptions import ClientError

from app.core.config import settings


def client():
    return boto3.client(
        "s3",
        endpoint_url=settings.minio_endpoint,
        aws_access_key_id=settings.minio_access_key,
        aws_secret_access_key=settings.minio_secret_key,
        region_name="us-east-1",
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


def read_object(key: str):
    return client().get_object(Bucket=settings.minio_bucket, Key=key)
