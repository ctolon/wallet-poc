from __future__ import annotations

import asyncio
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from wallet_assistant.config.settings import StorageSettings
from wallet_assistant.domain.errors import NotFound


class S3Storage:
    """AWS S3, MinIO, Ceph RGW or any other S3 API. Without keys boto3 finds them itself, such as an IAM role."""

    def __init__(self, settings: StorageSettings) -> None:
        self._s = settings

    async def start(self) -> None:
        s = self._s
        config = Config(
            # Path-style addressing needs no wildcard DNS. Newer botocore adds checksums older Ceph releases reject.
            s3={"addressing_style": "path"} if s.endpoint_url else {},
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            connect_timeout=5,
            read_timeout=s.timeout,
            retries={"max_attempts": 3, "mode": "standard"},
            max_pool_connections=32,
        )
        self._client: Any = boto3.client(
            "s3",
            endpoint_url=s.endpoint_url or None,
            region_name=s.region,
            aws_access_key_id=s.access_key.get_secret_value() if s.access_key else None,
            aws_secret_access_key=s.secret_key.get_secret_value() if s.secret_key else None,
            config=config,
        )
        try:
            await asyncio.to_thread(self._client.head_bucket, Bucket=s.bucket)
        except ClientError as e:
            if e.response["Error"]["Code"] not in ("404", "NoSuchBucket"):
                raise
            # AWS wants the region here, except for the one that is its default.
            place = {} if s.region == "us-east-1" else {"LocationConstraint": s.region}
            more = {"CreateBucketConfiguration": place} if place else {}
            await asyncio.to_thread(self._client.create_bucket, Bucket=s.bucket, **more)

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(
            self._client.put_object, Bucket=self._s.bucket, Key=key, Body=data, ContentType=content_type
        )

    async def get(self, key: str) -> bytes:
        try:
            return await asyncio.to_thread(self._read, key)
        except ClientError as e:
            if e.response["Error"]["Code"] in ("404", "NoSuchKey"):
                raise NotFound("object not found") from None
            raise

    def _read(self, key: str) -> bytes:
        with self._client.get_object(Bucket=self._s.bucket, Key=key)["Body"] as body:
            return body.read()

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._client.delete_object, Bucket=self._s.bucket, Key=key)

    async def ping(self) -> None:
        await asyncio.to_thread(self._client.head_bucket, Bucket=self._s.bucket)

    async def close(self) -> None:
        await asyncio.to_thread(self._client.close)
