"""The files of agents in ordinary folders. Without encryption you can open them with any editor."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import shutil
from datetime import datetime
from pathlib import Path

from wallet_assistant.adapters.files import TEMPORARY, write_file
from wallet_assistant.adapters.persistence.crypto import Cipher

SEALED = b"\0sealed "


class AgentFolder:
    """`owner` says whose files they are, such as the result of `of_user`; each owner is a folder."""

    def __init__(self, root: Path, cipher: Cipher | None) -> None:
        self._root, self._cipher = root.resolve(), cipher if cipher and cipher.name else None

    @staticmethod
    def of_user(user_id: str) -> str:
        return f"user/{hashlib.sha256(user_id.encode()).hexdigest()}"

    def _path(self, owner: str, path: str = "") -> Path:
        """Paths come from a model, so everything that is not a plain name is refused."""
        folder = self._root / owner
        names = path.strip("/").split("/") if path.strip("/") else []
        if any(
            n in ("", ".", "..") or n.startswith(TEMPORARY) or "\0" in n or len(n.encode()) > 200
            for n in names
        ):
            raise ValueError("a name in this path is empty, too long or reserved")
        found = folder.joinpath(*names)
        if not folder.resolve().is_relative_to(self._root) or not found.resolve().is_relative_to(
            folder.resolve()
        ):
            raise ValueError("the path leaves its folder")
        return found

    def sealed(self, data: bytes) -> bytes:
        if not self._cipher:
            return data
        return (
            SEALED
            + f"{len(data)}\n".encode()
            + self._cipher.encrypt(base64.b64encode(data).decode()).encode()
        )

    def opened(self, data: bytes) -> bytes:
        if not data.startswith(SEALED):  # written without encryption, or by a person
            return data
        if not self._cipher:
            raise ValueError("this file is encrypted, and persistence.encrypt_files is off")
        return base64.b64decode(self._cipher.decrypt(data.partition(b"\n")[2].decode()))

    async def paths(self, owner: str) -> dict[str, int]:
        """Size of every file by path. An empty folder is a path that ends with a slash."""

        def look() -> dict[str, int]:
            top, out = self._path(owner), {}
            for folder, folders, names in os.walk(top):
                here = f"/{Path(folder).relative_to(top).as_posix()}/".replace("/./", "/")
                files = [f for f in names if not f.startswith(TEMPORARY)]
                if not folders and not files and here != "/":
                    out[here] = 0
                for name in files:
                    file = Path(folder, name)
                    try:
                        with file.open("rb") as f:
                            start = f.read(64)
                        sealed = start.startswith(SEALED)
                        out[here + name] = (
                            int(start[len(SEALED) :].partition(b"\n")[0]) if sealed else file.stat().st_size
                        )
                    except FileNotFoundError:  # deleted while looking
                        continue
            return dict(sorted(out.items()))

        return await asyncio.to_thread(look)

    async def read(self, owner: str, path: str) -> bytes | None:
        def load() -> bytes | None:
            file = self._path(owner, path)
            return self.opened(file.read_bytes()) if file.is_file() else None

        return await asyncio.to_thread(load)

    async def write(self, owner: str, path: str, data: bytes) -> None:
        def save() -> None:
            target = self._path(owner, path)
            try:
                if path.endswith("/"):
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    write_file(target, self.sealed(data))
            except (IsADirectoryError, NotADirectoryError, FileExistsError):
                raise ValueError("a file and a folder cannot have the same name") from None

        await asyncio.to_thread(save)

    async def delete(self, owner: str, path: str | None = None) -> int:
        """Remove one file or folder, or everything. Says how many files that were."""

        def remove() -> int:
            target = self._path(owner, path or "")
            if target.is_file():
                target.unlink()
                return 1
            if not target.is_dir():
                return 0
            count = sum(
                len([f for f in files if not f.startswith(TEMPORARY)]) for _, _, files in os.walk(target)
            )
            shutil.rmtree(target, ignore_errors=True)
            return max(count, 1 if path else 0)

        return await asyncio.to_thread(remove)

    async def purge(self, before: datetime) -> int:
        """Files of users that nobody has changed since."""

        def remove() -> int:
            old = [
                f
                for f in (self._root / "user").rglob("*")
                if f.is_file() and f.stat().st_mtime < before.timestamp()
            ]
            for f in old:
                f.unlink(missing_ok=True)
            return len(old)

        return await asyncio.to_thread(remove)
