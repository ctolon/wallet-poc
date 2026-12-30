from __future__ import annotations

import asyncio
import contextlib
from typing import Any

import docker
from docker.errors import APIError, NotFound

from wallet_assistant.agent_runtime.sandbox.shell import IMAGE, WORKDIR, Kept, ShellMachine, limited
from wallet_assistant.config.settings import SandboxSettings

LABEL = "wallet_assistant.sandbox"


class DockerSandboxes:
    """Containers without network, capabilities or a writable system, unless `sandbox.policy` says otherwise.

    They share the host's kernel: for hostile code set sandbox.runtime to runsc (gVisor) or kata-runtime. Whoever
    can reach the Docker socket controls the host, so give this process a socket of its own (see docs/sandbox.md).
    The harness has a DockerContainer capability too; it needs the docker command and has no lifetime.
    """

    def __init__(self, settings: SandboxSettings) -> None:
        self._s = settings
        self._client = docker.from_env(timeout=settings.command_seconds + 30)

    async def open(self, name: str) -> Any:
        return await asyncio.to_thread(self._find_or_start, name)

    def _find_or_start(self, name: str) -> Any:
        full = f"wallet-assistant-sandbox-{name}"
        try:
            container = self._client.containers.get(full)
            if container.status == "running":
                return DockerSandbox(container, self._s)
            container.remove(force=True)
        except NotFound:
            pass
        try:
            container = self._start(full)
        except APIError as e:
            if e.status_code != 409:  # another process has just started it
                raise
            container = self._client.containers.get(full)
        return DockerSandbox(container, self._s)

    def _start(self, name: str) -> Any:
        s, p = self._s, self._s.policy
        image = s.image or IMAGE
        try:
            self._client.images.get(image)
        except NotFound:
            self._client.images.pull(image)
        kept = s.keep == "persistent"
        if kept:
            self._prepare(name, image)
        work = {} if kept else {WORKDIR: f"rw,nosuid,nodev,size={p.workspace_mb}m,mode=1777"}
        return self._client.containers.run(
            image,
            ["sleep", str(s.lifetime_seconds)],  # the end of this command removes the container
            name=name,
            detach=True,
            auto_remove=True,
            init=True,
            user=p.user,
            working_dir=WORKDIR,
            environment={"HOME": WORKDIR, **p.environment},
            labels={LABEL: "1"},
            network_mode="bridge" if s.network else "none",
            read_only=p.read_only,
            tmpfs={
                **work,
                "/tmp": f"rw,nosuid,nodev,size={p.tmp_mb}m,mode=1777",  # noqa: S108 - inside the container
            },
            mem_limit=f"{s.memory_mb}m",
            memswap_limit=f"{s.memory_mb}m",
            nano_cpus=int(s.cpus * 1e9),
            pids_limit=p.pids,
            cap_drop=["ALL"],
            cap_add=p.capabilities,
            volumes=[*p.mounts, *([f"{name}:{WORKDIR}:nocopy"] if kept else [])],
            security_opt=[] if p.privilege_escalation else ["no-new-privileges:true"],
            runtime=s.runtime,
        )

    def _prepare(self, name: str, image: str) -> None:
        """A volume with the name of the container, writable for its user. Docker does not limit its size.

        `nocopy`: Docker would otherwise give the empty volume the owner of the folder in the image again.
        """
        self._client.volumes.create(name, labels={LABEL: "1"})  # does nothing when it is there
        self._client.containers.run(  # every time: an earlier start may have ended between the two
            image, ["chown", self._s.policy.user, WORKDIR], user="0", network_mode="none", remove=True,
            cap_drop=["ALL"], cap_add=["CHOWN"], volumes=[f"{name}:{WORKDIR}:nocopy"],
        )  # fmt: skip

    def _forget(self, name: str) -> None:
        full = f"wallet-assistant-sandbox-{name}"
        with contextlib.suppress(NotFound):
            self._client.containers.get(full).remove(force=True)
        with contextlib.suppress(NotFound):
            self._client.volumes.get(full).remove(force=True)

    async def forget(self, name: str) -> None:
        await asyncio.to_thread(self._forget, name)

    async def close(self, machine: Any) -> None:
        await asyncio.to_thread(machine.container.remove, force=True)


class DockerSandbox(ShellMachine):
    def __init__(self, container: Any, settings: SandboxSettings) -> None:
        super().__init__("wallet-assistant-docker", str(container.name), settings.command_seconds)
        self.container = container

    def _run(self, script: str, env: dict[str, str], seconds: int) -> tuple[int, bytes, bytes]:
        api, out, err = self.container.client.api, Kept(), Kept()
        run = api.exec_create(self.container.id, limited(script, seconds), environment=env, workdir=WORKDIR)[
            "Id"
        ]
        for to_out, to_err in api.exec_start(run, stream=True, demux=True):
            out.take(to_out)
            err.take(to_err)
        return api.exec_inspect(run)["ExitCode"], bytes(out), bytes(err)
