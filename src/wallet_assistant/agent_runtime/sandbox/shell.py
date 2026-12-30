"""A machine that can only run commands. Pydantic AI builds file access on top of them."""

from __future__ import annotations

import asyncio
import shlex
import time
from abc import abstractmethod
from collections.abc import Mapping
from typing import Any

from pydantic_ai.workspaces import (
    CommandResult,
    SupportsCommands,
    WorkspaceBackend,
    WorkspaceRef,
    WorkspaceTimeoutError,
)

IMAGE = "python:3.14-slim"
WORKDIR = "/workspace"
MAX_OUTPUT = 200_000
MOST = 64 * 2**20  # what one command may send back, also as the content of a file


def limited(script: str, seconds: int) -> list[str]:
    """`timeout` ends the command inside the machine, so it cannot outlive its limit."""
    return ["timeout", "-s", "KILL", str(seconds), "sh", "-c", script]


# Both outputs stay apart, the exit code is that of the script, and a script that writes on is not ended by it.
CAPPED = (
    'exec 5>&1; code=$( ( ( (sh -c "$1" 3>&- 4>&- 5>&-; echo $? >&4) 2>&3 | (head -c MOST >&5; cat >/dev/null) ) '
    "3>&1 4>&6 5>&5 | (head -c MOST >&2; cat >/dev/null) ) 6>&1); exit $code"
).replace("MOST", str(MOST))


def capped(script: str) -> str:
    """The same script, but the machine itself drops what comes after `MOST`. For providers that collect all output first."""
    return shlex.join(["sh", "-c", CAPPED, "sh", script])


class Kept(bytearray):
    """The beginning of an output that may never end. What comes after `MOST` is read and dropped."""

    def take(self, piece: bytes | None) -> None:
        self.extend((piece or b"")[: max(0, MOST - len(self))])


class Capped:
    """Before a machine of the harness that has no limit of its own."""

    async def run(self, command: Any, *, shell: bool = False, **options: Any) -> CommandResult:
        script = command if shell else shlex.join(command)
        return await super().run(capped(script), shell=True, **options)  # type: ignore[misc]  # noqa: S604


class ShellMachine(WorkspaceBackend, SupportsCommands):
    def __init__(self, provider: str, name: str, command_seconds: int) -> None:
        self._ref, self._seconds = WorkspaceRef(provider=provider, id=name), command_seconds

    @property
    def ref(self) -> WorkspaceRef:
        return self._ref

    async def working_dir(self) -> str:
        return WORKDIR

    @abstractmethod
    def _run(self, script: str, env: dict[str, str], seconds: int) -> tuple[int, bytes, bytes]:
        """Run `limited(script, seconds)` in the work folder. Returns its exit code, output and errors."""

    async def _run_async(self, script: str, env: dict[str, str], seconds: int) -> tuple[int, bytes, bytes]:
        return await asyncio.to_thread(self._run, script, env, seconds)

    async def run(
        self,
        command: Any,
        *,
        shell: bool = False,
        env: Mapping[str, str] | None = None,
        timeout: float | None = None,
    ) -> CommandResult:
        script = command if shell else shlex.join(command)
        seconds = max(1, int(min(timeout or self._seconds, self._seconds)))
        started = time.monotonic()
        code, *streams = await self._run_async(script, dict(env or {}), seconds)
        stdout, stderr = (x[:MAX_OUTPUT].decode(errors="replace") for x in streams)
        if code == 137 and time.monotonic() - started >= seconds:
            raise WorkspaceTimeoutError(f"stopped after {seconds} seconds", stdout=stdout, stderr=stderr)
        if code == 137:
            stderr += "\n[stopped: too much memory]"
        return CommandResult(exit_code=code, stdout=stdout, stderr=stderr)
