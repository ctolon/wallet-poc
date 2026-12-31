"""The state of LangGraph in a folder: a folder for each flow, a file for each step."""

from __future__ import annotations

import asyncio
import hashlib
import json
import shutil
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
    get_checkpoint_metadata,
    writes_sort_key,
)

from wallet_assistant.adapters.files import write_file
from wallet_assistant.adapters.persistence.crypto import Cipher


def _name(text: str) -> str:
    """Any id as the name of a folder, which `_id` turns back. Never empty and never a dot."""
    return "=" + quote(text, safe="")


def _id(name: str) -> str:
    return unquote(name[1:])


def _pack(head: dict[str, Any], body: bytes) -> bytes:
    return json.dumps(head, ensure_ascii=False).encode() + b"\n" + body


def _unpack(file: Path) -> tuple[dict[str, Any], bytes]:
    head, _, body = file.read_bytes().partition(b"\n")
    return json.loads(head), body


def renewed(data: bytes, cipher: Cipher) -> bytes | None:
    """The content of a file with the current key; None when it has it already."""
    line, _, body = data.partition(b"\n")
    head = json.loads(line)
    plain, _, name = head["type"].partition("+")
    if name == cipher.name:
        return None
    name, sealed = cipher.lock(cipher.unlock(name, body) if name else body)
    return _pack({**head, "type": f"{plain}+{name}"}, sealed)


class FolderSaver(BaseCheckpointSaver[int]):
    """`<flow>/<namespace>/<step>.step`, and `<step>.<task>.<n>.write` for what a step has done so far.

    Only the asynchronous methods are there. Ids of steps grow with time, so sorting names sorts steps. One process works
    on a flow at a time, which the lease of the run makes sure of.
    """

    def __init__(self, root: Path, serde: Any = None) -> None:
        super().__init__(serde=serde)
        self._root = root

    def _folder(self, config: RunnableConfig) -> Path:
        c = config.get("configurable", {})
        return self._root / _name(str(c["thread_id"])) / _name(c.get("checkpoint_ns", ""))

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        c, (kind, body) = config.get("configurable", {}), self.serde.dumps_typed(checkpoint)
        head = {
            "type": kind,
            "parent": c.get("checkpoint_id"),
            "metadata": get_checkpoint_metadata(config, metadata),
        }
        file = self._folder(config) / f"{_name(checkpoint['id'])}.step"
        await asyncio.to_thread(write_file, file, _pack(head, body))
        return _at(c["thread_id"], c.get("checkpoint_ns", ""), checkpoint["id"])

    async def aput_writes(
        self, config: RunnableConfig, writes: Sequence[tuple[str, Any]], task_id: str, task_path: str = ""
    ) -> None:
        folder, step = self._folder(config), _name(str(config.get("configurable", {})["checkpoint_id"]))
        task, files = hashlib.sha256(task_id.encode()).hexdigest()[:32], list[tuple[Path, bytes, bool]]()
        for n, (channel, value) in enumerate(writes):
            kind, body = self.serde.dumps_typed(value)
            at = WRITES_IDX_MAP.get(channel, n)
            head = {"type": kind, "channel": channel, "task": task_id, "path": task_path, "n": at}
            # The result of a task counts once; an error or an interrupt replaces the one before.
            files.append(
                (folder / f"{step}.{task}.{at}.write", _pack(head, body), channel not in WRITES_IDX_MAP)
            )

        def save() -> None:
            for file, data, new in files:
                write_file(file, data, new=new)

        await asyncio.to_thread(save)

    def _load(self, file: Path) -> CheckpointTuple | None:
        try:
            head, body = _unpack(file)
            found = [_unpack(f) for f in file.parent.glob(f"{file.stem}.*.write")]
        except FileNotFoundError:  # deleted in between
            return None
        found.sort(key=lambda w: writes_sort_key(w[0]["path"], w[0]["task"], w[0]["n"]))
        thread, ns = _id(file.parent.parent.name), _id(file.parent.name)
        return CheckpointTuple(
            _at(thread, ns, _id(file.stem)),
            self.serde.loads_typed((head["type"], body)),
            head["metadata"],
            _at(thread, ns, head["parent"]) if head["parent"] else None,
            [(h["task"], h["channel"], self.serde.loads_typed((h["type"], b))) for h, b in found],
        )

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        def find() -> CheckpointTuple | None:
            folder = self._folder(config)
            if step := get_checkpoint_id(config):
                return self._load(folder / f"{_name(step)}.step")
            newest = max(folder.glob("*.step"), key=lambda f: f.name, default=None)
            return self._load(newest) if newest else None

        return await asyncio.to_thread(find)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        c = config.get("configurable", {}) if config else {}
        thread = _name(str(c["thread_id"])) if "thread_id" in c else "*"
        ns = _name(c["checkpoint_ns"]) if "checkpoint_ns" in c else "*"
        only, until = (
            get_checkpoint_id(config) if config else None,
            get_checkpoint_id(before) if before else None,
        )

        def files() -> list[Path]:
            found = [
                f
                for f in self._root.glob(f"{thread}/{ns}/*.step")
                if (not only or _id(f.stem) == only) and (not until or _id(f.stem) < until)
            ]
            return sorted(found, key=lambda f: f.name, reverse=True)

        for file in await asyncio.to_thread(files):
            if limit is not None and limit <= 0:
                return
            step = await asyncio.to_thread(self._load, file)
            if step and all(step.metadata.get(k) == v for k, v in (filter or {}).items()):
                limit = limit - 1 if limit is not None else None
                yield step

    async def adelete_thread(self, thread_id: str) -> None:
        await asyncio.to_thread(shutil.rmtree, self._root / _name(str(thread_id)), True)


def _at(thread_id: Any, ns: str, step: str) -> RunnableConfig:
    return {"configurable": {"thread_id": thread_id, "checkpoint_ns": ns, "checkpoint_id": step}}
