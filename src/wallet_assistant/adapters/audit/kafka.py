from __future__ import annotations

import json
from typing import Any

from aiokafka import AIOKafkaProducer

from wallet_assistant.config.settings import AuditCopySettings


class KafkaAudit:
    """One record for each entry. The chain is the key, so its entries stay in order."""

    def __init__(self, settings: AuditCopySettings) -> None:
        if not settings.url:
            raise RuntimeError("audit.copy_to.url is missing")
        self._servers, self._topic = settings.url.get_secret_value().removeprefix("kafka://"), settings.topic
        self._producer: AIOKafkaProducer | None = None

    async def write(self, entries: list[dict[str, Any]]) -> None:
        if not self._producer:  # not at the start: chat works without this server
            producer = AIOKafkaProducer(bootstrap_servers=self._servers, acks="all", enable_idempotence=True)
            try:
                await producer.start()
            except BaseException:
                await producer.stop()
                raise
            self._producer = producer
        for sent in [
            await self._producer.send(
                self._topic, json.dumps(x, ensure_ascii=False).encode(), key=str(x["chain"]).encode()
            )
            for x in entries
        ]:
            await sent

    async def close(self) -> None:
        if self._producer:
            await self._producer.stop()
