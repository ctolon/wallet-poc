from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Response, UploadFile

from wallet_assistant.api.deps import C, Paged, authenticate, require
from wallet_assistant.api.schemas import (
    DocumentCreate,
    DocumentOut,
    DocumentPatch,
    FileOut,
    KnowledgeBaseCreate,
    KnowledgeBaseOut,
    KnowledgeBasePatch,
    Listing,
    Page,
    Reindexed,
    SearchHitOut,
    SearchRequest,
    SourceOut,
)
from wallet_assistant.domain.errors import Forbidden, PayloadTooLarge
from wallet_assistant.domain.models import Document, KnowledgeBase, Principal, Scope, SourceState, StoredFile

router = APIRouter(prefix="/v1/knowledge-bases", tags=["knowledge"])
sources_router = APIRouter(prefix="/v1/document-sources", tags=["knowledge"])
files_router = APIRouter(prefix="/v1/files", tags=["files"])
Reader = Annotated[Principal, require(Scope.KNOWLEDGE_READ)]
Writer = Annotated[Principal, require(Scope.KNOWLEDGE_WRITE)]


def kb_view(k: KnowledgeBase) -> dict[str, Any]:
    return {
        f: getattr(k, f)
        for f in ("id", "name", "description", "allowed_groups", "chunks", "search", "created_at")
    }


def document_view(d: Document) -> dict[str, Any]:
    return {
        f: getattr(d, f)
        for f in (
            "id",
            "knowledge_base_id",
            "file_id",
            "filename",
            "status",
            "metadata",
            "allowed_groups",
            "error",
            "chunks",
            "source",
            "path",
            "created_at",
        )
    }


def file_view(f: StoredFile) -> dict[str, Any]:
    return {k: getattr(f, k) for k in ("id", "filename", "content_type", "size", "sha256", "created_at")}


@router.post("", response_model=KnowledgeBaseOut, status_code=201)
async def create_kb(body: KnowledgeBaseCreate, c: C, p: Writer) -> dict[str, Any]:
    chunks, how = body.chunks.model_dump(exclude_none=True), body.search.model_dump(exclude_none=True)
    return kb_view(
        await c.knowledge.create_kb(p, body.name, body.description, body.allowed_groups, chunks, how)
    )


@router.get("", response_model=Page[KnowledgeBaseOut])
async def list_kbs(c: C, p: Reader, page: Paged) -> dict[str, Any]:
    return page.wrap(await c.knowledge.kbs(page.limit, page.after), kb_view)


@router.get("/{kb_id}", response_model=KnowledgeBaseOut)
async def get_kb(kb_id: str, c: C, p: Reader) -> dict[str, Any]:
    return kb_view(await c.knowledge.kb(kb_id))


@router.patch("/{kb_id}", response_model=KnowledgeBaseOut)
async def update_kb(kb_id: str, body: KnowledgeBasePatch, c: C, p: Writer) -> dict[str, Any]:
    """`allowed_groups` counts from the next question on; `chunks` for documents that are indexed from now on."""
    changes = body.model_dump(exclude_none=True)
    return kb_view(
        await c.knowledge.patch_kb(p, kb_id, **changes) if changes else await c.knowledge.kb(kb_id)
    )


@router.post("/{kb_id}/reindex", response_model=Reindexed, status_code=202)
async def reindex(kb_id: str, c: C, p: Writer) -> dict[str, Any]:
    """Needed after a change of the embedding model or of how documents are cut."""
    return {"documents": await c.knowledge.reindex(p, kb_id)}


@router.delete("/{kb_id}", status_code=204)
async def delete_kb(kb_id: str, c: C, p: Writer) -> None:
    await c.knowledge.delete_kb(p, kb_id)


@router.post("/{kb_id}/documents", response_model=DocumentOut, status_code=202)
async def add_document(kb_id: str, body: DocumentCreate, c: C, p: Writer) -> dict[str, Any]:
    """Index an uploaded file. Poll the document until `status` is `ready`."""
    return document_view(
        await c.knowledge.add_document(p, kb_id, body.file_id, dict(body.metadata), body.allowed_groups)
    )


@router.get("/{kb_id}/documents", response_model=Page[DocumentOut])
async def list_documents(kb_id: str, c: C, p: Reader, page: Paged) -> dict[str, Any]:
    return page.wrap(await c.knowledge.documents(kb_id, page.limit, page.after), document_view)


@router.get("/{kb_id}/documents/{document_id}", response_model=DocumentOut)
async def get_document(kb_id: str, document_id: str, c: C, p: Reader) -> dict[str, Any]:
    return document_view(await c.knowledge.document(kb_id, document_id))


@router.patch("/{kb_id}/documents/{document_id}", response_model=DocumentOut)
async def update_document(
    kb_id: str, document_id: str, body: DocumentPatch, c: C, p: Writer
) -> dict[str, Any]:
    """Counts from the next question on; nothing is indexed again."""
    changes = body.model_dump(exclude_none=True)
    return document_view(
        await c.knowledge.patch_document(p, kb_id, document_id, **changes)
        if changes
        else await c.knowledge.document(kb_id, document_id)
    )


@router.delete("/{kb_id}/documents/{document_id}", status_code=204)
async def delete_document(kb_id: str, document_id: str, c: C, p: Writer) -> None:
    await c.knowledge.delete_document(p, kb_id, document_id)


@router.post("/{kb_id}/search", response_model=Listing[SearchHitOut])
async def search(kb_id: str, body: SearchRequest, c: C, p: Reader) -> dict[str, Any]:
    await c.knowledge.kb(kb_id)
    hits = await c.knowledge.search(
        [kb_id],
        body.query,
        body.limit,
        choice=body.options.model_dump(exclude_none=True),
        filters=[body.filter],
        groups=body.groups,
    )
    return {
        "data": [
            {
                "document_id": h.document_id,
                "knowledge_base_id": h.knowledge_base_id,
                "source": h.source,
                "text": h.text,
                "score": h.score,
                "metadata": h.metadata,
            }
            for h in hits
        ]
    }


# --- places that documents come from ---


def source_view(s: SourceState, about: Any) -> dict[str, Any]:
    shown = ("status", "error", "counts", "problems", "last_sync_at", "knowledge_base_id")
    return {
        "name": s.id,
        "type": about.type if about else None,
        "every_minutes": about.every_minutes if about else None,
        **{k: getattr(s, k) for k in shown},
    }


@sources_router.get("", response_model=Listing[SourceOut])
async def list_sources(c: C, p: Reader) -> dict[str, Any]:
    """`type` is null for one that is no longer in the settings; its documents are still there."""
    sources = c.runtime.settings.knowledge.sources
    return {"data": [source_view(s, sources.get(s.id)) for s in await c.sources.list()]}


@sources_router.post("/{name}/sync", response_model=SourceOut, status_code=202)
async def sync_source(name: str, c: C, p: Writer) -> dict[str, Any]:
    """Sync now instead of waiting for the next time."""
    return source_view(await c.sources.sync_now(p, name), c.runtime.settings.knowledge.sources.get(name))


# --- files: a user's own, or the institution's when no user is given ---


async def _uploader(p: Annotated[Principal, Depends(authenticate)]) -> Principal:
    if not (p.has(Scope.CHAT) or p.has(Scope.KNOWLEDGE_WRITE)):
        raise Forbidden("the 'chat' or 'knowledge:write' scope is required")
    return p


Anyone = Annotated[Principal, Depends(_uploader)]


@files_router.post("", response_model=FileOut, status_code=201)
async def upload(c: C, p: Anyone, file: Annotated[UploadFile, File()]) -> dict[str, Any]:
    data = await file.read(c.knowledge.max_file_bytes + 1)
    if len(data) > c.knowledge.max_file_bytes:
        raise PayloadTooLarge("the file is too large")
    return file_view(await c.knowledge.upload(p, file.filename or "", data))


@files_router.get("/{file_id}", response_model=FileOut)
async def get_file(file_id: str, c: C, p: Anyone) -> dict[str, Any]:
    return file_view(await c.knowledge.file(p, file_id))


@files_router.get("/{file_id}/content")
async def download(file_id: str, c: C, p: Anyone) -> Response:
    stored, data = await c.knowledge.content(p, file_id)
    disposition = f"attachment; filename*=UTF-8''{quote(stored.filename)}"
    return Response(
        data,
        media_type=stored.content_type,
        headers={"Content-Disposition": disposition, "X-Content-Type-Options": "nosniff"},
    )


@files_router.delete("/{file_id}", status_code=204)
async def delete_file(file_id: str, c: C, p: Anyone) -> None:
    await c.knowledge.delete_file(p, file_id)
