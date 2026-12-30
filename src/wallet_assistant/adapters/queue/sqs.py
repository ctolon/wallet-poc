from __future__ import annotations

import asyncio
import logging
from typing import Any

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from wallet_assistant.adapters.queue.codec import decode, encode
from wallet_assistant.application.ports import Job, JobHandler
from wallet_assistant.config.settings import QueueSettings

log = logging.getLogger(__name__)


class SqsQueue:
    """Amazon SQS standard queue. Credentials come from the usual AWS places: environment, profile or role."""

    hidden_for = 30

    def __init__(self, settings: QueueSettings) -> None:
        self._s = settings

    async def start(self) -> None:
        url = self._s.url.get_secret_value()
        self._client: Any = boto3.client(
            "sqs", region_name=self._s.region, endpoint_url=url if url.startswith("http") else None
        )
        self._queue = await self._ensure(self._s.topic)
        self._dead = await self._ensure(f"{self._s.topic}-dead")

    async def _ensure(self, name: str) -> str:
        try:
            return (await asyncio.to_thread(self._client.get_queue_url, QueueName=name))["QueueUrl"]
        except self._client.exceptions.QueueDoesNotExist:
            attributes = {"MessageRetentionPeriod": str(14 * 86400)}
            made = await asyncio.to_thread(self._client.create_queue, QueueName=name, Attributes=attributes)
            return made["QueueUrl"]

    async def _send(self, queue: str, body: str) -> None:
        await asyncio.to_thread(self._client.send_message, QueueUrl=queue, MessageBody=body)

    async def publish(self, job: Job) -> None:
        await self._send(self._queue, encode(job).decode())

    async def consume(self, handler: JobHandler) -> None:
        while True:
            try:
                reply = await asyncio.to_thread(
                    self._client.receive_message, QueueUrl=self._queue, WaitTimeSeconds=5, MaxNumberOfMessages=1,
                    VisibilityTimeout=self.hidden_for, MessageSystemAttributeNames=["ApproximateReceiveCount"],
                )  # fmt: skip
                for message in reply.get("Messages", []):
                    await self._handle(message, handler)
            except (BotoCoreError, ClientError) as e:
                log.warning("cannot read the queue", extra={"reason": str(e)[:200]})
                await asyncio.sleep(1)

    async def _handle(self, message: dict[str, Any], handler: JobHandler) -> None:
        at = {"QueueUrl": self._queue, "ReceiptHandle": message["ReceiptHandle"]}
        try:
            await handler(decode(message["Body"]))
        except Exception:
            delivery = int(message["Attributes"]["ApproximateReceiveCount"])
            if delivery < self._s.max_deliveries:
                wait = min(2 ** (delivery - 1), 30)
                await asyncio.to_thread(self._client.change_message_visibility, **at, VisibilityTimeout=wait)
                return
            await self._send(self._dead, message["Body"])
        await asyncio.to_thread(self._client.delete_message, **at)

    async def ping(self) -> None:
        await asyncio.to_thread(
            self._client.get_queue_attributes, QueueUrl=self._queue, AttributeNames=["QueueArn"]
        )

    async def close(self) -> None:
        await asyncio.to_thread(self._client.close)
