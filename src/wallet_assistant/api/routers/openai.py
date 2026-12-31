"""OpenAI-compatible chat completions. `model` is an agent slug."""

from __future__ import annotations

import base64
import binascii
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Response
from sse_starlette import EventSourceResponse, ServerSentEvent

from wallet_assistant.api.deps import C, IdempotentRoute, require, run_limit
from wallet_assistant.api.schemas import ChatCompletion, ChatMessage
from wallet_assistant.api.views import check_streams, counted
from wallet_assistant.application.runs import approval_view
from wallet_assistant.domain.errors import BadRequest, Unavailable
from wallet_assistant.domain.models import Agent, Principal, Run, RunStatus, Scope
from wallet_assistant.domain.schemas import check_schema

router = APIRouter(prefix="/v1", tags=["openai"], route_class=IdempotentRoute)
Chat = Annotated[Principal, require(Scope.CHAT)]


async def message(m: ChatMessage, c: Any) -> dict[str, Any]:
    texts, images = [], []
    for part in m.content if isinstance(m.content, list) else [{"type": "text", "text": m.content or ""}]:
        match part:
            case {"type": "text", "text": str(text)}:
                texts.append(text)
            case {"type": "image_url", "image_url": {"url": str(url)}} if m.role == "user":
                images.append(url)
            case {"type": "input_audio", "input_audio": {"data": str(data), "format": str(kind)}} if (
                m.role == "user" and c.settings.features.speech
            ):
                try:
                    said = base64.b64decode(data, validate=True)
                except binascii.Error:
                    raise BadRequest("the audio is not valid base64") from None
                texts.append(await c.speech.transcribe(f"audio.{kind}", said))
            case _:
                raise BadRequest(f"content of type {str(part.get('type'))[:40]!r} is not supported")
    role = "assistant" if m.role == "assistant" else "user"
    return {"role": role, "content": "\n".join(texts), **({"images": images} if images else {})}


async def _messages(body: ChatCompletion, persistent: bool, lenient: bool, c: Any) -> list[dict[str, Any]]:
    if (body.tools and not lenient) or (body.n or 1) != 1:
        raise BadRequest("'tools' and 'n' are not supported; tools belong to the agent")
    if any(m.role == "tool" for m in body.messages):
        raise BadRequest("messages with role 'tool' are not supported")
    if body.messages[-1].role != "user":
        raise BadRequest("the last message must come from the user")
    # A stored thread already holds the earlier turns. Client system text has only the user's authority: it
    # must not outrank the agent's own instructions.
    chosen = body.messages[-1:] if persistent else body.messages
    if lenient:  # the prompt of a coding tool describes tools that are not there
        chosen = [m for m in chosen if m.role not in ("system", "developer")]
    out = [await message(m, c) for m in chosen]
    return [m for m in out if m["content"] or m.get("images")]


def answer_schema(format: dict[str, Any] | None, named: str) -> dict[str, Any] | None:
    """The schema that the answer has to follow. `format` is `text.format`, or `response_format`, which keeps the schema one level deeper."""
    kind = (format or {}).get("type", "text")
    if not format or kind == "text":
        return None
    if kind == "json_object":
        return {"type": "object", "description": "The answer as a JSON object", "additionalProperties": True}
    if kind != "json_schema":
        raise BadRequest(f"'{named}' of type {str(kind)[:40]!r} is not supported")
    given = format.get("json_schema", format)
    if not isinstance(given, dict):
        raise BadRequest(f"'{named}' has no schema")
    schema, about = check_schema(given.get("schema"), f"'{named}'"), given.get("description")
    return {**schema, "description": str(about)} if about else schema


def _model(a: Agent) -> dict[str, Any]:
    return {
        "id": a.slug,
        "object": "model",
        "created": int(a.created_at.timestamp()),
        "owned_by": "wallet_assistant",
    }


def _usage(usage: dict[str, int]) -> dict[str, int]:
    i, o = usage.get("input_tokens", 0), usage.get("output_tokens", 0)
    return {"prompt_tokens": i, "completion_tokens": o, "total_tokens": i + o}


@router.get("/models")
async def list_models(c: C, p: Chat) -> dict[str, Any]:
    return {"object": "list", "data": [_model(a) for a in await c.agents.list(100, who=p)]}


@router.get("/models/{model}")
async def get_model(model: str, c: C, p: Chat) -> dict[str, Any]:
    return _model((await c.agents.get(model, p))[0])


@router.post("/chat/completions", response_model=None, dependencies=[Depends(run_limit)])
async def chat_completions(
    body: ChatCompletion,
    c: C,
    p: Chat,
    response: Response,
    x_thread_id: Annotated[str | None, Header()] = None,
) -> dict[str, Any] | Response:
    """Stateless unless `X-Thread-Id` names a thread. Operations that need approval are available only in a thread;
    then `wallet_assistant.status` is `interrupted` and the decision goes to `/v1/runs/{id}/resume`."""
    if body.stream:
        check_streams(c, p)
    schema = answer_schema(body.response_format, "response_format")
    run = await c.runs.create(
        p, body.model, await _messages(body, bool(x_thread_id), c.settings.api.ignore_client_tools, c), thread_id=x_thread_id, ephemeral=not x_thread_id,
        request={"schema": schema} if schema else None,
    )  # fmt: skip
    base = {"id": f"chatcmpl-{run.id}", "created": int(run.created_at.timestamp()), "model": body.model}
    task = c.runs.start_inline(run.id)
    if body.stream:
        include_usage = bool((body.stream_options or {}).get("include_usage"))
        return EventSourceResponse(
            counted(c, p, _stream(c, p, run, base, include_usage)),
            headers={"X-Run-Id": run.id, "X-Accel-Buffering": "no"},
            ping=15,
        )
    run = await c.runs.wait(p, run.id, task)
    response.headers["X-Run-Id"] = run.id
    if run.status not in (RunStatus.SUCCEEDED, RunStatus.INTERRUPTED):
        raise Unavailable(
            (run.error or {}).get("message", f"the run was {run.status}"),
            headers={"X-Should-Retry": "false"},  # OpenAI's clients would run it again on their own
        )
    pending = await c.runs.approvals(run.id) if run.status == RunStatus.INTERRUPTED else []
    answer = {"role": "assistant", "content": run.output or "", "refusal": None}
    return {
        **base, "object": "chat.completion", "choices": [{"index": 0, "message": answer, "finish_reason": "stop", "logprobs": None}],
        "usage": _usage(run.usage), "wallet_assistant": {"run_id": run.id, "status": run.status, "approvals": [approval_view(a) for a in pending]},
    }  # fmt: skip


async def _stream(
    c: Any, p: Principal, run: Run, base: dict[str, Any], include_usage: bool
) -> AsyncIterator[ServerSentEvent]:
    def chunk(delta: dict[str, Any], finish: str | None = None, **extra: Any) -> ServerSentEvent:
        choice = {"index": 0, "delta": delta, "finish_reason": finish, "logprobs": None}
        return ServerSentEvent(
            json.dumps(
                {**base, "object": "chat.completion.chunk", "choices": [choice], **extra},
                ensure_ascii=False,
                default=str,
            )
        )

    yield chunk({"role": "assistant", "content": ""})
    said = False
    async for e in c.runs.events(p, run.id):
        if e.type == "message.delta" and not (run.request or {}).get(
            "schema"
        ):  # an answer with a schema comes as a whole
            said = True
            yield chunk({"content": e.data["text"]})
        elif e.type in ("run.succeeded", "run.interrupted"):
            extra = {
                "run_id": run.id,
                "status": e.type.removeprefix("run."),
                "approvals": e.data.get("approvals", []),
            }
            if not said and e.data.get(
                "output"
            ):  # an answer that was not streamed, such as the one of a guard
                yield chunk({"content": e.data["output"]})
            yield chunk({}, "stop", wallet_assistant=extra)
            if include_usage:
                yield ServerSentEvent(
                    json.dumps(
                        {
                            **base,
                            "object": "chat.completion.chunk",
                            "choices": [],
                            "usage": _usage(e.data.get("usage") or {}),
                        }
                    )
                )
        elif e.type in ("run.failed", "run.cancelled", "run.expired"):
            message = (e.data.get("error") or {}).get("message", e.type)
            yield ServerSentEvent(
                json.dumps(
                    {"error": {"message": message, "type": "server_error", "param": None, "code": e.type}}
                )
            )
    yield ServerSentEvent("[DONE]")
