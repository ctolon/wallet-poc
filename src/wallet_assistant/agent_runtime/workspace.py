"""The files an agent sees: its own per conversation, /memories/ per user, and the sandbox when it has one.

The harness brings the tools (`FileSystem`, `Shell`); this module decides what is behind the paths.
"""

from __future__ import annotations

import logging
import posixpath
import re
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.workspaces import (
    CommandResult,
    FileEntry,
    LocalWorkspaceBackend,
    SupportsFilesystem,
    SupportsRealpath,
    Workspace,
    WorkspaceBackend,
    WorkspaceError,
    WorkspaceRef,
    WorkspaceUnavailableError,
)

from wallet_assistant.agent_runtime.config import AgentConfig, FilePermission
from wallet_assistant.agent_runtime.outside import outside
from wallet_assistant.agent_runtime.sandbox.base import GONE
from wallet_assistant.agent_runtime.state import FileStore
from wallet_assistant.config.settings import AgentSettings

log = logging.getLogger(__name__)
NOT_STARTED = "The sandbox could not be started. Do not try again."
OF_FILES = (FileNotFoundError, FileExistsError, IsADirectoryError, NotADirectoryError, PermissionError)
MEMORIES = "/memories"
MEMORY_FILE = f"{MEMORIES}/AGENTS.md"
WRITE_TOOLS = ("write_file", "edit_file", "create_directory")
LISTING_TOOLS = ("list_directory", "search_files", "find_files")
FILE_TOOLS = ("read_file", "file_info", *LISTING_TOOLS, *WRITE_TOOLS)


def _pattern(glob: str) -> re.Pattern[str]:
    """`*` stays within a folder, `**` does not."""
    parts = re.split(r"(\*\*/?|\*|\?)", glob)
    known = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]"}
    found = "".join(known.get(p, re.escape(p)) for p in parts)
    return re.compile(found + r"\Z" + (f"|{re.escape(glob[:-3])}\\Z" if glob.endswith("/**") else ""))


class FileRules:
    """The first rule that matches an operation and a path decides; without one it is allowed."""

    def __init__(self, permissions: list[FilePermission], work: str = "/") -> None:
        self._work = work
        self._rules = [(set(p.operations), [_pattern(x) for x in p.paths], p.mode) for p in permissions]
        self._asks_to_read = any("read" in p.operations and p.mode == "interrupt" for p in permissions)

    def mode(self, operation: str, path: str) -> str:
        for operations, patterns, mode in self._rules:
            if operation in operations and any(p.match(path) for p in patterns):
                return mode
        return "allow"

    def asks(self, tool: str, args: dict[str, Any]) -> bool:
        """Whether the user has to approve this call of a file tool."""
        if tool in LISTING_TOOLS and self._asks_to_read:
            return True  # its result may contain any file
        if tool not in FILE_TOOLS:
            return False
        path = posixpath.normpath(posixpath.join(self._work, str(args.get("path", ""))))
        return self.mode("write" if tool in WRITE_TOOLS else "read", path) == "interrupt"


class AgentFolder(WorkspaceBackend, SupportsFilesystem, SupportsRealpath):
    """A small file system in the database. An entry that ends with a slash is an empty folder."""

    def __init__(
        self,
        files: FileStore,
        thread_id: str,
        user_id: str,
        persistent: bool,
        rules: FileRules,
        limits: AgentSettings,
        folders: Mapping[str, Any],
    ) -> None:
        self._files, self._rules, self._persistent, self._limits = files, rules, persistent, limits
        self._folders = folders  # by path: those kept elsewhere
        self._thread, self._user = f"thread/{thread_id}", files.of_user(user_id)
        self._ref = WorkspaceRef(
            provider="wallet_assistant", id="files"
        )  # the same after a conversation branches

    @property
    def ref(self) -> WorkspaceRef:
        return self._ref

    async def working_dir(self) -> str:
        return "/"

    async def realpath(self, path: str) -> str:
        return posixpath.normpath(posixpath.join(await self.working_dir(), path))

    def _in_memories(self, path: str) -> bool:
        return self._persistent and (path + "/").startswith(MEMORIES + "/")

    def _folder(self, path: str) -> str | None:
        return next((f for f in self._folders if f"{path}/".startswith(f"{f}/")), None)

    def _ours(self, path: str) -> bool:
        """Whether the path is not in the sandbox."""
        return self._in_memories(path) or self._folder(path) is not None

    def _place(self, path: str) -> tuple[Any, str]:
        """Who keeps the file, and under which owner."""
        if folder := self._folder(path):
            return self._folders[folder], ""
        return self._files, self._user if self._in_memories(path) else self._thread

    def _check(self, operation: str, path: str) -> None:
        if self._rules.mode(operation, path) == "deny":
            raise PermissionError(f"permission denied: {operation} {path}")

    async def _paths(self, folder: str) -> dict[str, int]:
        found = await self._files.paths(self._thread)
        if self._persistent:
            found |= await self._files.paths(self._user)
        for path, kept in self._folders.items():
            if path.startswith(folder.rstrip("/") + "/") or self._folder(folder) == path:
                found |= await kept.paths("")
        start = folder.rstrip("/") + "/"
        return {
            p: n for p, n in found.items() if p.startswith(start) and self._rules.mode("read", p) != "deny"
        }

    async def read_bytes(self, path: str) -> bytes:
        self._check("read", path)
        files, owner = self._place(path)
        data = await files.read(owner, path)
        if data is None:
            if await self._is_folder(path):
                raise IsADirectoryError(path)
            raise FileNotFoundError(path)
        return data

    async def write_bytes(self, path: str, data: bytes) -> None:
        self._check("write", path)
        if await self._is_folder(path):
            raise IsADirectoryError(path)
        files, owner = self._place(path)
        if files is not self._files:
            return await files.write(owner, path, data)  # has limits of its own
        if len(data) > self._limits.max_file_kb * 1024:
            raise ValueError(f"a file may have at most {self._limits.max_file_kb} KB")
        existing = await self._files.paths(owner)
        if path not in existing and len(existing) >= self._limits.max_files:
            raise ValueError(f"there may be at most {self._limits.max_files} files; remove some first")
        await self._files.write(owner, path, data)

    async def _is_folder(self, path: str) -> bool:
        return (
            path == "/"
            or (self._persistent and path == MEMORIES)
            or path in self._folders
            or bool(await self._paths(path))
        )

    async def stat(self, path: str) -> FileEntry:
        self._check("read", path)
        files, owner = self._place(path)
        size = (await files.paths(owner)).get(path)
        if size is None and not await self._is_folder(path):
            raise FileNotFoundError(path)
        return FileEntry(name=posixpath.basename(path), path=path, is_dir=size is None, size=size)

    async def list_dir(self, path: str) -> Sequence[FileEntry]:
        if not await self._is_folder(path):
            raise FileNotFoundError(path)
        start, out = path.rstrip("/") + "/", {}
        for full, size in (await self._paths(path)).items():
            name, inside, _ = full.removeprefix(start).partition("/")
            if name:
                out[name] = FileEntry(
                    name=name, path=start + name, is_dir=bool(inside), size=None if inside else size
                )
        if path == "/" and self._persistent:
            out.setdefault("memories", FileEntry(name="memories", path=MEMORIES, is_dir=True, size=None))
        for f in self._folders if path == "/" else ():
            out.setdefault(f[1:], FileEntry(name=f[1:], path=f, is_dir=True, size=None))
        return [out[name] for name in sorted(out)]

    async def make_dir(self, path: str) -> None:
        self._check("write", path)
        if not await self._is_folder(path):
            files, owner = self._place(path)
            await files.write(owner, f"{path}/", b"")

    async def remove(self, path: str) -> None:
        self._check("write", path)
        if path in ("/", MEMORIES, *self._folders):
            raise ValueError("this folder cannot be removed")
        files, owner = self._place(path)
        if not await files.delete(owner, path):
            raise FileNotFoundError(path)

    async def exists(self, path: str) -> bool:
        files, owner = self._place(path)
        return path in await files.paths(owner) or await self._is_folder(path)


class SandboxedFolder(AgentFolder):
    """/memories/ and other kept folders from where they are, everything else from the conversation's sandbox."""

    def __init__(self, machine: Any, lost: Any, work: str, *args: Any) -> None:
        super().__init__(*args)
        self._machine, self._lost, self._work = machine, lost, work

    async def working_dir(self) -> str:
        return self._work

    @asynccontextmanager
    async def _inside(self) -> AsyncGenerator[Workspace]:
        """What goes wrong with the machine is a failed call that the model is told about, not the end of the run."""
        try:
            machine = await self._machine()
        except Exception as e:  # no key, no network, quota: the model can still answer without the sandbox
            log.exception("the sandbox could not be started")
            raise WorkspaceUnavailableError(NOT_STARTED) from e
        try:
            yield Workspace(machine)
        except (*OF_FILES, ValueError, WorkspaceError):
            raise
        except Exception as e:  # not repeated: a command may have done something before
            log.warning("a sandbox does not answer any more", exc_info=True)
            self._lost()
            raise WorkspaceUnavailableError(GONE) from e

    async def realpath(self, path: str) -> str:
        if self._ours(path):
            return posixpath.normpath(path)
        async with self._inside() as inside:
            return await inside.realpath(path)

    async def read_bytes(self, path: str) -> bytes:
        if self._ours(path):
            return await super().read_bytes(path)
        self._check("read", path)
        async with self._inside() as inside:
            return await inside.read_bytes(path)

    async def write_bytes(self, path: str, data: bytes) -> None:
        if self._ours(path):
            return await super().write_bytes(path, data)
        self._check("write", path)
        async with self._inside() as inside:
            await inside.write_bytes(path, data)

    async def stat(self, path: str) -> FileEntry:
        if self._ours(path):
            return await super().stat(path)
        self._check("read", path)
        async with self._inside() as inside:
            return await inside.stat(path)

    async def list_dir(self, path: str) -> Sequence[FileEntry]:
        if self._ours(path):
            return await super().list_dir(path)
        async with self._inside() as inside:
            found = await inside.list_dir(path)
        return [x for x in found if self._rules.mode("read", x.path) != "deny"]

    async def make_dir(self, path: str) -> None:
        if self._ours(path):
            return await super().make_dir(path)
        self._check("write", path)
        async with self._inside() as inside:
            await inside.make_dir(path)

    async def remove(self, path: str) -> None:
        if self._ours(path):
            return await super().remove(path)
        self._check("write", path)
        async with self._inside() as inside:
            await inside.remove(path)

    async def exists(self, path: str) -> bool:
        if self._ours(path):
            return await super().exists(path)
        async with self._inside() as inside:
            return await inside.exists(path)

    async def run(self, command: Any, **options: Any) -> CommandResult:
        try:
            async with self._inside() as inside:
                machine: Any = inside.backend
                return await machine.run(command, **options)
        except WorkspaceUnavailableError as e:
            return CommandResult(exit_code=1, stdout="", stderr=str(e))


class SkillFolder(LocalWorkspaceBackend):
    """Parts of the harness read the skills while the agent thinks, so this goes through outside.py."""

    async def _reach(self, name: str, kind: Any, *args: Any) -> Any:
        method = getattr(super(), name)
        return await outside(f"skills: {name}", kind, lambda: method(*args))

    async def working_dir(self) -> str:
        return await self._reach("working_dir", str)

    async def realpath(self, path: str) -> str:
        return await self._reach("realpath", str, path)

    async def read_bytes(self, path: str) -> bytes:
        return await self._reach("read_bytes", bytes, path)

    async def stat(self, path: str) -> FileEntry:
        async def look() -> FileEntry | None:
            try:
                return await found(path)
            except FileNotFoundError:  # usual, so it is no error for Temporal
                return None

        found = super().stat
        entry = await outside("skills: stat", FileEntry | None, look)
        if entry is None:
            raise FileNotFoundError(path)
        return entry

    async def list_dir(self, path: str) -> Sequence[FileEntry]:
        return await self._reach("list_dir", list[FileEntry], path)

    async def exists(self, path: str) -> bool:
        return await self._reach("exists", bool, path)


class AgentWorkspace(AbstractCapability[Any]):
    """Gives a run its files."""

    def __init__(
        self,
        files: FileStore,
        config: AgentConfig,
        limits: AgentSettings,
        sandbox: Any = None,
        skills: Sequence[Path] = (),
        folders: Any = None,
    ) -> None:
        self._folders = folders  # called with the agent and the run
        self._files, self._limits, self._sandbox, self._skills = files, limits, sandbox, skills
        self._persistent, self.rules = (
            config.files == "persistent",
            FileRules(config.file_permissions, sandbox.work if sandbox else "/"),
        )

    def get_workspace(self, ctx: Any, *, ref: Any) -> WorkspaceBackend | None:
        run = ctx.deps.run
        about = (
            self._files,
            run.thread_id,
            run.user_id,
            self._persistent,
            self.rules,
            self._limits,
            self._folders(run) if self._folders else {},
        )
        if self._sandbox:
            return SandboxedFolder(
                lambda: self._sandbox.open(run.thread_id, self._skills),
                lambda: self._sandbox.lost(run.thread_id),
                self._sandbox.work,
                *about,
            )
        return AgentFolder(*about)
