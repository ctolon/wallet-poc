from __future__ import annotations

import asyncio
import shlex
import time
from typing import Any

import grpc
from openshell import SandboxClient, TlsConfig
from openshell._proto import openshell_pb2, sandbox_pb2

from wallet_assistant.agent_runtime.sandbox.shell import IMAGE, ShellMachine, capped
from wallet_assistant.config.settings import SandboxSettings

SPACE = "default"  # OpenShell's word for a group of sandboxes
EXPIRES, OURS = "wallet-assistant-expires", "wallet-assistant-sandbox"
READABLE = ["/usr", "/lib", "/lib64", "/bin", "/sbin", "/etc", "/proc", "/dev/urandom", "/dev/random"]

# Only single processes may be signalled in there, not groups. So `timeout` ends the shell and the loop ends what it
# started. The gateway's own limit would leave them running.
LIMITED = (  # on one line: OpenShell refuses arguments with line breaks
    'exec 3<&0; timeout -s KILL "$1" sh -s <&3 3<&- & group=$!; wait $group; code=$?; '
    '[ $code = 137 ] && for p in /proc/[0-9]*; do { read -r line < "$p/stat"; } 2>/dev/null || continue; '
    'set -- ${line##*) }; [ "$3" = $group ] && kill -9 "${p#/proc/}"; done; exit $code'
)


class OpenShellSandboxes:
    """An OpenShell gateway. The kernel enforces for every process which files and hosts it may use.

    The work folder is /sandbox. OpenShell has no lifetime, so opening one removes those whose time is over.
    """

    def __init__(self, settings: SandboxSettings) -> None:
        if settings.network and not settings.allowed_hosts:
            raise RuntimeError("openshell opens single hosts only: list them in sandbox.allowed_hosts")
        self._s = settings
        key = settings.api_key.get_secret_value() if settings.api_key else None
        scheme, _, address = (settings.url or "http://localhost:17670").rpartition("://")
        tls = (
            TlsConfig() if scheme == "https" else None
        )  # a key is refused on a plain connection to another machine
        self._client = SandboxClient(address, tls=tls, bearer_token=key)

    async def open(self, name: str) -> Any:
        return await asyncio.to_thread(self._find_or_start, name)

    def _find_or_start(self, name: str) -> Any:
        full = f"cb-{name[:16]}"  # at most 19 characters
        self._remove_old()
        try:
            found = self._client.get(full, workspace=SPACE)
            if found.phase != openshell_pb2.SANDBOX_PHASE_READY:
                self._remove(full)
                found = None
        except grpc.RpcError as e:
            if e.code() != grpc.StatusCode.NOT_FOUND:
                raise
            found = None
        if not found:
            try:
                self._client.create(
                    workspace=SPACE,
                    name=full,
                    spec=self._spec(),
                    labels={OURS: "1", EXPIRES: str(int(time.time()) + self._s.lifetime_seconds)},
                )
            except grpc.RpcError as e:
                if e.code() != grpc.StatusCode.ALREADY_EXISTS:  # another process has just started it
                    raise
            self._client.wait_ready(full, workspace=SPACE, timeout_seconds=self._s.start_seconds)
        return OpenShellSandbox(self._client, full, self._s)

    def _spec(self) -> Any:
        s = self._s
        policy = sandbox_pb2.SandboxPolicy(
            version=1,
            filesystem=sandbox_pb2.FilesystemPolicy(
                include_workdir=True,
                read_only=READABLE,
                read_write=["/tmp", "/dev/null"],  # noqa: S108
            ),
            landlock=sandbox_pb2.LandlockPolicy(compatibility="best_effort"),
        )
        if s.network:
            rule = policy.network_policies["allowed"]
            rule.name = "allowed"
            rule.endpoints.extend(sandbox_pb2.NetworkEndpoint(host=h, port=443) for h in s.allowed_hosts)
            rule.binaries.add(path="/**")
        template = openshell_pb2.SandboxTemplate(image=s.image or IMAGE)
        template.resources.update({"limits": {"cpu": f"{int(s.cpus * 1000)}m", "memory": f"{s.memory_mb}Mi"}})
        return openshell_pb2.SandboxSpec(template=template, policy=policy)

    def _remove_old(self) -> None:
        for ref in self._client.list(workspace=SPACE, label_selector=f"{OURS}=1").all():
            if int(ref.labels[EXPIRES]) < time.time():
                self._client.delete(ref.name, workspace=SPACE, allow_missing=True)

    def _remove(self, name: str) -> None:
        self._client.delete(name, workspace=SPACE, allow_missing=True)
        self._client.wait_deleted(name, workspace=SPACE, timeout_seconds=60)

    async def close(self, machine: Any) -> None:
        await asyncio.to_thread(self._client.delete, machine.ref.id, workspace=SPACE, allow_missing=True)


class OpenShellSandbox(ShellMachine):
    def __init__(self, client: SandboxClient, name: str, settings: SandboxSettings) -> None:
        super().__init__("wallet-assistant-openshell", name, settings.command_seconds)
        self._client = client

    async def working_dir(self) -> str:
        return "/sandbox"

    def _run(self, script: str, env: dict[str, str], seconds: int) -> tuple[int, bytes, bytes]:
        # The script may have line breaks, so it arrives as input.
        given = "".join(f"export {k}={shlex.quote(v)}\n" for k, v in env.items()) + capped(script)
        command = ["sh", "-c", LIMITED, "sh", str(seconds)]
        done = self._client.exec(
            self.ref.id, command, workspace=SPACE, stdin=given.encode(), timeout_seconds=seconds + 10
        )
        return done.exit_code, done.stdout.encode(), done.stderr.encode()
