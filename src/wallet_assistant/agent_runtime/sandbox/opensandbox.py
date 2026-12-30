from __future__ import annotations

import asyncio
import shlex
import warnings
from datetime import timedelta
from typing import Any

from opensandbox.config.connection_sync import ConnectionConfigSync
from opensandbox.models.execd import RunCommandOpts
from opensandbox.models.sandboxes import NetworkPolicy, NetworkRule, SandboxFilter
from opensandbox.sync.manager import SandboxManagerSync
from opensandbox.sync.sandbox import SandboxSync

from wallet_assistant.agent_runtime.sandbox.shell import IMAGE, ShellMachine, capped, limited
from wallet_assistant.config.settings import SandboxSettings


class OpenSandboxes:
    """An OpenSandbox server of your own. It starts containers, Kata or Firecracker machines, as it is configured."""

    def __init__(self, settings: SandboxSettings) -> None:
        self._s = settings
        with warnings.catch_warnings():
            # Commands go through the server, which checks the key. Without it sandboxes would need reachable ports.
            warnings.simplefilter("ignore", DeprecationWarning)
            self._connection = ConnectionConfigSync(
                domain=settings.url or "localhost:8080",
                protocol="https" if (settings.url or "").startswith("https://") else "http",
                api_key=settings.api_key.get_secret_value() if settings.api_key else None,
                use_server_proxy=True,
                request_timeout=timedelta(
                    seconds=settings.command_seconds + 300
                ),  # the first use pulls the image
            )
        self._manager = SandboxManagerSync.create(self._connection)

    async def open(self, name: str) -> Any:
        return await asyncio.to_thread(self._find_or_start, name)

    def _find_or_start(self, name: str) -> Any:
        found = self._manager.list_sandbox_infos(
            SandboxFilter(states=["Running"], metadata={"wallet_assistant": name})
        )
        if found.sandbox_infos:
            sandbox = SandboxSync.connect(found.sandbox_infos[0].id, connection_config=self._connection)
        else:
            sandbox = self._create(name)
        return OpenSandbox(sandbox, self._s)

    def _create(self, name: str) -> SandboxSync:
        s = self._s
        rules = [NetworkRule(action="allow", target=host) for host in s.allowed_hosts]
        closed = NetworkPolicy(defaultAction="deny", egress=rules if s.network else [])
        sandbox = SandboxSync.create(
            s.image or IMAGE,
            timeout=timedelta(seconds=s.lifetime_seconds),
            ready_timeout=timedelta(seconds=s.start_seconds),
            metadata={"wallet_assistant": name},
            resource={"cpu": f"{int(s.cpus * 1000)}m", "memory": f"{s.memory_mb}Mi"},
            network_policy=None if s.network and not rules else closed,
            connection_config=self._connection,
        )
        sandbox.commands.run(
            f"mkdir -p {s.work_dir} {s.temp_dir} && chown {s.policy.user} {s.work_dir} && chmod 1777 {s.temp_dir}"
        )
        return sandbox

    async def close(self, machine: Any) -> None:
        await asyncio.to_thread(machine.sandbox.kill)


class OpenSandbox(ShellMachine):
    def __init__(self, sandbox: SandboxSync, settings: SandboxSettings) -> None:
        super().__init__("wallet-assistant-opensandbox", sandbox.id, settings)
        self.sandbox = sandbox

    def _run(self, script: str, env: dict[str, str], seconds: int) -> tuple[int, bytes, bytes]:
        user, _, group = self._s.policy.user.partition(":")
        options = RunCommandOpts(
            working_directory=self._s.work_dir,
            envs={**self._s.variables, **env},
            uid=int(user),
            gid=int(group or user),
        )
        done = self.sandbox.commands.run(
            shlex.join(limited(capped(script, self._most), seconds)), opts=options
        )
        out, err = ("".join(m.text for m in part).encode() for part in (done.logs.stdout, done.logs.stderr))
        code = 1 if done.exit_code is None else done.exit_code
        return 137 if code < 0 else code, out, err  # below zero: ended by a signal
