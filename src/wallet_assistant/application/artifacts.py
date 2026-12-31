"""Folders of an agent that are kept elsewhere: /artifacts in the file storage, /knowledge from the knowledge bases."""

from __future__ import annotations

import mimetypes
import re
from collections.abc import Callable
from typing import Any

from wallet_assistant.application.knowledge import KnowledgeService
from wallet_assistant.application.ports import ObjectStorage, RunContext, UnitOfWork, UowFactory
from wallet_assistant.application.runs import user_of
from wallet_assistant.domain.errors import NotFound
from wallet_assistant.domain.models import Artifact, Document, Principal, now

ARTIFACTS, KNOWLEDGE = "/artifacts", "/knowledge"


class ArtifactService:
    """Files belong to the conversation in which they were made and go with it."""

    def __init__(self, uow: UowFactory, storage: ObjectStorage, settings: Callable[[], Any]) -> None:
        """`settings` answers with the section `agents`, which may change while the application runs."""
        self._uow, self._storage, self._settings = uow, storage, settings

    async def list(
        self, principal: Principal, thread_id: str | None, limit: int, after: Any = None
    ) -> list[Artifact]:
        where: dict[str, Any] = {"thread_id": thread_id} if thread_id else {}
        async with self._uow() as uow:
            return await uow.artifacts.find(limit=limit, after=after, user_id=user_of(principal), **where)

    async def content(self, principal: Principal, artifact_id: str) -> tuple[Artifact, bytes]:
        async with self._uow() as uow:
            found = await uow.artifacts.get(artifact_id, user_id=user_of(principal))
        if not found:
            raise NotFound("artifact not found")
        return found, await self._storage.get(found.storage_key)

    async def delete(self, principal: Principal, artifact_id: str) -> None:
        async with self._uow() as uow:
            found = await uow.artifacts.get(artifact_id, user_id=user_of(principal))
            if not found:
                raise NotFound("artifact not found")
            await self.remove(uow, id=found.id)
            await uow.commit()

    async def remove(self, uow: UnitOfWork, **where: Any) -> None:
        """The bytes go first: if that fails, the rows still say what is left."""
        while batch := await uow.artifacts.find(limit=100, **where):
            for x in batch:
                await self._storage.delete(x.storage_key)
            await uow.artifacts.delete(id=[x.id for x in batch])

    async def copy(self, user_id: str, source: str, target: str) -> None:
        """For a conversation that branches off."""
        folder = ArtifactFolder(self, user_id, target)
        async with self._uow() as uow:
            found = await uow.artifacts.find(limit=self._settings().max_artifacts, thread_id=source)
        for x in found:
            await folder.write("", ARTIFACTS + x.path, await self._storage.get(x.storage_key))


class ArtifactFolder:
    """The files of one conversation, with the interface of the agent's other files. `owner` is not needed: it is always the same."""

    readonly = False

    def __init__(self, service: ArtifactService, user_id: str, thread_id: str) -> None:
        self._user, self._thread = user_id, thread_id
        self._uow, self._storage, self._settings, self._service = (
            service._uow,
            service._storage,
            service._settings,
            service,
        )

    async def _find(self, path: str) -> Artifact | None:
        async with self._uow() as uow:
            return next(
                iter(
                    await uow.artifacts.find(
                        limit=1, thread_id=self._thread, path=path.removeprefix(ARTIFACTS)
                    )
                ),
                None,
            )

    async def paths(self, owner: str = "") -> dict[str, int]:
        async with self._uow() as uow:
            found = await uow.artifacts.find(limit=self._settings().max_artifacts, thread_id=self._thread)
        return {ARTIFACTS + x.path: x.size for x in found}

    async def read(self, owner: str, path: str) -> bytes | None:
        found = await self._find(path)
        return await self._storage.get(found.storage_key) if found else None

    async def write(self, owner: str, path: str, data: bytes) -> None:
        s, name = self._settings(), path.removeprefix(ARTIFACTS)
        if name.endswith("/"):
            return  # a folder is there once it holds a file
        if len(data) > s.max_artifact_mb * 2**20:
            raise ValueError(f"a file in {ARTIFACTS} may have at most {s.max_artifact_mb:g} MB")
        kind = mimetypes.guess_type(name)[0] or "application/octet-stream"
        async with self._uow() as uow:
            await uow.lock(f"artifacts:{self._thread}")
            old = next(iter(await uow.artifacts.find(limit=1, thread_id=self._thread, path=name)), None)
            if not old and await uow.artifacts.count(thread_id=self._thread) >= s.max_artifacts:
                raise ValueError(
                    f"there may be at most {s.max_artifacts} files in {ARTIFACTS}; remove some first"
                )
            new = old or await uow.artifacts.add(Artifact(self._user, self._thread, name, kind, len(data)))
            await self._storage.put(new.storage_key, data, kind)
            if old:
                await uow.artifacts.cas(old.id, {}, size=len(data), updated_at=now())
            await uow.commit()

    async def delete(self, owner: str, path: str | None = None) -> int:
        known = [
            p for p in await self.paths() if path is None or p == path or p.startswith(f"{path.rstrip('/')}/")
        ]
        async with self._uow() as uow:
            for p in known:
                await self._service.remove(uow, thread_id=self._thread, path=p.removeprefix(ARTIFACTS))
            await uow.commit()
        return len(known)


class KnowledgeFolder:
    """The documents of the agent's knowledge bases as text, one folder for each. Only those that the user may read."""

    readonly = True

    def __init__(self, knowledge: KnowledgeService, run: RunContext, note: bool = False) -> None:
        self._knowledge, self._run, self._note = knowledge, run, note
        self._known: dict[str, Document] | None = None

    async def _documents(self) -> dict[str, Document]:
        if self._known is None:
            self._known = {}
            for base, doc in await self._knowledge.texts_of(
                list(self._run.knowledge_base_ids), self._run.groups
            ):
                names = [
                    re.sub(r"[^\w.() -]+", "_", x).strip(". ") or "_"
                    for x in (base, *(doc.path or doc.filename).split("/"))
                ]
                path = "/".join((KNOWLEDGE, *names))
                self._known[path if path not in self._known else f"{path} ({doc.id[:8]})"] = doc
        return self._known

    async def paths(self, owner: str = "") -> dict[str, int]:
        return dict.fromkeys(await self._documents(), 0)  # the size of the text is known only once it is read

    async def read(self, owner: str, path: str) -> bytes | None:
        doc = (await self._documents()).get(path)
        if not doc:
            return None
        if self._note:
            await self._run.exposure.note()
        return (await self._knowledge.text(doc)).encode()

    async def write(self, owner: str, path: str, data: bytes) -> None:
        raise PermissionError(f"{KNOWLEDGE} can only be read")

    async def delete(self, owner: str, path: str | None = None) -> int:
        raise PermissionError(f"{KNOWLEDGE} can only be read")


def folders_for(
    artifacts: ArtifactService, knowledge: KnowledgeService
) -> Callable[[Any, RunContext, bool], dict[str, Any]]:
    """What an agent gets besides its own files. The flag says whether what stands in documents is text of strangers."""

    def of(config: Any, run: RunContext, strangers: bool) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if config.artifacts and not run.ephemeral:
            out[ARTIFACTS] = ArtifactFolder(artifacts, run.user_id, run.thread_id)
        if config.knowledge_files:
            out[KNOWLEDGE] = KnowledgeFolder(knowledge, run, strangers)
        return out

    return of
