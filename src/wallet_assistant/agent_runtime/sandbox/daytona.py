from __future__ import annotations

import math
from typing import Any

from daytona import AsyncDaytona, CreateSandboxFromImageParams, CreateSandboxFromSnapshotParams, DaytonaConfig
from pydantic_ai_harness.daytona_sandbox import DaytonaSandbox, DaytonaSandboxBackend

from wallet_assistant.agent_runtime.sandbox.shell import Capped
from wallet_assistant.config.settings import SandboxSettings


class Machine(Capped, DaytonaSandboxBackend): ...


class DaytonaSandboxes:
    def __init__(self, settings: SandboxSettings) -> None:
        self._s = settings
        key = settings.api_key.get_secret_value() if settings.api_key else None
        given: dict[str, Any] = {"api_key": key, "api_url": settings.url}
        given = {k: v for k, v in given.items() if v}
        self._client = AsyncDaytona(DaytonaConfig(**given)) if given else AsyncDaytona()

    async def open(self, name: str) -> Any:
        # Daytona counts idle time, in minutes. A stopped sandbox is deleted at once.
        common: dict[str, Any] = {
            "labels": {"thread": name},
            "auto_stop_interval": math.ceil(self._s.lifetime_seconds / 60),
            "auto_delete_interval": 0,
            "network_block_all": not self._s.network,
        }
        image = self._s.image
        params = (
            CreateSandboxFromImageParams(image=image, **common)
            if image
            else CreateSandboxFromSnapshotParams(**common)
        )
        sandbox = await self._client.create(params)
        await sandbox.process.exec("mkdir -p /workspace || sudo install -d -m 1777 /workspace")
        machine = Machine(sandbox=sandbox, client=self._client, working_dir="/workspace")
        machine.most = self._s.max_transfer_mb * 2**20
        return machine

    async def close(self, machine: Any) -> None:
        await DaytonaSandbox(client=self._client).destroy(machine.ref)
