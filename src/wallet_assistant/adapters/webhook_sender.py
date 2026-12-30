from __future__ import annotations

from wallet_assistant.adapters.public_http import request, resolve
from wallet_assistant.config.settings import WebhookSettings


class SafeWebhookSender:
    """Sends only to public addresses, and to the exact address that was checked (no DNS rebinding)."""

    def __init__(self, settings: WebhookSettings) -> None:
        self._s = settings

    async def check_url(self, url: str) -> None:
        await resolve(url, "webhook", private=self._s.allow_private_networks)

    async def send(self, url: str, body: bytes, headers: dict[str, str]) -> int:
        target, address = await resolve(url, "webhook", private=self._s.allow_private_networks)
        async with request("POST", target, address, headers, self._s.timeout, content=body) as reply:
            return reply.status_code
