"""One isolated machine per conversation or per run, opened on first use."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import shlex
import time
from collections.abc import Sequence
from importlib import import_module
from pathlib import Path
from typing import Any, Protocol

from pydantic_ai.workspaces import Workspace

from wallet_assistant.adapters.extras import needs
from wallet_assistant.agent_runtime.forwarding import current_run, forwarded
from wallet_assistant.config.settings import SandboxSettings

PROVIDERS = {
    "docker": "docker:DockerSandboxes",
    "pod": "pod:PodSandboxes",
    "opensandbox": "opensandbox:OpenSandboxes",
    "openshell": "openshell:OpenShellSandboxes",
    "kubernetes": "kubernetes:KubernetesSandboxes",
    "microvm": "microvm:MicroVmSandboxes",
    "microsandbox": "microsandbox:MicrosandboxSandboxes",
    "e2b": "e2b:E2BSandboxes",
    "daytona": "daytona:DaytonaSandboxes",
    "modal": "modal:ModalSandboxes",
}


GONE = "The sandbox ended, and its files are gone with it. The next command starts a new one."
KEEPING = ("docker", "pod")  # providers whose machines can leave their files behind
PLACED = ("docker", "pod", "opensandbox", "microsandbox")  # providers whose folders this process chooses


def skill_files(folder: Path, at: str) -> dict[str, bytes]:
    files = [f for f in sorted(folder.rglob("*")) if f.is_file() and "__pycache__" not in f.parts]
    return {f"{at}/{folder.name}/{f.relative_to(folder).as_posix()}": f.read_bytes() for f in files}


async def _copy(machine: Any, files: dict[str, bytes]) -> None:
    workspace = Workspace(machine)
    for path, data in files.items():
        await workspace.write_bytes(path, data)


def with_headers(command: str, names: dict[str, str]) -> str:
    """The command with the client's headers as variables; see sandbox.headers_as_env."""
    variables = {header.lower(): variable for header, variable in names.items()}
    sent = forwarded(list(variables))
    return "".join(f"export {variables[k]}={shlex.quote(v)}; " for k, v in sent.items()) + command


class SandboxProvider(Protocol):
    async def open(self, name: str) -> Any:
        """Start a machine, or find the running one called `name`. Returns a Pydantic AI workspace backend."""
        ...

    async def close(self, machine: Any) -> None:
        """Stop the machine now. It also stops by itself after sandbox.lifetime_seconds."""
        ...

    async def forget(self, name: str) -> None:
        """Remove the machine called `name` with the files it keeps. Only for sandbox.keep: persistent."""
        raise NotImplementedError


def provider(settings: SandboxSettings) -> SandboxProvider:
    return provider_class(settings.provider)(settings)


def provider_class(name: str) -> Any:
    module, _, wanted = PROVIDERS[name].partition(":")
    with needs(f"sandbox provider '{name}'", name):
        return getattr(import_module(f"wallet_assistant.agent_runtime.sandbox.{module}"), wanted)


class ThreadSandbox:
    """Finds the machine of a conversation.

    docker, pod, opensandbox, openshell, kubernetes and microsandbox (on one machine) find the machine of a conversation
    from every process. The others are remembered per process: a conversation that continues in another worker gets a new
    one there. Keep results in /memories/ or in tool output, not here.
    """

    def __init__(self, settings: SandboxSettings, using: SandboxProvider | None = None) -> None:
        if settings.provider not in PROVIDERS:
            raise RuntimeError(f"sandbox provider '{settings.provider}' is not part of this project")
        if settings.keep == "persistent" and settings.provider not in KEEPING:
            raise RuntimeError(
                f"sandbox.keep: persistent works with {' and '.join(KEEPING)}, not with {settings.provider}"
            )
        if settings.provider not in PLACED and not settings.usual_folders:
            raise RuntimeError(
                f"sandbox.work_dir and temp_dir cannot be chosen for {settings.provider}, only for {', '.join(PLACED)}"
            )
        if using is None:
            provider_class(settings.provider)  # a missing package is found when the application starts
        # Created on first use: some clients refuse to exist without a key, and most conversations need none.
        self._s, self._using = settings, using
        self.work = "/sandbox" if settings.provider == "openshell" else settings.work_dir
        self._open: dict[str, tuple[Any, float]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._given: dict[str, set[str]] = {}

    @property
    def _provider(self) -> SandboxProvider:
        if self._using is None:
            self._using = provider(self._s)
        return self._using

    @staticmethod
    def name(thread_id: str) -> str:
        return hashlib.sha256(thread_id.encode()).hexdigest()[:32]

    def _key(self, thread_id: str) -> str:
        run = current_run.get() if self._s.keep == "run" else None
        return self.name(run.run_id if run else thread_id)

    def lost(self, thread_id: str) -> None:
        """It does not answer any more: another process may have started it, so it can end earlier than this one thinks."""
        self._open.pop(self._key(thread_id), None)

    async def open(self, thread_id: str, skills: Sequence[Path] = ()) -> Any:
        """The machine of a conversation, with the files of these skills in it."""
        name = self._key(thread_id)
        async with self._locks.setdefault(
            name, asyncio.Lock()
        ):  # two calls of one step must not open two machines
            found = self._open.get(name)
            # A margin, so a machine does not disappear in the middle of a command.
            if not found or time.monotonic() - found[1] > self._s.lifetime_seconds - self._s.command_seconds:
                self._forget_old()
                found = self._open[name] = (await self._provider.open(name), time.monotonic())
                self._given[name] = set()
            for folder in skills:
                if str(folder) not in self._given[name]:  # new files of a skill come from another folder
                    await _copy(found[0], skill_files(folder, self._s.skills_at))
                    self._given[name].add(str(folder))
            return found[0]

    def _forget_old(self) -> None:
        for name, (_, opened) in list(self._open.items()):
            if time.monotonic() - opened > self._s.lifetime_seconds:
                del self._open[name]
                self._given.pop(name, None)
                if (lock := self._locks.get(name)) and not lock.locked():
                    del self._locks[name]

    async def forget(self, of: str) -> None:
        """The conversation is deleted, or the run is over."""
        name = self.name(of)
        found = self._open.pop(name, None)
        self._locks.pop(name, None)
        if found:
            with contextlib.suppress(Exception):
                await self._provider.close(found[0])
        if self._s.provider in KEEPING and (
            not found or self._s.keep == "persistent"
        ):  # opened by another process
            with contextlib.suppress(Exception):
                await self._provider.forget(name)

    async def close(self) -> None:
        """Machines are left running for other processes; their lifetime ends them."""
