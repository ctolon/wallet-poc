"""OpenAI's Responses API. `model` is an agent slug, a response is a run, and a conversation is a thread."""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response
from sse_starlette import EventSourceResponse, ServerSentEvent

from wallet_assistant.api.deps import C, IdempotentRoute, require, run_limit
from wallet_assistant.api.routers.openai import answer_schema, message
from wallet_assistant.api.schemas import ChatMessage, ResponseCreate
from wallet_assistant.api.views import check_streams, counted
from wallet_assistant.domain.errors import BadRequest, NotFound
from wallet_assistant.domain.models import Principal, Run, RunStatus, Scope
from wallet_assistant.domain.schemas import check_schema

router = APIRouter(prefix="/v1/responses", tags=["openai"], route_class=IdempotentRoute)
Chat = Annotated[Principal, require(Scope.CHAT)]

PREFIX = "resp_"
STATUS = {RunStatus.QUEUED: "queued", RunStatus.RUNNING: "in_progress", RunStatus.CANCELLED: "cancelled"} | {
    RunStatus.SUCCEEDED: "completed", RunStatus.INTERRUPTED: "completed", RunStatus.FAILED: "failed", RunStatus.EXPIRED: "failed",
}  # fmt: skip
MOST_TOOLS = 64
_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_PARTS = {"input_text": "text", "output_text": "text", "text": "text", "input_audio": "input_audio"}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else "\n".join(str(p.get("text", "")) for p in value or [])


async def _read(body: ResponseCreate, c: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """New messages, and decisions on what the previous response waits for."""
    messages, decisions = [], list[dict[str, Any]]()
    for item in [{"role": "user", "content": body.input}] if isinstance(body.input, str) else body.input:
        match item:
            case {"type": "function_call_output", "call_id": str(call), "output": output}:
                decisions.append({"approval_id": call, "type": "answer", "message": _text(output)})
            case {"type": "mcp_approval_response", "approval_request_id": str(call), "approve": bool(yes)}:
                decisions.append(
                    {
                        "approval_id": call,
                        "type": "approve" if yes else "reject",
                        "message": item.get("reason"),
                    }
                )
            case {"role": "user" | "assistant" | "system" | "developer" as role, "content": content} if (
                item.get("type", "message") == "message"
            ):
                parts = content
                if not isinstance(content, str):
                    parts = [
                        {"type": "image_url", "image_url": {"url": p.get("image_url")}}
                        if p.get("type") == "input_image"
                        else {**p, "type": _PARTS.get(str(p.get("type")), p.get("type"))}
                        for p in content
                    ]
                messages.append(await message(ChatMessage(role=role, content=parts), c))
            case {"type": "reasoning"}:
                pass  # of another service; agents here keep their own
            case _:
                raise BadRequest(f"input of type {str(item.get('type'))[:40]!r} is not supported")
    return [m for m in messages if m["content"] or m.get("images")], decisions


def _check(body: ResponseCreate, c: Any) -> None:
    if body.background and not body.store:
        raise BadRequest("'background' needs 'store'")
    if body.previous_response_id and body.conversation:
        raise BadRequest("give either 'previous_response_id' or 'conversation'")
    if not body.store and (body.previous_response_id or body.conversation):
        raise BadRequest(
            "'previous_response_id' and 'conversation' need 'store'; without it, send the earlier messages in 'input'"
        )


def _tools(body: ResponseCreate, c: Any) -> dict[str, dict[str, Any]]:
    """Functions that the request describes. Those from the settings are known, and the agent has them or not."""
    s, out = c.settings, dict[str, dict[str, Any]]()
    if s.api.ignore_client_tools or not body.tools:
        return out
    if body.tool_choice not in (None, "auto", "none"):
        raise BadRequest("'tool_choice' may be 'auto' or 'none'; the agent decides which tool it needs")
    for t in body.tools:
        name = t.get("name")
        if t.get("type") != "function" or not isinstance(name, str) or not _NAME.fullmatch(name):
            raise BadRequest("'tools' may only contain functions with a name; all others belong to the agent")
        if name in s.client_tools:
            continue
        if not s.api.accept_client_tools:
            raise BadRequest(
                "'tools' may only name functions from client_tools in the settings, unless api.accept_client_tools is on"
            )
        if name in out:
            raise BadRequest(f"two tools are called '{name}'")
        parameters = t.get("parameters") or {"type": "object", "properties": {}}
        check_schema(parameters, f"the tool '{name}'")
        out[name] = {"description": str(t.get("description") or ""), "parameters": parameters}
    if len(out) > MOST_TOOLS:
        raise BadRequest(f"'tools' may have {MOST_TOOLS} entries")
    if out and not body.store:
        raise BadRequest("tools of the client need 'store', because the response waits for their result")
    return {} if body.tool_choice == "none" else out


async def _previous(c: Any, p: Principal, response_id: str) -> Run:
    run = await c.runs.get(p, response_id.removeprefix(PREFIX))
    if run.ephemeral:
        raise NotFound("this response was not stored")
    return run


def _echo(body: ResponseCreate) -> dict[str, Any]:
    """What a response repeats of its request."""
    return body.model_dump(
        include={"model", "instructions", "previous_response_id", "background", "text", "tools"},
        exclude_none=True,
    )


async def _view(c: Any, run: Run, said: str = "") -> dict[str, Any]:
    asked = (run.request or {}).get("echo") or {}
    output: list[dict[str, Any]] = []
    if text := run.output or said:
        output.append(_message(run, text, "completed"))
    waiting = await c.runs.approvals(run.id) if run.status == RunStatus.INTERRUPTED else []
    for a in waiting:
        args = json.dumps(a.args, ensure_ascii=False, default=str)
        if "answer" in a.allowed_decisions:
            output.append(
                {
                    "type": "function_call",
                    "id": f"fc_{a.id}",
                    "call_id": a.id,
                    "name": a.tool,
                    "arguments": args,
                    "status": "completed",
                }
            )
        else:
            output.append(
                {
                    "type": "mcp_approval_request",
                    "id": a.id,
                    "name": a.tool,
                    "arguments": args,
                    "server_label": "wallet_assistant",
                }
            )
    failed = STATUS[run.status] == "failed"
    i, o = run.usage.get("input_tokens", 0), run.usage.get("output_tokens", 0)
    return {
        "id": f"{PREFIX}{run.id}", "object": "response", "created_at": int(run.created_at.timestamp()), "status": STATUS[run.status],
        "error": {"code": "server_error", "message": (run.error or {}).get("message", f"the run was {run.status}")} if failed else None,
        "incomplete_details": None, "instructions": asked.get("instructions"), "model": asked.get("model", run.agent_id),
        "output": output, "previous_response_id": asked.get("previous_response_id"), "conversation": None if run.ephemeral else {"id": run.thread_id},
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": asked.get("tools", []), "store": not run.ephemeral, "text": {"format": {"type": "text"}} | asked.get("text", {}),
        "metadata": run.metadata, "background": asked.get("background", False),
        "usage": {
            "input_tokens": i, "input_tokens_details": {"cached_tokens": 0}, "output_tokens": o, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": i + o,
        } if i or o else None,
    }  # fmt: skip


def _message(run: Run, text: str, status: str) -> dict[str, Any]:
    content = (
        [{"type": "output_text", "text": text, "annotations": [], "logprobs": []}]
        if status == "completed"
        else []
    )
    return {
        "id": f"msg_{run.id}",
        "type": "message",
        "role": "assistant",
        "status": status,
        "content": content,
    }


@router.post("", response_model=None, dependencies=[Depends(run_limit)])
async def create_response(
    body: ResponseCreate, c: C, p: Chat, response: Response
) -> dict[str, Any] | Response:
    """Stored unless `store` is false; go on with `previous_response_id` or `conversation`. A call that waits for the user comes
    back as `mcp_approval_request`, a question or a tool of the client as `function_call`. Send the answers as `input`, with
    `previous_response_id`: the same response then goes on. An older `previous_response_id` starts a new conversation from there."""
    _check(body, c)
    schema = answer_schema((body.text or {}).get("format"), "text.format")
    request = {"schema": schema, "tools": _tools(body, c), "echo": _echo(body)}
    if body.stream:
        check_streams(c, p)
    messages, decisions = await _read(body, c)
    before = await _previous(c, p, body.previous_response_id) if body.previous_response_id else None
    after = None
    if decisions:
        if not before or messages:
            raise BadRequest("answers need 'previous_response_id' and no other input")
        after = await c.runs.position(before.id)
        run = await c.runs.resume(p, before.id, decisions, enqueue=body.background)
    else:
        thread = (
            before.thread_id
            if before
            else body.conversation.get("id")
            if isinstance(body.conversation, dict)
            else body.conversation
        )
        if body.instructions and not before and not c.settings.api.ignore_client_tools:
            # They have only the user's authority, as in chat completions, and the conversation keeps them.
            messages.insert(0, {"role": "user", "content": body.instructions})
        branch = None
        if (
            before and (await c.runs.newest(before.thread_id)).id != before.id
        ):  # the conversation has gone on since
            branch = await c.threads.branch(p, before.id)
            thread = branch.id
        try:
            run = await c.runs.create(
                p,
                body.model,
                messages,
                thread_id=thread,
                metadata=body.metadata,
                ephemeral=not body.store,
                enqueue=body.background,
                request=request,
            )
        except Exception:
            if branch:
                await c.threads.delete(p, branch.id)
            raise
    task = None if body.background else c.runs.start_inline(run.id)
    if body.stream:
        return EventSourceResponse(
            counted(c, p, _stream(c, p, run, after)),
            headers={"X-Run-Id": run.id, "X-Accel-Buffering": "no"},
            ping=15,
        )
    response.headers["X-Run-Id"] = run.id
    return await _view(c, await c.runs.wait(p, run.id, task) if task else run)


@router.get("/{response_id}")
async def get_response(response_id: str, c: C, p: Chat) -> dict[str, Any]:
    return await _view(c, await _previous(c, p, response_id))


@router.get("/{response_id}/input_items")
async def list_input_items(
    response_id: str, c: C, p: Chat, order: Literal["asc", "desc"] = "desc"
) -> dict[str, Any]:
    run = await _previous(c, p, response_id)
    items = []
    for n, m in enumerate(run.input):
        text = (
            {"type": "output_text", "annotations": []} if m["role"] == "assistant" else {"type": "input_text"}
        )
        items.append(
            {
                "id": f"msg_{run.id}_{n}",
                "type": "message",
                "role": m["role"],
                "status": "completed",
                "content": [{**text, "text": m["content"]}],
            }
        )
    if order == "desc":
        items.reverse()
    return {
        "object": "list",
        "data": items,
        "first_id": items[0]["id"],
        "last_id": items[-1]["id"],
        "has_more": False,
    }


@router.post("/{response_id}/cancel")
async def cancel_response(response_id: str, c: C, p: Chat) -> dict[str, Any]:
    run = await _previous(c, p, response_id)
    return await _view(c, await c.runs.cancel(p, run.id))


async def _stream(c: Any, p: Principal, run: Run, after: str | None) -> AsyncIterator[ServerSentEvent]:
    number = 0

    def event(kind: str, **data: Any) -> ServerSentEvent:
        nonlocal number
        number += 1
        return ServerSentEvent(
            json.dumps(
                {"type": kind, **data, "sequence_number": number - 1}, ensure_ascii=False, default=str
            ),
            event=kind,
        )

    at = {"item_id": f"msg_{run.id}", "output_index": 0, "content_index": 0}
    empty = {"type": "output_text", "text": "", "annotations": [], "logprobs": []}

    def write(text: str, first: bool) -> list[ServerSentEvent]:
        opening = [
            event("response.output_item.added", output_index=0, item=_message(run, "", "in_progress")),
            event("response.content_part.added", **at, part=empty),
        ]  # fmt: skip
        return [
            *(opening if first else []),
            event("response.output_text.delta", **at, delta=text, logprobs=[]),
        ]

    started = {**await _view(c, run), "status": "in_progress"}
    yield event("response.created", response=started)
    yield event("response.in_progress", response=started)
    said, whole = "", bool((run.request or {}).get("schema"))  # an answer with a schema comes as a whole
    async for e in c.runs.events(p, run.id, after):
        if e.type == "message.delta" and not whole:
            for x in write(e.data["text"], not said):
                yield x
            said += e.data["text"]
    done = await c.runs.get(p, run.id)
    if not said and done.output:  # an answer that was not streamed, such as the one of a guard
        for x in write(said := done.output, True):
            yield x
    view = await _view(c, done, said)
    if said:
        yield event("response.output_text.done", **at, text=said, logprobs=[])
        yield event("response.content_part.done", **at, part={**empty, "text": said})
        yield event("response.output_item.done", output_index=0, item=_message(run, said, "completed"))
    for n, item in enumerate(view["output"]):
        if item["type"] != "message":
            yield event("response.output_item.added", output_index=n, item=item)
            yield event("response.output_item.done", output_index=n, item=item)
    yield event(
        "response.failed" if view["status"] in ("failed", "cancelled") else "response.completed",
        response=view,
    )
