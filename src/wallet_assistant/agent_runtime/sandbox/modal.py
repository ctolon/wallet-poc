from __future__ import annotations

from typing import Any

import modal
from pydantic_ai_harness.modal_sandbox import ModalSandbox, ModalSandboxBackend

from wallet_assistant.agent_runtime.sandbox.shell import Capped
from wallet_assistant.config.settings import SandboxSettings


class Machine(Capped, ModalSandboxBackend): ...


class ModalSandboxes:
    """Modal reads its token from MODAL_TOKEN_ID and MODAL_TOKEN_SECRET, not from sandbox.api_key."""

    def __init__(self, settings: SandboxSettings) -> None:
        self._s = settings

    async def open(self, name: str) -> Any:
        s = self._s
        sandbox = await modal.Sandbox.create.aio(  # here and not in the harness, which knows no limits
            app=await modal.App.lookup.aio("wallet-assistant-sandbox", create_if_missing=True),
            image=modal.Image.from_registry(s.image) if s.image else modal.Image.debian_slim(),
            timeout=s.lifetime_seconds,
            cpu=s.cpus,
            memory=s.memory_mb,
            block_network=not s.network,
        )
        machine = ModalSandboxBackend(sandbox=sandbox)
        await machine.run(
            ["mkdir", "-p", "/workspace"]
        )  # Modal starts no command in a folder that does not exist
        capped = Machine(ref=machine.ref, working_dir="/workspace")
        capped.most = s.max_transfer_mb * 2**20
        return capped

    async def close(self, machine: Any) -> None:
        if machine.ref:
            await ModalSandbox().destroy(machine.ref)
