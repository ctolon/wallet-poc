from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from botocore.config import Config

from wallet_assistant.config.settings import AuditCopySettings


class S3Audit:
    """One object for each batch, with a line of JSON for each entry. Its name says the chain and the first and last number."""

    def __init__(self, settings: AuditCopySettings) -> None:
        s = self._s = settings
        config: dict[str, Any] = {
            "s3": {"addressing_style": "path"} if s.endpoint_url else {},
            "connect_timeout": 5,
            "read_timeout": 60,
        }
        if not s.retain_days:  # Object Lock needs a checksum, and older Ceph releases reject one
            config |= {
                "request_checksum_calculation": "when_required",
                "response_checksum_validation": "when_required",
            }
        self._client: Any = boto3.client(
            "s3",
            endpoint_url=s.endpoint_url or None,
            region_name=s.region,
            aws_access_key_id=s.access_key.get_secret_value() if s.access_key else None,
            aws_secret_access_key=s.secret_key.get_secret_value() if s.secret_key else None,
            config=Config(**config),
        )

    async def write(self, entries: list[dict[str, Any]]) -> None:
        first, last = entries[0], entries[-1]
        lock: dict[str, Any] = {}
        if self._s.retain_days:
            lock = {
                "ObjectLockMode": "COMPLIANCE",
                "ObjectLockRetainUntilDate": datetime.now(UTC) + timedelta(days=self._s.retain_days),
            }
        await asyncio.to_thread(
            self._client.put_object,
            Bucket=self._s.bucket,
            Key=f"{self._s.prefix}/{first['chain']:03}/{first['seq']:012}-{last['seq']:012}.jsonl",
            Body="".join(json.dumps(x, ensure_ascii=False) + "\n" for x in entries).encode(),
            ContentType="application/x-ndjson",
            **lock,
        )

    async def close(self) -> None:
        await asyncio.to_thread(self._client.close)
