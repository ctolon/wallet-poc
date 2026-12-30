"""Copies of the audit trail in real servers."""

from __future__ import annotations

import json
import os
from typing import Any

import pytest

from wallet_assistant.adapters.registry import load
from wallet_assistant.config.settings import AuditCopySettings

pytestmark = [pytest.mark.contract, pytest.mark.timeout(180)]

ENTRY = {
    "chain": 2,
    "id": "a",
    "created_at": "2026-01-01T00:00:00+00:00",
    "actor": "ü",
    "action": "x",
    "resource": "r",
    "detail": {"k": "v"},
    "prev_hash": "",
    "hash": "h",
}
ENTRIES: list[dict[str, Any]] = [{**ENTRY, "seq": n, "id": str(n)} for n in (1, 2, 3)]


async def _copy(**settings: Any) -> None:
    sink = load("audit", settings["backend"])(AuditCopySettings(**settings))
    try:
        await sink.write(ENTRIES[:2])
        await sink.write(ENTRIES[1:])  # the second comes twice
    finally:
        await sink.close()


async def test_s3_keeps_them_locked() -> None:
    import boto3
    from botocore.exceptions import ClientError

    from tests.contract.containers import http_service

    keys = {"aws_access_key_id": "access", "aws_secret_access_key": "secret123", "region_name": "us-east-1"}
    env = {"MINIO_ROOT_USER": "access", "MINIO_ROOT_PASSWORD": "secret123"}
    with http_service(
        "pgsty/minio:RELEASE.2026-08-04T00-00-00Z",
        9000,
        "/minio/health/live",
        env=env,
        command="server /data",
        tmpfs=("/data", "size=1g"),
    ) as url:
        s3: Any = boto3.client("s3", endpoint_url=url, **keys)
        s3.create_bucket(Bucket="audit", ObjectLockEnabledForBucket=True)
        await _copy(
            backend="s3",
            endpoint_url=url,
            bucket="audit",
            access_key="access",
            secret_key="secret123",
            retain_days=1,
        )
        found = s3.list_object_versions(Bucket="audit")["Versions"]
        assert sorted(x["Key"] for x in found) == [
            "audit/002/000000000001-000000000002.jsonl",
            "audit/002/000000000002-000000000003.jsonl",
        ]
        body = s3.get_object(Bucket="audit", Key=found[0]["Key"])["Body"].read().decode()
        assert json.loads(body.splitlines()[0])["actor"] == "ü"
        with pytest.raises(ClientError):
            s3.delete_object(Bucket="audit", Key=found[0]["Key"], VersionId=found[0]["VersionId"])


async def test_postgres_needs_only_the_right_to_insert() -> None:
    import re
    from contextlib import nullcontext
    from pathlib import Path

    import psycopg
    from testcontainers.postgres import PostgresContainer

    given = os.environ.get("TEST_POSTGRES_URL")
    with nullcontext(None) if given else PostgresContainer("postgres:18-alpine", driver=None) as server:
        url = given or server.get_connection_url()  # type: ignore[union-attr]
        table = re.search(
            r"CREATE TABLE agentburst_audit .*?;", Path("docs/operations.md").read_text(), re.DOTALL
        )
        assert table
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("DROP TABLE IF EXISTS agentburst_audit")
            c.execute(table[0].encode())
            c.execute("DROP ROLE IF EXISTS audit_writer")
            c.execute("CREATE ROLE audit_writer LOGIN PASSWORD 'w'")
            c.execute("GRANT INSERT ON agentburst_audit TO audit_writer")
            at = c.info
            await _copy(
                backend="postgres", url=f"postgresql://audit_writer:w@{at.host}:{at.port}/{at.dbname}"
            )
            assert c.execute("SELECT seq, detail FROM agentburst_audit ORDER BY seq").fetchall() == [
                (n, {"k": "v"}) for n in (1, 2, 3)
            ]
            c.execute("DROP TABLE agentburst_audit")
            c.execute("DROP ROLE audit_writer")


async def test_kafka_keeps_the_order() -> None:
    from aiokafka import AIOKafkaConsumer
    from aiokafka.admin import AIOKafkaAdminClient, NewTopic

    from tests.contract.containers import kafka

    with kafka() as servers:
        admin = AIOKafkaAdminClient(bootstrap_servers=servers)
        await admin.start()
        await admin.create_topics([NewTopic("wallet-assistant-audit", 3, 1)])
        await admin.close()
        await _copy(backend="kafka", url=servers)
        consumer = AIOKafkaConsumer(
            "wallet-assistant-audit", bootstrap_servers=servers, auto_offset_reset="earliest"
        )
        await consumer.start()
        try:
            found = [json.loads((await consumer.getone()).value or b"") for _ in range(4)]
        finally:
            await consumer.stop()
        assert [x["seq"] for x in found] == [1, 2, 2, 3]
