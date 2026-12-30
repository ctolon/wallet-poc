from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from k8s_agent_sandbox.async_sandbox_client import AsyncSandboxClient
from k8s_agent_sandbox.models import SandboxdInClusterConnectionConfig, SandboxdPodTunnelConnectionConfig
from pydantic_ai.workspaces import CommandResult, WorkspaceRef, WorkspaceTimeoutError
from pydantic_ai_harness.kubernetes_sandbox import KubernetesSandboxBackend

from wallet_assistant.config.settings import SandboxSettings


class KubernetesSandboxes:
    """Pods from a warm pool of kubernetes-sigs/agent-sandbox, see kubernetes/sandbox/pool.yaml.

    That file decides about image, limits and network. The cluster is the one of the kubeconfig, or the one this runs in.
    """

    def __init__(self, settings: SandboxSettings) -> None:
        self._s = settings
        self._connection: Any = (
            SandboxdPodTunnelConnectionConfig()
            if settings.connection == "port-forward"
            else SandboxdInClusterConnectionConfig(mode=settings.connection)
        )

    async def open(self, name: str) -> Any:
        claim, space = f"agentburst-{name}", self._s.namespace
        async with AsyncSandboxClient(connection_config=self._connection) as client:
            await client.create_sandbox(
                self._s.pool,
                namespace=space,
                claim_name=claim,
                adopt_existing=True,  # started by another process
                shutdown_after_seconds=self._s.lifetime_seconds,
            )
        return KubernetesMachine(
            ref=WorkspaceRef(provider="kubernetes", id=f"{space}/{claim}"),
            namespace=space,
            connection=self._s.connection,
        )

    async def close(self, machine: Any) -> None:
        await machine.aclose()
        space, _, claim = machine.ref.id.partition("/")
        async with AsyncSandboxClient(connection_config=self._connection) as client:
            await client.k8s_helper.delete_sandbox_claim(claim, space)


class KubernetesMachine(KubernetesSandboxBackend):
    async def run(self, command: Any, **options: Any) -> CommandResult:
        try:
            return await super().run(command, **options)
        except WorkspaceTimeoutError:
            raise
        except RuntimeError:  # too much memory ends the whole container; it starts again with its files
            for _ in range(30):
                await asyncio.sleep(1)
                with contextlib.suppress(RuntimeError):
                    await super().run(["true"], timeout=5)
                    break
            return CommandResult(exit_code=137, stdout="", stderr="[stopped: too much memory]")
