"""Files, knowledge bases, indexing and retrieval."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import timedelta
from typing import Any

from wallet_assistant.application.audit import Audit
from wallet_assistant.application.passages import split
from wallet_assistant.application.ports import (
    Among,
    Chunk,
    Embedder,
    ObjectStorage,
    PassageSearch,
    Reader,
    Reranker,
    SearchHit,
    UnitOfWork,
    UowFactory,
    VectorStore,
)
from wallet_assistant.application.runs import user_of
from wallet_assistant.domain.errors import Conflict, Forbidden, NotFound, PayloadTooLarge, ValidationFailed
from wallet_assistant.domain.models import (
    Document,
    KnowledgeBase,
    OutboxMessage,
    Principal,
    Scope,
    StoredFile,
    allowed,
    new_id,
    now,
)

log = logging.getLogger(__name__)
DOCUMENT_JOB = "document.index"
LEASE = timedelta(minutes=10)
REQUEUE = timedelta(minutes=2)


WAYS = {
    "hybrid": frozenset({"vector", "words"}),
    "vector": frozenset({"vector"}),
    "words": frozenset({"words"}),
}
OPERATORS = ("gt", "gte", "lt", "lte", "not", "prefix")
FIELD = re.compile(r"[\w.-]{1,64}")


def check_filter(given: Mapping[str, Any]) -> None:
    """Such as {"team": "sales", "year": {"gte": 2025}, "kind": ["price", "offer"]}: all fields have to fit, one value of a list is enough."""

    def simple(v: Any) -> bool:
        return isinstance(v, str | int | float) and len(str(v)) <= 1000

    def values(v: Any) -> bool:
        return simple(v) or (isinstance(v, list) and 0 < len(v) <= 100 and all(map(simple, v)))

    if len(given) > 20:
        raise ValidationFailed("a filter can have 20 fields")
    for name, wanted in given.items():
        if not FIELD.fullmatch(name):
            raise ValidationFailed("a field of a filter has letters, digits, `_`, `-` and `.`")
        if not isinstance(wanted, Mapping):
            fits = values(wanted)
        else:
            fits = bool(wanted) and all(
                op in OPERATORS
                and (
                    values(v)
                    if op == "not"
                    else isinstance(v, str)
                    if op == "prefix"
                    else simple(v) and not isinstance(v, bool)
                )
                for op, v in wanted.items()
            )
        if not fits:
            raise ValidationFailed(
                f"the filter for '{name}' needs a value, a list of values, or {', '.join(OPERATORS)}"
            )


def fused(*rankings: tuple[list[SearchHit], float], constant: int = 60) -> list[SearchHit]:
    """Reciprocal rank fusion: scores of different searches cannot be compared, places can."""
    return _summed(
        (h, weight / (constant + place)) for hits, weight in rankings for place, h in enumerate(hits, 1)
    )


def scored(*rankings: tuple[list[SearchHit], float]) -> list[SearchHit]:
    """Adds up scores after bringing each list to 0..1."""
    points = list[tuple[SearchHit, float]]()
    for hits, weight in rankings:
        low, high = min((h.score for h in hits), default=0), max((h.score for h in hits), default=0)
        points += [(h, weight * ((h.score - low) / (high - low) if high > low else 1)) for h in hits]
    return _summed(points)


def _summed(points: Iterable[tuple[SearchHit, float]]) -> list[SearchHit]:
    total, found = dict[tuple[str, str], float](), dict[tuple[str, str], SearchHit]()
    for hit, value in points:
        key = (hit.document_id, hit.text)
        found.setdefault(key, hit)
        total[key] = total.get(key, 0) + value
    return [replace(found[k], score=total[k]) for k in sorted(total, key=lambda k: -total[k])]


class KnowledgeService:
    def __init__(
        self, uow: UowFactory, storage: ObjectStorage, vectors: VectorStore, embedder: Embedder, words: PassageSearch, reader: Reader, audit: Audit,
        settings: Callable[[], Any], max_file_bytes: int, max_attempts: int, wait: Callable[[int], float], reranker: Reranker | None = None, candidates: int = 30,
    ) -> None:  # fmt: skip
        """`settings` answers with the section `knowledge`, which may change while the application runs."""
        self._uow, self.storage, self._vectors, self._embedder, self._words, self._reader = (
            uow,
            storage,
            vectors,
            embedder,
            words,
            reader,
        )
        self._audit, self._settings, self.max_file_bytes, self._max_attempts = (
            audit,
            settings,
            max_file_bytes,
            max_attempts,
        )
        self._wait = wait
        self._reranker, self._candidates = reranker, candidates
        self._owner = new_id()

    # --- files ---

    @staticmethod
    def _file_owner(principal: Principal) -> str:
        if principal.user_id:
            return f"user:{principal.user_id}"
        if principal.has(Scope.KNOWLEDGE_WRITE):
            return "institution"
        return f"user:{user_of(principal)}"

    async def upload(self, principal: Principal, filename: str, data: bytes) -> StoredFile:
        return await self.store(
            self._file_owner(principal), filename.replace("\\", "/").rsplit("/", 1)[-1], data
        )

    def check_type(self, name: str) -> str:
        suffix, types = "." + name.rsplit(".", 1)[-1].lower() if "." in name else "", self._reader.types
        if suffix not in types:
            raise ValidationFailed(f"unsupported file type; use one of {', '.join(types)}")
        return types[suffix]

    def check_size(self, size: int) -> None:
        if size > self.max_file_bytes:
            raise PayloadTooLarge(f"files can be at most {self.max_file_bytes // 2**20} MB")

    async def store(self, owner: str, name: str, data: bytes) -> StoredFile:
        content_type = self.check_type(name)
        self.check_size(len(data))
        starts = {"pdf": b"%PDF", "docx": b"PK", "pptx": b"PK", "xlsx": b"PK"}.get(
            name.rsplit(".", 1)[-1].lower(), b""
        )
        if not data or not data.startswith(starts):
            raise ValidationFailed("the file content does not match its type")
        stored = StoredFile(owner, name[-200:], content_type, len(data), hashlib.sha256(data).hexdigest())
        await self.storage.put(stored.storage_key, data, stored.content_type)
        async with self._uow() as uow:
            await uow.files.add(stored)
            await uow.commit()
        return stored

    async def file(self, principal: Principal, file_id: str) -> StoredFile:
        async with self._uow() as uow:
            found = await uow.files.get(file_id, owner=self._file_owner(principal))
        if not found:
            raise NotFound("file not found")
        return found

    async def content(self, principal: Principal, file_id: str) -> tuple[StoredFile, bytes]:
        stored = await self.file(principal, file_id)
        return stored, await self.storage.get(stored.storage_key)

    async def delete_file(self, principal: Principal, file_id: str) -> None:
        stored = await self.file(principal, file_id)
        async with self._uow() as uow:
            if await uow.documents.find(limit=1, file_id=file_id):
                raise Conflict("the file is used by a knowledge base document")
            # Content goes first: if a step fails the reference is still there and the call can be repeated.
            await self.storage.delete(stored.storage_key)
            await uow.files.delete(id=file_id)
            await uow.commit()

    def _check_search(self, search: Mapping[str, Any]) -> None:
        if self._settings().encrypt_passages and search.get("search", "vector") != "vector":
            raise ValidationFailed(
                "passages are encrypted here (knowledge.encrypt_passages), so only `search: vector` works"
            )

    # --- knowledge bases ---

    async def create_kb(
        self, principal: Principal, name: str, description: str, allowed_groups: list[str] | None = None, chunks: dict[str, Any] | None = None,
        search: dict[str, Any] | None = None,
    ) -> KnowledgeBase:  # fmt: skip
        self._check_search(search or {})
        async with self._uow() as uow:
            kb = await uow.knowledge_bases.add(
                KnowledgeBase(name, description, allowed_groups or [], chunks or {}, search or {})
            )
            await self._audit.record(
                uow, principal.subject, "knowledge_base.created", f"kb:{kb.id}", name=name
            )
            await uow.commit()
        return kb

    async def kbs(self, limit: int, after: Any = None) -> list[KnowledgeBase]:
        async with self._uow() as uow:
            return await uow.knowledge_bases.find(limit=limit, after=after)

    async def kb(self, kb_id: str) -> KnowledgeBase:
        async with self._uow() as uow:
            found = await uow.knowledge_bases.get(kb_id)
        if not found:
            raise NotFound("knowledge base not found")
        return found

    async def patch_kb(self, principal: Principal, kb_id: str, **changes: Any) -> KnowledgeBase:
        self._check_search(changes.get("search") or {})
        async with self._uow() as uow:
            found = await uow.knowledge_bases.cas(kb_id, {}, **changes)
            if not found:
                raise NotFound("knowledge base not found")
            await self._audit.record(
                uow,
                principal.subject,
                "knowledge_base.updated",
                f"kb:{kb_id}",
                fields=", ".join(sorted(changes)),
            )
            await uow.commit()
        return found

    async def reindex(self, principal: Principal, kb_id: str) -> int:
        """Read, cut and embed every document again. Until a document's turn comes, it is found as before."""
        await self.kb(kb_id)
        count, after = 0, None
        async with self._uow() as uow:
            while batch := await uow.documents.find(limit=500, after=after, knowledge_base_id=kb_id):
                after = (batch[-1].created_at, batch[-1].id)
                for doc in batch:
                    if doc.status in ("ready", "failed") and await uow.documents.cas(
                        doc.id,
                        {"status": doc.status},
                        status="queued",
                        attempt=0,
                        error=None,
                        lease_until=now() + REQUEUE,
                    ):
                        await uow.outbox.add(OutboxMessage(DOCUMENT_JOB, doc.id))
                        count += 1
            await self._audit.record(
                uow, principal.subject, "knowledge_base.reindexed", f"kb:{kb_id}", documents=count
            )
            await uow.commit()
        return count

    async def delete_kb(self, principal: Principal, kb_id: str) -> None:
        await self.kb(kb_id)
        await self._vectors.delete(kb_id)
        async with self._uow() as uow:  # what a source brought is nobody's upload, so it goes as well
            while synced := await uow.documents.find(limit=100, knowledge_base_id=kb_id, source__ne=None):
                await self._drop(uow, synced)
            await uow.knowledge_bases.delete(id=kb_id)  # documents cascade
            await self._audit.record(uow, principal.subject, "knowledge_base.deleted", f"kb:{kb_id}")
            await uow.commit()
        await self._vectors.delete(kb_id)  # again, for chunks an indexing job added in between

    async def add_document(
        self,
        principal: Principal,
        kb_id: str,
        file_id: str,
        metadata: dict[str, Any] | None = None,
        allowed_groups: list[str] | None = None,
    ) -> Document:
        await self.kb(kb_id)
        stored = await self.file(principal, file_id)
        if stored.owner != "institution":
            # A knowledge base is read by every user, so nobody's own upload may end up in one.
            raise Forbidden("only files uploaded by the institution can be added to a knowledge base")
        document = await self.put(
            kb_id, stored, name=stored.filename, metadata=metadata, allowed_groups=allowed_groups
        )
        async with self._uow() as uow:
            await self._audit.record(
                uow, principal.subject, "document.added", f"document:{document.id}", kb=kb_id
            )
            await uow.commit()
        return document

    async def put(
        self, kb_id: str, stored: StoredFile, *, name: str, source: str | None = None, version: str | None = None, old: Document | None = None,
        metadata: dict[str, Any] | None = None, allowed_groups: list[str] | None = None,
    ) -> Document:  # fmt: skip
        """Queue a file for indexing. With `old`, it is the new content of that document, which is found as before until then."""
        about = {"metadata": metadata or {}, "allowed_groups": allowed_groups or []}
        async with self._uow() as uow:
            if old:
                document = await uow.documents.cas(
                    old.id, {"status": old.status, "version": old.version}, file_id=stored.id, version=version, status="queued", attempt=0, error=None,
                    lease_owner=None, lease_until=None, created_at=now(), **about,
                )  # fmt: skip
                if not document:
                    raise Conflict("the document was changed by someone else")
            else:
                document = await uow.documents.add(
                    Document(
                        kb_id,
                        stored.id,
                        name[-200:],
                        source=source,
                        path=name if source else None,
                        version=version,
                        **about,
                    )
                )
            await uow.outbox.add(OutboxMessage(DOCUMENT_JOB, document.id))
            await uow.commit()
        if old:
            await self._delete_file(old.file_id)
        return document

    async def of_source(self, source: str) -> list[Document]:
        out, after = list[Document](), None
        async with self._uow() as uow:
            while batch := await uow.documents.find(limit=1000, after=after, source=source):
                out += batch
                after = (batch[-1].created_at, batch[-1].id)
        return out

    async def remove(self, doc: Document) -> None:
        """A document of a source, with its file."""
        await self._vectors.delete(doc.knowledge_base_id, doc.id)
        async with self._uow() as uow:
            await self._drop(uow, [doc])
            await uow.commit()
        await self._vectors.delete(doc.knowledge_base_id, doc.id)

    async def _drop(self, uow: UnitOfWork, docs: list[Document]) -> None:
        await uow.documents.delete(id=[d.id for d in docs])
        for d in docs:
            await self.storage.delete(StoredFile("", "", "", 0, "", id=d.file_id).storage_key)
        await uow.files.delete(id=[d.file_id for d in docs])

    async def _delete_file(self, file_id: str) -> None:
        await self.storage.delete(StoredFile("", "", "", 0, "", id=file_id).storage_key)
        async with self._uow() as uow:
            await uow.files.delete(id=file_id)
            await uow.commit()

    async def documents(self, kb_id: str, limit: int, after: Any = None) -> list[Document]:
        await self.kb(kb_id)
        async with self._uow() as uow:
            return await uow.documents.find(limit=limit, after=after, knowledge_base_id=kb_id)

    async def document(self, kb_id: str, document_id: str) -> Document:
        async with self._uow() as uow:
            found = await uow.documents.get(document_id, knowledge_base_id=kb_id)
        if not found:
            raise NotFound("document not found")
        return found

    async def describe(
        self, doc: Document, metadata: dict[str, Any], allowed_groups: list[str]
    ) -> Document | None:
        async with self._uow() as uow:
            changed = await uow.documents.cas(doc.id, {}, metadata=metadata, allowed_groups=allowed_groups)
            await uow.commit()
        return changed

    async def patch_document(
        self, principal: Principal, kb_id: str, document_id: str, **changes: Any
    ) -> Document:
        """Counts from the next question on; nothing is indexed again."""
        doc = await self.document(kb_id, document_id)
        if doc.source:
            raise Conflict(
                "this document comes from a source; its metadata and groups are in the settings of the source"
            )
        async with self._uow() as uow:
            changed = await uow.documents.cas(document_id, {}, **changes)
            await self._audit.record(
                uow,
                principal.subject,
                "document.updated",
                f"document:{document_id}",
                fields=", ".join(sorted(changes)),
            )
            await uow.commit()
        if not changed:
            raise NotFound("document not found")
        return changed

    async def delete_document(self, principal: Principal, kb_id: str, document_id: str) -> None:
        doc = await self.document(kb_id, document_id)
        if doc.source:
            raise Conflict(
                "this document comes from a source and would come back; delete it there, or exclude it in the settings"
            )
        await self._vectors.delete(kb_id, document_id)
        async with self._uow() as uow:
            await uow.documents.delete(id=document_id)
            await self._audit.record(
                uow, principal.subject, "document.deleted", f"document:{document_id}", kb=kb_id
            )
            await uow.commit()
        await self._vectors.delete(kb_id, document_id)

    async def readable(self, kb_ids: list[str], groups: Sequence[str]) -> list[KnowledgeBase]:
        """Those that somebody in `groups` may read."""
        async with self._uow() as uow:
            found = await uow.knowledge_bases.find(limit=len(kb_ids) or 1, id=kb_ids) if kb_ids else []
        return [kb for kb in found if allowed(groups, kb.allowed_groups)]

    async def texts_of(self, kb_ids: list[str], groups: Sequence[str]) -> list[tuple[str, Document]]:
        """Every document that somebody in `groups` may read, with the name of its knowledge base."""
        out: list[tuple[str, Document]] = []
        for kb in await self.readable(kb_ids, groups):
            after = None
            while batch := await self.documents(kb.id, 500, after):
                out += [
                    (kb.name, d) for d in batch if d.status == "ready" and allowed(groups, d.allowed_groups)
                ]
                after = (batch[-1].created_at, batch[-1].id)
        return out

    async def text(self, doc: Document) -> str:
        async with self._uow() as uow:
            stored = await uow.files.get(doc.file_id)
        if not stored:
            raise NotFound("the document is gone")
        return "\n\n".join(
            p.text
            for p in await self._reader.read(stored.filename, await self.storage.get(stored.storage_key))
        )

    async def named(self, kb_ids: list[str], groups: Sequence[str]) -> dict[str, str]:
        return {kb.id: kb.name for kb in await self.readable(kb_ids, groups)}

    async def search(
        self, kb_ids: list[str], query: str, limit: int | None = None, *, choice: Mapping[str, Any] | None = None,
        filters: Sequence[Mapping[str, Any]] = (), groups: Sequence[str] | None = None,
    ) -> list[SearchHit]:  # fmt: skip
        """The best passages. `choice` replaces settings, those of the knowledge bases too. Without `groups`, every document counts."""
        base = self._settings()
        for f in filters:
            check_filter(f)
        async with self._uow() as uow:
            kbs = await uow.knowledge_bases.find(limit=len(kb_ids) or 1, id=kb_ids) if kb_ids else []
        if not kbs or not query.strip():
            return []
        # Knowledge bases that are searched in the same way are searched together.
        ways = dict[str, tuple[Any, frozenset[str], list[str]]]()
        for kb in kbs:
            s = base.model_copy(
                update={**kb.search, **{k: v for k, v in (choice or {}).items() if v is not None}}
            )
            stored, wanted_ways = WAYS[{"search": base.search, **kb.search}["search"]], WAYS[s.search]
            if not (searches := stored & wanted_ways):
                raise ValidationFailed(
                    f"the knowledge base '{kb.name}' is not indexed for `search: {s.search}`"
                )
            key = repr(
                (
                    sorted(searches),
                    s.language,
                    s.words_weight,
                    s.fusion,
                    s.rank_constant,
                    s.min_score,
                    s.neighbours,
                )
            )
            ways.setdefault(key, (s, searches, []))[2].append(kb.id)
        first = next(iter(ways.values()))[0]
        wanted: int = limit or first.passages
        most, among = max(self._candidates, wanted), Among(tuple(filters), groups)
        asked: dict[str, asyncio.Task[list[list[float]]]] = {}  # one call for all of them
        found = await asyncio.gather(
            *(
                self._one_way(s, searches, ids, query, most, among, asked)
                for s, searches, ids in ways.values()
            )
        )
        hits = found[0] if len(found) == 1 else fused(*((hits, 1.0) for hits in found))
        if self._reranker and hits:
            try:
                hits = await self._reranker.rerank(query, hits[:most], len(hits[:most]))
            except Exception as e:  # a better order is not worth failing the search for
                log.warning("reranking failed", extra={"reason": type(e).__name__})
        # A store may still have what was deleted a moment ago, and only the database decides who may see a document.
        seen = await self._words.visible(list({h.document_id for h in hits}), among)
        hits = [
            replace(h, knowledge_base_id=seen[h.document_id][0], metadata=seen[h.document_id][1])
            for h in hits
            if h.document_id in seen
        ]
        if first.per_document:
            count = Counter[str]()
            kept = []
            for h in hits:
                count[h.document_id] += 1
                if count[h.document_id] <= first.per_document:
                    kept.append(h)
            hits = kept
        hits = hits[:wanted]
        for s, _, ids in ways.values():
            if s.neighbours:
                here = [h for h in hits if h.knowledge_base_id in ids]
                wider = {
                    (h.document_id, h.source, h.score): h
                    for h in await self._words.around(here, s.neighbours)
                }
                hits = [wider.get((h.document_id, h.source, h.score)) if h in here else h for h in hits]  # type: ignore[misc]
                hits = [h for h in hits if h]
        return hits

    async def _one_way(
        self,
        s: Any,
        searches: frozenset[str],
        kb_ids: list[str],
        query: str,
        most: int,
        among: Among,
        asked: dict[str, asyncio.Task[list[list[float]]]],
    ) -> list[SearchHit]:
        async def by_meaning() -> list[SearchHit]:
            only = await self._words.documents(kb_ids, among, s.max_filtered_documents + 1)
            if only == []:
                return []
            too_many = only is not None and len(only) > s.max_filtered_documents
            if query not in asked:
                asked[query] = asyncio.create_task(self._vectors_of([query], query=True))
            vector = (await asked[query])[0]
            found = await self._vectors.search(
                kb_ids, vector, most * 10 if too_many else most, None if too_many else only
            )
            if too_many:
                seen = await self._words.visible(list({h.document_id for h in found}), among)
                found = [h for h in found if h.document_id in seen][:most]
            return found if s.min_score is None else [h for h in found if h.score >= s.min_score]

        async def by_words() -> list[SearchHit]:
            return await self._words.search(kb_ids, query, most, s.language, among)

        if searches == {"vector"}:
            return await by_meaning()
        if searches == {"words"}:
            return await by_words()
        meaning, words = await asyncio.gather(by_meaning(), by_words(), return_exceptions=True)
        if isinstance(words, BaseException):
            raise words
        if isinstance(meaning, BaseException):
            if isinstance(meaning, ValidationFailed) or not isinstance(meaning, Exception):
                raise meaning
            log.warning(
                "the search by meaning failed, only the words count", extra={"reason": type(meaning).__name__}
            )
            return words
        weighted = ((meaning, 1 - s.words_weight), (words, s.words_weight))
        return scored(*weighted) if s.fusion == "score" else fused(*weighted, constant=s.rank_constant)

    async def _vectors_of(self, texts: list[str], query: bool = False) -> list[list[float]]:
        found, wanted = await self._embedder.embed(texts, query), self._embedder.dimensions
        if wrong := {len(v) for v in found} - {wanted}:
            raise ValidationFailed(
                f"the embedding model returns vectors of length {wrong.pop()}, but embedding.dimensions is {wanted}"
            )
        return found

    # --- indexing job ---

    async def claim(self, document_id: str) -> Document | None:
        async with self._uow() as uow:
            doc = await uow.documents.get(document_id)
            if not doc:
                return None
            claimed = await uow.documents.cas(
                document_id,
                {"status": "queued"},
                status="running",
                attempt=doc.attempt + 1,
                lease_owner=self._owner,
                lease_until=now() + LEASE,
            )
            await uow.commit()
            return claimed

    async def index(self, doc: Document) -> None:
        changes: dict[str, Any]
        try:
            async with self._uow() as uow:
                stored = await uow.files.get(doc.file_id)
                kb = await uow.knowledge_bases.get(doc.knowledge_base_id)
            if not stored:
                raise ValidationFailed("the file no longer exists")
            pages = await self._reader.read(stored.filename, await self.storage.get(stored.storage_key))
            s = self._settings()
            self._check_search(kb.search if kb else {})
            how = s.model_copy(update=kb.search if kb else {})
            chunks = s.chunks.model_copy(update=kb.chunks if kb else {})
            pieces = await asyncio.to_thread(
                split, pages, chunks.size, min(chunks.overlap, chunks.size // 2), chunks.by_headings
            )
            if not pieces:
                raise ValidationFailed("no text could be read from the file")
            made: list[Chunk] = []
            for i in range(0, len(pieces), 64):
                batch = pieces[i : i + 64]
                async with self._uow() as uow:
                    held = await uow.documents.cas(
                        doc.id, {"status": "running", "lease_owner": self._owner}, lease_until=now() + LEASE
                    )
                    await uow.commit()
                if not held:  # deleted, or taken over by another worker
                    return await self._forget_deleted(doc)
                if "vector" not in WAYS[how.search]:
                    continue
                # The headings go along, because a passage alone often does not say what it is about.
                vectors = await self._vectors_of([f"{p.source(doc.filename)}\n\n{p.text}" for p in batch])
                made += [
                    Chunk(
                        f"{doc.id}-{i + n}", doc.knowledge_base_id, doc.id, p.text, p.source(doc.filename), v
                    )
                    for n, (p, v) in enumerate(zip(batch, vectors, strict=True))
                ]
            # Only now, so that what was found before stays until there is something to put in its place.
            await self._vectors.delete(doc.knowledge_base_id, doc.id)
            for i in range(0, len(made), 64):
                await self._vectors.upsert(made[i : i + 64])
            by_words = (
                [(p.source(doc.filename), p.text) for p in pieces] if "words" in WAYS[how.search] else []
            )
            await self._words.replace(doc.knowledge_base_id, doc.id, by_words, how.language)
            changes = {"status": "ready", "chunks": len(pieces), "error": None}
        except ValidationFailed as e:
            changes = {"status": "failed", "error": e.message}
        except Exception as e:
            log.exception("indexing failed", extra={"document_id": doc.id})
            retry = doc.attempt < self._max_attempts
            changes = {"status": "queued" if retry else "failed", "error": type(e).__name__}
            if retry:  # once at once, then `recover` starts it again: the reason may last a while
                changes["lease_until"] = now() + (
                    timedelta(seconds=self._wait(doc.attempt)) if doc.attempt > 1 else REQUEUE
                )
            else:  # the next look at its source tries again
                changes["version"] = None
        async with self._uow() as uow:
            done = await uow.documents.cas(
                doc.id, {"status": "running", "lease_owner": self._owner}, **{"lease_until": None, **changes}
            )
            if done and changes["status"] == "queued" and doc.attempt == 1:
                await uow.outbox.add(OutboxMessage(DOCUMENT_JOB, doc.id))
            await uow.commit()
        await self._forget_deleted(doc)

    async def _forget_deleted(self, doc: Document) -> None:
        """Remove what was indexed after the document had been deleted."""
        async with self._uow() as uow:
            still_there = await uow.documents.get(doc.id)
        if not still_there:
            await self._vectors.delete(doc.knowledge_base_id, doc.id)

    async def recover(self) -> int:
        count = 0
        async with self._uow() as uow:
            for doc in await uow.documents.find(status="running", lease_until__lt=now()):
                retry = doc.attempt < self._max_attempts
                if await uow.documents.cas(
                    doc.id,
                    {"status": "running", "lease_until__lt": now()},
                    status="queued" if retry else "failed",
                    lease_until=now() + REQUEUE if retry else None,
                    **({} if retry else {"error": "worker_lost", "version": None}),
                ):
                    count += 1
                    if retry:
                        await uow.outbox.add(OutboxMessage(DOCUMENT_JOB, doc.id))
            # A job can be lost before it is claimed; claiming twice is harmless.
            overdue: list[dict[str, Any]] = [
                {"lease_until": None, "created_at__lt": now() - REQUEUE},
                {"lease_until__lt": now()},
            ]
            for stale in overdue:
                for doc in await uow.documents.find(status="queued", **stale):
                    if await uow.documents.cas(
                        doc.id, {"status": "queued", **stale}, lease_until=now() + REQUEUE
                    ):
                        await uow.outbox.add(OutboxMessage(DOCUMENT_JOB, doc.id))
                        count += 1
            await uow.commit()
        return count
