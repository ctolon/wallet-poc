"""Saved agent steps in a folder: a folder for each conversation, a file for each step."""

from __future__ import annotations

import asyncio
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from wallet_assistant.adapters.files import write_file
from wallet_assistant.adapters.persistence.checkpoints import Checkpoint
from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.domain.models import new_id, now


def _name(text: str) -> str:
    """Any id as the name of a file. Never empty and never a dot."""
    return "=" + quote(text, safe="")


class CheckpointFolder:
    """The same methods as CheckpointStore. A file starts with a line that says what it is; the content is encrypted."""

    def __init__(self, root: Path, cipher: Cipher) -> None:
        self._root, self._cipher = root, cipher

    def _steps(self, thread_id: str) -> list[tuple[Path, dict[str, Any]]]:
        """Newest first."""
        out = []
        for file in sorted((self._root / _name(thread_id)).glob("*.step"), reverse=True):
            try:
                with file.open(encoding="utf-8") as f:
                    out.append((file, json.loads(f.readline())))
            except FileNotFoundError:  # tidied up in between
                continue
        return out

    async def save(
        self, thread_id: str, run_id: str, messages: list[Any], pending: Any = None, scope: str = ""
    ) -> None:
        head = json.dumps({"id": new_id(), "created_at": now().isoformat(), "run_id": run_id, "scope": scope})
        data = f"{head}\n{self._cipher.encrypt({'messages': messages, 'pending': pending})}".encode()

        def write() -> None:
            folder = self._root / _name(thread_id)
            newest = max((int(f.stem) for f in folder.glob("*.step")), default=0)
            while not write_file(
                folder / f"{newest + 1:012}.step", data, new=True
            ):  # subagents save at the same time
                newest += 1

        await asyncio.to_thread(write)

    async def latest(self, thread_id: str, scope: str = "", run_id: str | None = None) -> Checkpoint | None:
        found = await self.list(thread_id, 1, scope, run_id)
        return found[0] if found else None

    async def list(
        self, thread_id: str, limit: int, scope: str = "", run_id: str | None = None
    ) -> list[Checkpoint]:
        """Newest first."""

        def read() -> list[Checkpoint]:  # type: ignore[valid-type]
            chosen = [
                (f, h)
                for f, h in self._steps(thread_id)
                if h["scope"] == scope and run_id in (None, h["run_id"])
            ]
            out = []
            for file, head in chosen[:limit]:
                content = self._cipher.decrypt(file.read_text(encoding="utf-8").partition("\n")[2])
                out.append(
                    Checkpoint(
                        head["id"], datetime.fromisoformat(head["created_at"]), head["run_id"], **content
                    )
                )
            return out

        return await asyncio.to_thread(read)

    async def runs(self, thread_id: str) -> list[str]:  # type: ignore[valid-type]
        """Ids of the runs that left a step, oldest first."""
        steps = await asyncio.to_thread(self._steps, thread_id)
        return [*dict.fromkeys(h["run_id"] for _, h in reversed(steps) if h["scope"] == "")]

    async def save_state(self, thread_id: str, state_id: str, state: str) -> None:
        file = self._root / _name(thread_id) / f"{_name(state_id)}.state"
        await asyncio.to_thread(write_file, file, self._cipher.encrypt(state).encode())

    async def state(self, thread_id: str, state_id: str) -> str | None:
        file = self._root / _name(thread_id) / f"{_name(state_id)}.state"
        try:
            return self._cipher.decrypt(await asyncio.to_thread(file.read_text, encoding="utf-8"))
        except FileNotFoundError:
            return None

    async def tidy(self, thread_id: str, run_id: str) -> None:
        """After a run: drop what only an unfinished one needs, and all but the last step of earlier runs."""

        def remove() -> None:
            seen = set[str]()
            for file, head in self._steps(thread_id):
                last = head["scope"] == "" and head["run_id"] not in seen
                if head["scope"] == "":
                    seen.add(head["run_id"])
                if head["scope"] or not (last or head["run_id"] == run_id):
                    file.unlink(missing_ok=True)
            for file in (self._root / _name(thread_id)).glob("*.state"):
                file.unlink(missing_ok=True)

        await asyncio.to_thread(remove)

    async def delete(self, thread_id: str) -> None:
        await asyncio.to_thread(shutil.rmtree, self._root / _name(thread_id), True)
