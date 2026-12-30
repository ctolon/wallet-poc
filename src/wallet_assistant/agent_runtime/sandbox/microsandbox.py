from __future__ import annotations

from typing import Any

from microsandbox import (
    DestGroup,
    Destination,
    ExecTimeoutError,
    Network,
    NetworkPolicy,
    Protocol,
    Rule,
    Sandbox,
    SandboxAlreadyExistsError,
    SandboxNotFoundError,
    SandboxNotRunningError,
    SecurityProfile,
)

from wallet_assistant.agent_runtime.sandbox.shell import IMAGE, ShellMachine, capped, limited
from wallet_assistant.config.settings import SandboxSettings


def network(s: SandboxSettings) -> Network:
    if not s.network:
        return Network(policy=NetworkPolicy.none())
    if not s.allowed_hosts:  # the internet, but neither this machine nor the networks around it
        rules = (Rule.allow(destination=Destination.group(DestGroup.PUBLIC)), *Rule.allow_dns())
        return Network(policy=NetworkPolicy(rules=rules))
    hosts = (
        Rule.allow(destination=Destination.domain(h), protocol=Protocol.TCP, port=443)
        for h in s.allowed_hosts
    )
    return Network(policy=NetworkPolicy(rules=(*hosts, *Rule.allow_dns())))


class MicrosandboxSandboxes:
    """microsandbox: every sandbox is a virtual machine with its own kernel, without a server. Needs /dev/kvm.

    Every process of this machine with the same MSB_HOME finds the machine of a conversation.
    """

    def __init__(self, settings: SandboxSettings) -> None:
        self._s = settings

    async def open(self, name: str) -> Any:
        return Microsandbox(await self._find_or_start(name), name, self._s)

    async def _find_or_start(self, name: str) -> Any:
        s, full = self._s, f"agentburst-{name}"
        for _ in range(2):
            try:
                return await Sandbox.get(full)
            except (SandboxNotFoundError, SandboxNotRunningError):
                pass
            try:
                machine = await Sandbox.create(
                    full, image=s.image or IMAGE, cpus=max(1, round(s.cpus)), memory=s.memory_mb, network=network(s),
                    max_duration=s.lifetime_seconds, ephemeral=True, security=SecurityProfile.RESTRICTED,
                )  # fmt: skip
            except SandboxAlreadyExistsError:  # another process has just started it
                continue
            await machine.exec("mkdir", ["-p", s.work_dir, s.temp_dir], cwd="/")
            return machine
        raise RuntimeError(f"the sandbox {full} is in an unknown state; remove it with: msb rm -f {full}")

    async def close(self, machine: Any) -> None:
        await machine.machine.destroy(force=True)


class Microsandbox(ShellMachine):
    def __init__(self, machine: Any, name: str, settings: SandboxSettings) -> None:
        super().__init__("microsandbox", name, settings)
        self.machine = machine

    def _run(self, script: str, env: dict[str, str], seconds: int) -> tuple[int, bytes, bytes]:
        raise NotImplementedError  # `_run_async` does it: the library is asynchronous

    async def _run_async(self, script: str, env: dict[str, str], seconds: int) -> tuple[int, bytes, bytes]:
        program, *arguments = limited(capped(script, self._most), seconds)
        try:
            done = await self.machine.exec(
                program,
                arguments,
                env={**self._s.variables, **env},
                cwd=self._s.work_dir,
                timeout=seconds + 10,
            )
        except ExecTimeoutError:
            return 137, b"", b""
        code = 137 if done.exit_code < 0 else done.exit_code  # ended by a signal, and it does not say which
        return code, done.stdout_bytes, done.stderr_bytes
