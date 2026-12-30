"""A2A (https://a2a-protocol.org): lets other agents use an agent of this service.

A third face of the same runs: a task is a run and a context is a thread, so nothing else is stored. A run that waits
for the user's approval is `input-required`; only the exact reply "approve" or "reject" (or `{"decision": "approve"}`
as data) answers it. A question of the agent is answered with any text.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncGenerator
from contextlib import suppress
from typing import Annotated, Any, NoReturn
from uuid import UUID

from a2a.server.context import ServerCallContext
from a2a.server.events.event_queue import Event
from a2a.server.request_handlers import RequestHandler
from a2a.server.request_handlers.response_helpers import agent_card_to_dict
from a2a.server.routes.common import ServerCallContextBuilder
from a2a.server.routes.jsonrpc_dispatcher import JsonRpcDispatcher
from a2a.types import (
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentSkill,
    APIKeySecurityScheme,
    Artifact,
    HTTPAuthSecurityScheme,
    ListTasksResponse,
    Message,
    Part,
    Role,
    SecurityScheme,
    Task,
    TaskArtifactUpdateEvent,
    TaskState,
    TaskStatus,
    TaskStatusUpdateEvent,
)
from a2a.utils.constants import VERSION_HEADER
from a2a.utils.errors import (
    InvalidParamsError,
    PushNotificationNotSupportedError,
    TaskNotFoundError,
    UnsupportedOperationError,
)
from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from google.protobuf.json_format import MessageToDict

from wallet_assistant.api.deps import C, require, run_limit
from wallet_assistant.api.views import check_streams, counted
from wallet_assistant.application.images import KINDS
from wallet_assistant.domain.errors import AgentburstError, NotFound
from wallet_assistant.domain.models import ASK_USER, Approval, Principal, Run, RunStatus, Scope, new_id

router = APIRouter(prefix="/a2a", tags=["a2a"])
Chat = Annotated[Principal, require(Scope.CHAT)]
ANSWER = "answer"  # artifact id
STARTS = (
    "SendMessage",
    "SendStreamingMessage",
    "message/send",
    "message/stream",
)  # the last two: version 0.3
STATES = {
    RunStatus.QUEUED: TaskState.TASK_STATE_SUBMITTED,
    RunStatus.RUNNING: TaskState.TASK_STATE_WORKING,
    RunStatus.INTERRUPTED: TaskState.TASK_STATE_INPUT_REQUIRED,
    RunStatus.SUCCEEDED: TaskState.TASK_STATE_COMPLETED,
    RunStatus.FAILED: TaskState.TASK_STATE_FAILED,
    RunStatus.CANCELLED: TaskState.TASK_STATE_CANCELED,
    RunStatus.EXPIRED: TaskState.TASK_STATE_FAILED,
}


@router.get("/{agent_id}/.well-known/agent-card.json")
async def card(agent_id: str, c: C, p: Chat) -> JSONResponse:
    agent, _ = await c.agents.get(agent_id, p)
    about = agent.description or agent.name
    url = f"{c.settings.a2a.public_url.rstrip('/')}/a2a/{agent.slug}"
    methods, ways = c.settings.auth.methods, dict[str, SecurityScheme]()
    if "api_key" in methods:
        ways["api_key"] = SecurityScheme(
            api_key_security_scheme=APIKeySecurityScheme(location="header", name="X-API-Key")
        )
    if set(methods) - {"api_key", "basic"}:
        ways["token"] = SecurityScheme(http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Bearer"))
    if "basic" in methods:
        ways["basic"] = SecurityScheme(http_auth_security_scheme=HTTPAuthSecurityScheme(scheme="Basic"))
    described = AgentCard(
        name=agent.name,
        description=about,
        version=str(agent.version),
        supported_interfaces=[AgentInterface(url=url, protocol_binding="JSONRPC", protocol_version="1.0")],
        capabilities=AgentCapabilities(streaming=True, push_notifications=False),
        default_input_modes=["text/plain", *(KINDS if c.settings.features.images else ())],
        default_output_modes=["text/plain"],
        skills=[AgentSkill(id=agent.slug, name=agent.name, description=about, tags=["chat"])],
        security_schemes=ways,
    )
    return JSONResponse(agent_card_to_dict(described))


class _Context(ServerCallContextBuilder):
    def build(self, request: Request) -> ServerCallContext:
        return ServerCallContext(
            state={
                "container": request.app.state.container,
                "principal": request.state.principal,
                "agent": request.path_params["agent_id"],
                "headers": {
                    VERSION_HEADER: request.headers.get(VERSION_HEADER, "")
                },  # the SDK reads the version here
            }
        )


@router.post("/{agent_id}")
async def call(agent_id: str, request: Request, c: C, p: Chat) -> Response:
    """JSON-RPC: SendMessage, SendStreamingMessage, GetTask, CancelTask, ListTasks and SubscribeToTask."""
    await c.agents.get(agent_id, p)
    with suppress(ValueError):  # the dispatcher explains what is wrong with it
        body = json.loads(await request.body())
        if isinstance(body, dict) and body.get("method") in STARTS:  # asking how a task is does not count
            await run_limit(request, Response(), p)
    return await _dispatcher.handle_requests(request)


def _is_image(part: Part) -> bool:
    return part.HasField("raw") and part.media_type.startswith("image/")


def _images(message: Message) -> list[str]:
    return [
        f"data:{p.media_type};base64,{base64.b64encode(p.raw).decode()}"
        for p in message.parts
        if _is_image(p)
    ]


def _text(message: Message) -> str:
    if any(not (part.text or part.HasField("data") or _is_image(part)) for part in message.parts):
        raise InvalidParamsError(message="only text and images as raw bytes are supported")
    return "\n".join(part.text for part in message.parts if part.text).strip()


def _decision(message: Message) -> str | None:
    said = _text(message).lower()
    for part in message.parts:
        if part.HasField("data") and isinstance(data := MessageToDict(part.data), dict):
            said = str(data.get("decision", "")).lower()
    return said if said in ("approve", "reject") else None


def _question(a: Approval) -> str:
    options = ", ".join(str(x) for x in a.args.get("options") or [])
    return f"The agent asks the user: {a.args.get('question', '')}" + (
        f" Options: {options}." if options else ""
    )


def _refuse(e: AgentburstError) -> NoReturn:
    if isinstance(e, NotFound):
        raise TaskNotFoundError(message=e.message) from None
    raise InvalidParamsError(message=e.message) from None


async def _status(c: Any, run: Run) -> TaskStatus:
    text = ""
    if run.status == RunStatus.INTERRUPTED:
        waiting = await c.runs.approvals(run.id)
        text = " ".join(_question(a) for a in waiting if a.tool == ASK_USER)
        if operations := "; ".join(a.summary for a in waiting if a.tool != ASK_USER):
            text = f"{text} The user must approve: {operations}. Reply 'approve' or 'reject'.".strip()
    elif run.error:
        text = run.error.get("message", "the run failed")
    message = Message(message_id=new_id(), role=Role.ROLE_AGENT, parts=[Part(text=text)]) if text else None
    return TaskStatus(state=STATES[run.status], message=message)


async def _task(c: Any, run: Run) -> Task:
    answer = [Artifact(artifact_id=ANSWER, parts=[Part(text=run.output)])] if run.output else []
    return Task(id=run.id, context_id=run.thread_id, status=await _status(c, run), artifacts=answer)


class RunTasks(RequestHandler):
    """Tasks are runs; every call is made with the rights of the caller."""

    @staticmethod
    def _of(context: ServerCallContext) -> tuple[Any, Principal, str]:
        s = context.state
        return s["container"], s["principal"], s["agent"]

    async def _start(self, params: Any, context: ServerCallContext) -> tuple[Run, str | None, Any]:
        """Begin a run, or answer the approval that the named task waits for."""
        c, p, agent = self._of(context)
        message, seen = params.message, None
        try:
            if message.task_id:
                run = await c.runs.get(p, message.task_id)
                if run.status != RunStatus.INTERRUPTED:
                    raise UnsupportedOperationError(message=f"the task is {run.status}; start a new one")
                waiting, decision = await c.runs.approvals(run.id), _decision(message)
                if not decision and any(a.tool != ASK_USER for a in waiting):
                    raise InvalidParamsError(message="reply 'approve' or 'reject'")
                if len({a.tool == ASK_USER for a in waiting}) > 1:
                    raise UnsupportedOperationError(
                        message="the task waits for an answer and an approval at once; give them in the application"
                    )
                seen, said = await c.runs.position(run.id), _text(message)
                answers = [
                    {"approval_id": a.id, "type": "answer", "message": said}
                    if a.tool == ASK_USER
                    else {"approval_id": a.id, "type": decision}
                    for a in waiting
                ]
                run = await c.runs.resume(p, run.id, answers, enqueue=False)
            else:
                text, images = _text(message), _images(message)
                if not (text or images):
                    raise InvalidParamsError(message="the message is empty")
                thread = str(UUID(message.context_id)) if message.context_id else None
                run = await c.runs.create(
                    p,
                    agent,
                    [{"role": "user", "content": text, "images": images}],
                    thread_id=thread,
                    open_thread=True,
                )
        except AgentburstError as e:
            _refuse(e)
        except ValueError:
            raise InvalidParamsError(message="contextId must be a UUID") from None
        return run, seen, c.runs.start_inline(run.id)

    async def on_message_send(self, params: Any, context: ServerCallContext) -> Task | Message:
        c, p, _ = self._of(context)
        run, _, work = await self._start(params, context)
        if not params.configuration.return_immediately:
            await asyncio.shield(work)
            run = await c.runs.get(p, run.id)
        return await _task(c, run)

    async def on_message_send_stream(self, params: Any, context: ServerCallContext) -> AsyncGenerator[Event]:
        c, p, _ = self._of(context)
        self._check(c, p)
        run, seen, _ = await self._start(params, context)
        async for event in self._follow(c, p, run, seen):
            yield event

    async def on_subscribe_to_task(self, params: Any, context: ServerCallContext) -> AsyncGenerator[Event]:
        c, p, _ = self._of(context)
        self._check(c, p)
        run = await self._get(c, p, params.id)
        if run.status.terminal:
            raise UnsupportedOperationError(message=f"the task is {run.status}")
        async for event in self._follow(c, p, run, None):
            yield event

    @staticmethod
    def _check(c: Any, p: Principal) -> None:
        try:
            check_streams(c, p)
        except AgentburstError as e:
            _refuse(e)

    async def _follow(self, c: Any, p: Principal, run: Run, seen: str | None) -> AsyncGenerator[Event]:
        ids: dict[str, Any] = {"task_id": run.id, "context_id": run.thread_id}
        yield await _task(c, run)
        streamed = False
        async for e in counted(c, p, c.runs.events(p, run.id, seen)):
            if e.type == "message.delta":
                piece = Artifact(artifact_id=ANSWER, parts=[Part(text=e.data["text"])])
                yield TaskArtifactUpdateEvent(**ids, artifact=piece, append=streamed)
                streamed = True
            elif e.type == "run.started":
                working = TaskStatus(state=TaskState.TASK_STATE_WORKING)
                yield TaskStatusUpdateEvent(**ids, status=working)
        run = await c.runs.get(p, run.id)
        if run.output:  # the whole answer once more: live text may have been lost or revised
            whole = Artifact(artifact_id=ANSWER, parts=[Part(text=run.output)])
            yield TaskArtifactUpdateEvent(**ids, artifact=whole, append=False, last_chunk=True)
        yield TaskStatusUpdateEvent(**ids, status=await _status(c, run))

    @staticmethod
    async def _get(c: Any, p: Principal, run_id: str) -> Run:
        try:
            return await c.runs.get(p, run_id)
        except AgentburstError as e:
            _refuse(e)

    async def on_get_task(self, params: Any, context: ServerCallContext) -> Task | None:
        c, p, _ = self._of(context)
        return await _task(c, await self._get(c, p, params.id))

    async def on_cancel_task(self, params: Any, context: ServerCallContext) -> Task | None:
        c, p, _ = self._of(context)
        await self._get(c, p, params.id)
        run = await c.runs.cancel(p, params.id)
        for _ in range(100):  # a running task stops at the next check of its lease
            if run.status.terminal:
                break
            await asyncio.sleep(0.1)
            run = await c.runs.get(p, params.id)
        return await _task(c, run)

    async def on_list_tasks(self, params: Any, context: ServerCallContext) -> ListTasksResponse:
        c, p, _ = self._of(context)
        size = min(params.page_size or 20, 100)
        if params.page_token or params.HasField("status_timestamp_after"):
            raise InvalidParamsError(message="only contextId, status and pageSize are supported")
        where: dict[str, Any] = {"thread_id": params.context_id} if params.context_id else {}
        if params.status:
            where["status"] = [ours for ours, theirs in STATES.items() if theirs == params.status]
        runs = await c.threads.runs(p, size, **where)
        return ListTasksResponse(
            tasks=[await _task(c, r) for r in runs], page_size=size, total_size=len(runs)
        )

    async def on_create_task_push_notification_config(self, params: Any, context: Any) -> NoReturn:
        raise PushNotificationNotSupportedError(message="use GET /v1/webhooks or a stream instead")

    async def on_get_extended_agent_card(self, params: Any, context: Any) -> NoReturn:
        raise UnsupportedOperationError(message="the card holds everything")

    on_get_task_push_notification_config = on_create_task_push_notification_config
    on_list_task_push_notification_configs = on_create_task_push_notification_config
    on_delete_task_push_notification_config = on_create_task_push_notification_config


_dispatcher = JsonRpcDispatcher(RunTasks(), context_builder=_Context(), enable_v0_3_compat=True)
