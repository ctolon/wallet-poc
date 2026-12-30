from __future__ import annotations

import json
from collections.abc import AsyncIterator

import nats
from nats.errors import TimeoutError as NatsTimeout
from nats.js.api import ConsumerConfig, DeliverPolicy, StreamConfig
from nats.js.errors import BadRequestError, NotFoundError

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.application.ports import RunEvent
from wallet_assistant.config.settings import EventBusSettings


class NatsEventBus:
    """One JetStream stream with a subject for every run."""

    def __init__(self, settings: EventBusSettings, cipher: Cipher) -> None:
        self._s, self._cipher = settings, cipher
        self._stream = settings.topic.upper().replace("-", "_").replace(".", "_")

    async def start(self) -> None:
        self._nc = await nats.connect(
            self._s.url.get_secret_value(), max_reconnect_attempts=-1, connect_timeout=5
        )
        self._js = self._nc.jetstream()
        config = StreamConfig(
            name=self._stream,
            subjects=[f"{self._s.topic}.*"],
            max_age=self._s.ttl_seconds,
            max_msgs_per_subject=20_000,
        )
        try:
            await self._js.add_stream(config)
        except BadRequestError:  # exists with another lifetime
            kept = (
                await self._js.stream_info(self._stream)
            ).config  # an operator may have set replicas and more
            await self._js.update_stream(kept.evolve(max_age=config.max_age))

    def _subject(self, channel: str) -> str:
        return f"{self._s.topic}.{channel}"

    async def publish(self, channel: str, event: RunEvent) -> str:
        body = json.dumps({"t": event.type, "d": self._cipher.encrypt(event.data)}).encode()
        return str((await self._js.publish(self._subject(channel), body)).seq)

    async def subscribe(self, channel: str, after: str | None = None) -> AsyncIterator[RunEvent | None]:
        config = ConsumerConfig(deliver_policy=DeliverPolicy.ALL)
        if after and after.isdigit():
            config = ConsumerConfig(
                deliver_policy=DeliverPolicy.BY_START_SEQUENCE, opt_start_seq=int(after) + 1
            )
        sub = await self._js.subscribe(self._subject(channel), ordered_consumer=True, config=config)
        try:
            while True:
                try:
                    message = await sub.next_msg(timeout=1)
                except (NatsTimeout, TimeoutError):
                    yield None
                    continue
                body = json.loads(message.data)
                yield RunEvent(
                    body["t"], self._cipher.decrypt(body["d"]), str(message.metadata.sequence.stream)
                )
        finally:
            if not self._nc.is_closed:
                await sub.unsubscribe()

    async def last_id(self, channel: str) -> str | None:
        try:
            return str((await self._js.get_last_msg(self._stream, self._subject(channel))).seq)
        except NotFoundError:
            return None

    async def forget(self, channels: list[str]) -> None:
        for c in channels:
            await self._js.purge_stream(self._stream, subject=self._subject(c))

    async def ping(self) -> None:
        await self._nc.flush(timeout=3)

    async def close(self) -> None:
        await self._nc.close()
