from __future__ import annotations

from typing import Any

import e2b
from pydantic_ai_harness.e2b_sandbox import E2BSandbox, E2BSandboxBackend

from wallet_assistant.config.settings import SandboxSettings


class E2BSandboxes:
    def __init__(self, settings: SandboxSettings) -> None:
        self._s = settings
        # A server of your own may write its keys in another form.
        own: Any = {"api_url": settings.url, "validate_api_key": False} if settings.url else {}
        self._client = e2b.E2B(
            api_key=settings.api_key.get_secret_value() if settings.api_key else None, **own
        )

    async def open(self, name: str) -> Any:
        return E2BSandboxBackend(
            client=self._client,
            template=self._s.image,
            allow_internet_access=self._s.network,
            sandbox_timeout=self._s.lifetime_seconds,
            working_dir="/workspace",
        )

    async def close(self, machine: Any) -> None:
        if machine.ref:
            await E2BSandbox(client=self._client).destroy(machine.ref)
