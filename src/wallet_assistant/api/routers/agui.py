"""AG-UI (https://docs.ag-ui.com): lets ready-made agent front ends talk to an agent.

A second face of the same runs. Approvals are AG-UI interrupts, so limits, expiry, audit and the one-time use of an
approval are the ones of `/v1/runs/{id}/resume`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Annotated, Any
from uuid import UUID

from ag_ui.core import (
    BaseEvent,
    CustomEvent,
    DataSource,
    ImagePart,
    Interrupt,
    RunAgentInput,
    RunErrorEvent,
    RunFinishedEvent,
    RunFinishedInterruptOutcome,
    RunFinishedSuccessOutcome,
    RunStartedEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    TextPart,
    TokenUsage,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from fastapi import APIRouter, Depends, Response
from sse_starlette import EventSourceResponse, ServerSentEvent

from wallet_assistant.api.deps import C, IdempotentRoute, require, run_limit
from wallet_assistant.api.views import check_streams, counted
from wallet_assistant.domain.errors import BadRequest, Conflict
from wallet_assistant.domain.models import ASK_USER, Principal, Scope, new_id

router = APIRouter(prefix="/v1/agents", tags=["ag-ui"], route_class=IdempotentRoute)
Chat = Annotated[Principal, require(Scope.CHAT)]
DECISION = {"type": "object", "properties": {"approved": {"type": "boolean"}}, "required": ["approved"]}
ANSWER = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"]}


@router.post("/{agent_id}/agui", dependencies=[Depends(run_limit)])
async def agui(agent_id: str, body: RunAgentInput, c: C, p: Chat) -> Response:
    """Send the newest message, or `resume` entries that answer open interrupts, and stream AG-UI events.

    The thread is created on first use. The conversation is kept here, so earlier messages in the request are
    ignored. Closing the connection does not stop the run; `X-Run-Id` names it for `/v1/runs/{id}/cancel`.
    """
    if body.tools or body.context:
        raise BadRequest("'tools' and 'context' are not supported; both belong to the agent")
    try:
        thread_id = str(UUID(body.thread_id))
    except ValueError:
        raise BadRequest("threadId must be a UUID") from None
    check_streams(c, p)
    seen = None
    if body.resume:
        run = await c.runs.waiting(p, thread_id)
        if run.agent_id != (await c.agents.get(agent_id, p))[0].id:
            raise Conflict("the thread belongs to another agent")
        seen = await c.runs.position(run.id)
        await c.runs.resume(p, run.id, [_decision(x) for x in body.resume], enqueue=False)
    else:
        run = await c.runs.create(p, agent_id, [_question(body)], thread_id=thread_id, open_thread=True)
    c.runs.start_inline(run.id)

    async def events() -> AsyncIterator[ServerSentEvent]:
        async for event in _translate(c, p, run.id, seen, body):
            yield ServerSentEvent(event.model_dump_json(by_alias=True), sep="\n")

    return EventSourceResponse(
        counted(c, p, events()),
        headers={"X-Run-Id": run.id, "X-Accel-Buffering": "no"},
        ping=15,
        sep="\n",  # the official client does not understand CRLF
    )


def _question(body: RunAgentInput) -> dict[str, Any]:
    last = body.messages[-1] if body.messages else None
    if last is None or last.role != "user":
        raise BadRequest("the last message must come from the user")
    if isinstance(last.content, str):
        return {"role": "user", "content": last.content}
    texts, images = [], []
    for part in last.content:
        if isinstance(part, TextPart):
            texts.append(part.text)
        elif isinstance(part, ImagePart) and isinstance(part.source, DataSource):
            images.append(f"data:{part.source.mime_type};base64,{part.source.value}")
        else:
            raise BadRequest("only text and images as data are supported")
    return {"role": "user", "content": "\n".join(texts), "images": images}


def _decision(entry: Any) -> dict[str, Any]:
    approved = False
    if entry.status == "resolved":
        if isinstance(entry.payload, dict) and isinstance(text := entry.payload.get("answer"), str):
            return {"approval_id": entry.interrupt_id, "type": "answer", "message": text}
        approved = entry.payload.get("approved") if isinstance(entry.payload, dict) else None
        if not isinstance(approved, bool):  # "false" or 1 must never approve anything
            raise BadRequest(
                'the payload must be {"approved": true}, {"approved": false} or {"answer": "..."}'
            )
    return {"approval_id": entry.interrupt_id, "type": "approve" if approved else "reject"}


def _interrupt(a: dict[str, Any]) -> Interrupt:
    question = a["tool"] == ASK_USER
    return Interrupt(
        id=a["id"],
        reason="input_required" if question else "approval_required",
        message=str(a["args"].get("question", "")) if question else a["summary"],
        response_schema=ANSWER if question else DECISION,
        expires_at=a["expires_at"],
        metadata={"tool": a["tool"], "args": a["args"], "run_id": a["run_id"]},
    )


async def _translate(
    c: Any, p: Principal, run_id: str, seen: str | None, body: RunAgentInput
) -> AsyncIterator[BaseEvent]:
    ids: Any = {"thread_id": body.thread_id, "run_id": body.run_id}
    yield RunStartedEvent(**ids)
    message: str | None = None
    answered = False
    async for e in c.runs.events(p, run_id, seen):
        if e.type == "message.delta":
            if message is None:
                message = new_id()
                yield TextMessageStartEvent(message_id=message, role="assistant")
            answered = True
            yield TextMessageContentEvent(message_id=message, delta=e.data["text"])
            continue
        if message is not None and e.type != "usage":
            yield TextMessageEndEvent(message_id=message)
            message = None
        usage = e.data.get("usage") or {}
        tokens = [
            TokenUsage(input_tokens=usage.get("input_tokens", 0), output_tokens=usage.get("output_tokens", 0))
        ]
        if e.type == "tool.started":
            yield ToolCallStartEvent(tool_call_id=e.data["call_id"], tool_call_name=e.data["tool"])
            yield ToolCallEndEvent(tool_call_id=e.data["call_id"])
        elif e.type == "tool.completed":
            yield ToolCallResultEvent(
                message_id=new_id(), tool_call_id=e.data["call_id"], content=e.data["status"]
            )
        elif e.type == "sources":
            yield CustomEvent(name="sources", value=e.data["sources"])
        elif e.type == "run.interrupted":
            waiting = [_interrupt(a) for a in e.data["approvals"]]
            yield RunFinishedEvent(**ids, outcome=RunFinishedInterruptOutcome(interrupts=waiting))
            return
        elif e.type == "run.succeeded":
            if not answered and e.data.get("output"):  # the live text was lost, the answer was not
                message = new_id()
                yield TextMessageStartEvent(message_id=message, role="assistant")
                yield TextMessageContentEvent(message_id=message, delta=e.data["output"])
                yield TextMessageEndEvent(message_id=message)
            yield RunFinishedEvent(**ids, outcome=RunFinishedSuccessOutcome(), usage=tokens)
        elif e.type in ("run.failed", "run.cancelled", "run.expired"):
            text = (e.data.get("error") or {}).get("message", f"the run was {e.type.removeprefix('run.')}")
            yield RunErrorEvent(message=text, code=e.type, usage=tokens)
