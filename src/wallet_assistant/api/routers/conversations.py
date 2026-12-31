"""Runs, approvals, threads, memory and data rights."""

from __future__ import annotations

from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Header, Query, Response

from wallet_assistant.api.deps import C, IdempotentRoute, Paged, require
from wallet_assistant.api.schemas import (
    ApprovalOut,
    ArtifactOut,
    Capabilities,
    FeedbackCreate,
    FeedbackOut,
    Listing,
    MemoryOut,
    MemorySwitch,
    MessageOut,
    Page,
    Resume,
    RunOut,
    RunSummary,
    ThreadBranch,
    ThreadCreate,
    ThreadOut,
    ThreadPatch,
)
from wallet_assistant.api.views import check_streams, run_view, stream_run
from wallet_assistant.application.images import KINDS
from wallet_assistant.application.runs import approval_view
from wallet_assistant.domain.errors import Forbidden, NotFound
from wallet_assistant.domain.models import ApprovalStatus, Principal, RunStatus, Scope, Thread

router = APIRouter(prefix="/v1", route_class=IdempotentRoute)
memory_router = APIRouter(prefix="/v1", route_class=IdempotentRoute)
Chat = Annotated[Principal, require(Scope.CHAT)]


@router.get("/capabilities", response_model=Capabilities, tags=["system"])
async def capabilities(c: C, p: Chat) -> dict[str, Any]:
    """What a client may offer besides text."""
    s = c.settings
    return {
        "images": s.features.images, "image_types": list(KINDS), "max_image_mb": s.images.max_mb,
        "transcription": s.features.speech and c.speech.listens, "speech": s.features.speech and c.speech.speaks, "debug": s.features.debug,
        "artifacts": True,
    }  # fmt: skip


# --- runs ---


@router.get("/runs", response_model=Page[RunSummary], tags=["runs"])
async def list_runs(
    c: C, p: Chat, page: Paged, thread_id: str | None = None, status: RunStatus | None = None
) -> dict[str, Any]:
    where = {k: v for k, v in {"thread_id": thread_id, "status": status}.items() if v}
    fields = (
        "id",
        "thread_id",
        "agent_id",
        "status",
        "output",
        "error",
        "usage",
        "sources",
        "created_at",
        "finished_at",
    )
    return page.wrap(
        await c.threads.runs(p, page.limit, page.after, **where), lambda r: {k: getattr(r, k) for k in fields}
    )


@router.get("/runs/{run_id}", response_model=RunOut, tags=["runs"])
async def get_run(run_id: str, c: C, p: Chat) -> dict[str, Any]:
    return await run_view(c, await c.runs.get(p, run_id))


@router.post("/runs/{run_id}/cancel", response_model=RunOut, tags=["runs"], status_code=202)
async def cancel_run(run_id: str, c: C, p: Chat) -> dict[str, Any]:
    """Stop a run. A call already sent to another system is allowed to finish and its result is recorded."""
    return await run_view(c, await c.runs.cancel(p, run_id))


@router.post("/runs/{run_id}/resume", tags=["runs"], response_model=None)
async def resume_run(
    run_id: str, body: Resume, c: C, p: Chat, response: Response
) -> dict[str, Any] | Response:
    """Approve or reject the operations a run is waiting for."""
    if body.mode == "stream":
        check_streams(c, p)
    seen = await c.runs.position(run_id)
    run = await c.runs.resume(
        p, run_id, [d.model_dump() for d in body.decisions], enqueue=body.mode == "async"
    )
    if body.mode == "async":
        response.status_code = 202
        return await run_view(c, run)
    task = c.runs.start_inline(run_id)
    if body.mode == "stream":
        return stream_run(c, p, run_id, seen)
    return await run_view(c, await c.runs.wait(p, run_id, task))


@router.get("/runs/{run_id}/events", tags=["runs"])
async def run_events(
    run_id: str, c: C, p: Chat, last_event_id: Annotated[str | None, Header()] = None
) -> Response:
    """Follow a run (SSE). Send `Last-Event-ID` to continue where a connection dropped."""
    await c.runs.get(p, run_id)
    check_streams(c, p)
    return stream_run(c, p, run_id, last_event_id)


@router.post("/runs/{run_id}/feedback", response_model=FeedbackOut, tags=["runs"], status_code=201)
async def give_feedback(run_id: str, body: FeedbackCreate, c: C, p: Chat) -> dict[str, Any]:
    f = await c.threads.feedback(p, run_id, body.score, body.comment)
    return {
        "id": f.id,
        "run_id": f.run_id,
        "score": f.score,
        "comment": f.comment,
        "created_at": f.created_at,
    }


@router.get("/approvals", response_model=Page[ApprovalOut], tags=["approvals"])
async def list_approvals(c: C, p: Chat, page: Paged, status: ApprovalStatus | None = None) -> dict[str, Any]:
    return page.wrap(
        await c.threads.approvals(p, page.limit, page.after, **({"status": status} if status else {})),
        approval_view,
    )


@router.get("/approvals/{approval_id}", response_model=ApprovalOut, tags=["approvals"])
async def get_approval(approval_id: str, c: C, p: Chat) -> dict[str, Any]:
    return approval_view(await c.threads.approval(p, approval_id))


# --- threads ---


def thread_view(t: Thread) -> dict[str, Any]:
    return {k: getattr(t, k) for k in ("id", "agent_id", "title", "metadata", "created_at", "updated_at")}


@router.post("/threads", response_model=ThreadOut, tags=["threads"], status_code=201)
async def create_thread(body: ThreadCreate, c: C, p: Chat) -> dict[str, Any]:
    return thread_view(await c.threads.create(p, body.agent_id, body.title, dict(body.metadata)))


@router.get("/threads", response_model=Page[ThreadOut], tags=["threads"])
async def list_threads(c: C, p: Chat, page: Paged) -> dict[str, Any]:
    return page.wrap(await c.threads.list(p, page.limit, page.after), thread_view)


@router.get("/threads/{thread_id}", response_model=ThreadOut, tags=["threads"])
async def get_thread(thread_id: str, c: C, p: Chat) -> dict[str, Any]:
    return thread_view(await c.threads.get(p, thread_id))


@router.patch("/threads/{thread_id}", response_model=ThreadOut, tags=["threads"])
async def update_thread(thread_id: str, body: ThreadPatch, c: C, p: Chat) -> dict[str, Any]:
    changes = {
        k: v for k, v in body.model_dump(exclude_unset=True).items() if k != "metadata" or v is not None
    }
    return thread_view(
        await c.threads.patch(p, thread_id, **changes) if changes else await c.threads.get(p, thread_id)
    )


@router.post("/threads/{thread_id}/branch", response_model=ThreadOut, tags=["threads"], status_code=201)
async def branch_thread(thread_id: str, body: ThreadBranch, c: C, p: Chat) -> dict[str, Any]:
    """A new conversation that begins with this one, up to the given run. This one stays as it is."""
    if (await c.runs.get(p, body.run_id)).thread_id != thread_id:
        raise NotFound("this conversation has no such run")
    return thread_view(await (c.threads.branch_before if body.before else c.threads.branch)(p, body.run_id))


@router.delete("/threads/{thread_id}", tags=["threads"], status_code=204)
async def delete_thread(thread_id: str, c: C, p: Chat) -> None:
    await c.threads.delete(p, thread_id)


@router.get("/threads/{thread_id}/state", tags=["threads"])
async def thread_state(thread_id: str, c: C, p: Chat) -> dict[str, Any]:
    """The agent's current state, including tool calls and operations waiting for approval."""
    return await c.threads.state(p, thread_id)


@router.get("/threads/{thread_id}/history", tags=["threads"])
async def thread_history(
    thread_id: str, c: C, p: Chat, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> dict[str, Any]:
    return {"data": await c.threads.history(p, thread_id, limit)}


@router.get("/threads/{thread_id}/messages", response_model=Listing[MessageOut], tags=["threads"])
async def thread_messages(thread_id: str, c: C, p: Chat) -> dict[str, Any]:
    return {"data": await c.threads.messages(p, thread_id)}


# --- artifacts ---


@router.get("/artifacts", response_model=Page[ArtifactOut], tags=["artifacts"])
async def list_artifacts(c: C, p: Chat, page: Paged, thread_id: str | None = None) -> dict[str, Any]:
    """Files that agents made for the user."""
    return page.wrap(
        await c.artifacts.list(p, thread_id, page.limit, page.after),
        lambda x: {f: getattr(x, f) for f in ArtifactOut.model_fields},
    )


@router.get("/artifacts/{artifact_id}/content", tags=["artifacts"])
async def download_artifact(artifact_id: str, c: C, p: Chat) -> Response:
    found, data = await c.artifacts.content(p, artifact_id)
    disposition = f"attachment; filename*=UTF-8''{quote(found.path.rsplit('/', 1)[-1])}"
    return Response(
        data,
        media_type=found.content_type,
        headers={"Content-Disposition": disposition, "X-Content-Type-Options": "nosniff"},
    )


@router.delete("/artifacts/{artifact_id}", tags=["artifacts"], status_code=204)
async def delete_artifact(artifact_id: str, c: C, p: Chat) -> None:
    await c.artifacts.delete(p, artifact_id)


# --- data rights ---


@router.post("/privacy/export", tags=["privacy"])
async def export_data(c: C, p: Chat) -> dict[str, Any]:
    """Everything stored about the user (KVKK / GDPR access request)."""
    return await c.threads.export(p)


@router.post("/privacy/erase", tags=["privacy"])
async def erase_data(c: C, p: Chat) -> dict[str, Any]:
    """Delete conversations, memory and files. The financial ledger is kept for its legal retention period."""
    return {"erased": await c.threads.erase(p)}


# --- memory ---


@memory_router.get("/memories", response_model=Listing[MemoryOut], tags=["memory"])
async def list_memories(c: C, p: Chat) -> dict[str, Any]:
    return {
        "data": [
            {"id": m.id, "kind": m.kind, "text": m.text, "created_at": m.created_at}
            for m in await c.threads.memories(p)
        ]
    }


@memory_router.get("/memories/settings", response_model=MemorySwitch, tags=["memory"])
async def memory_settings(c: C, p: Chat) -> dict[str, bool]:
    return {"on": await c.threads.remembers(p)}


@memory_router.put("/memories/settings", response_model=MemorySwitch, tags=["memory"])
async def switch_memory(body: MemorySwitch, c: C, p: Chat) -> dict[str, bool]:
    """Switch the memory of this user off or on, if `agents.users_switch_memory` allows it. What is saved stays until it is deleted."""
    if not c.runtime.settings.agents.users_switch_memory:
        raise Forbidden("users cannot switch their memory here")
    await c.threads.switch_memory(p, body.on)
    return {"on": body.on}


@memory_router.delete("/memories", tags=["memory"])
async def forget_all(c: C, p: Chat) -> dict[str, int]:
    return {"deleted": await c.threads.forget(p)}


@memory_router.delete("/memories/{memory_id}", tags=["memory"], status_code=204)
async def forget_one(memory_id: str, c: C, p: Chat) -> None:
    await c.threads.forget(p, memory_id)
