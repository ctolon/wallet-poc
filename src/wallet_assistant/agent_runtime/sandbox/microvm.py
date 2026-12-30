from __future__ import annotations

import time
from typing import Any

import boxlite
from pydantic_ai_harness.boxlite_sandbox import BoxLiteSandbox, BoxLiteSandboxBackend

from wallet_assistant.agent_runtime.sandbox.shell import IMAGE
from wallet_assistant.config.settings import SandboxSettings


class MicroVmSandboxes:
    """BoxLite: every sandbox is a virtual machine with its own kernel, on this machine. Needs /dev/kvm.

    BoxLite runs inside this process and its folder belongs to one process, so the machines end with it.
    """

    def __init__(self, settings: SandboxSettings) -> None:
        self._s = settings
        self._ends: list[tuple[float, Any]] = []
        self._started = False

    async def open(self, name: str) -> Any:
        s = self._s
        if not self._started:
            self._started = True
            runtime: Any = boxlite.Boxlite.default()
            for info in await runtime.list_info():  # left over from an earlier process
                await runtime.remove(info.id, force=True)
        for end, machine in list(self._ends):
            if end < time.monotonic():
                await self.close(machine)
        security = None if s.jailer else boxlite.SecurityOptions(jailer_enabled=False)
        machine = BoxLiteSandboxBackend(
            box_options={"advanced": boxlite.AdvancedBoxOptions(security=security)} if security else None,
            image=s.image or IMAGE,
            cpus=max(1, round(s.cpus)),
            memory_mb=s.memory_mb,
            allow_internet_access=s.network,
            allowed_hosts=s.allowed_hosts if s.network and s.allowed_hosts else None,
        )
        self._ends.append((time.monotonic() + s.lifetime_seconds, machine))
        return machine

    async def close(self, machine: Any) -> None:
        self._ends = [(end, m) for end, m in self._ends if m is not machine]
        if machine.ref:
            await BoxLiteSandbox().destroy(machine.ref)
