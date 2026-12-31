"""Agents that think inside Temporal workflows (`queue.temporal_mode: workflow`).

The loop of an agent is code of a workflow. Every request to a model and every tool is an activity, which Temporal shows with
its input, repeats when a worker dies and never repeats once it is done. The life of a run stays as it is in the other modes:
the application claims it, starts the workflow, waits for it and records how it ended. If that process dies, the next one waits
for the same workflow.

A workflow ends when an answer is complete or needs the user, and every step is in a checkpoint too. So the next one begins
where the last ended, whatever version of the application it runs in.
"""

from __future__ import annotations

import asyncio
import contextlib
import copy
import json
import logging
from collections import Counter, OrderedDict, deque
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager
from contextvars import Context, ContextVar, copy_context
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any, Protocol

from pydantic import ConfigDict, PydanticUserError, TypeAdapter
from temporalio import activity, workflow
from temporalio.client import Client, WorkflowFailureError, WorkflowHandle
from temporalio.common import RawValue, RetryPolicy, WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import ApplicationError, FailureError, is_cancelled_exception
from temporalio.service import RPCError, RPCStatusCode
from temporalio.worker import UnsandboxedWorkflowRunner, Worker

from wallet_assistant.adapters.queue.contents import LargeContents, run_of
from wallet_assistant.agent_runtime import trace
from wallet_assistant.agent_runtime.budget import Budget, current_budget
from wallet_assistant.agent_runtime.outside import Call, current_reach
from wallet_assistant.application.actions import ActionService
from wallet_assistant.application.ports import EventBus, Prepared, RunEvent
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain import errors
from wallet_assistant.domain.models import Run

log = logging.getLogger(__name__)
REPLAY_FAILED = "TMPRL1100"  # the code Temporal gives to a workflow that no longer fits its history
CHANGED = "the application was updated while this answer was being written, and it could not go on. What it had already done stays done"
_ERRORS = {
    c.code: c for c in vars(errors).values() if isinstance(c, type) and issubclass(c, errors.AgentburstError)
}
_FILES = {
    c.__name__: c
    for c in (FileNotFoundError, FileExistsError, IsADirectoryError, NotADirectoryError, PermissionError)
}
_running: dict[str, Workflows] = {}
"""By task queue. A workflow is made by Temporal, so it has to find what it works with."""


current_prepared: ContextVar[Prepared] = ContextVar("current_prepared")


def workflow_id() -> str:
    """An id that stays the same when the workflow is rebuilt."""
    return str(workflow.uuid4())


def at_work() -> Workflows:
    """For an activity of a plugin, which does not come through `_activity`."""
    return _running[activity.info().task_queue]


def activity_options(settings: Settings) -> dict[str, Any]:
    q = settings.queue
    return {
        "start_to_close_timeout": timedelta(seconds=settings.runs.timeout_seconds),
        "heartbeat_timeout": timedelta(seconds=q.lost_after_seconds),
        "retry_policy": RetryPolicy(
            initial_interval=timedelta(seconds=0.5),
            maximum_interval=timedelta(seconds=30),
            maximum_attempts=q.max_deliveries,
        ),
    }


def work_channel(run_id: str) -> str:
    """What the process that waits for a workflow needs to know, and nobody else."""
    return f"work-{run_id}"


@workflow.defn(name="Agent", sandboxed=False, failure_exception_types=[Exception])
class AgentWorkflow:
    def __init__(self) -> None:
        self.live: Live | None = None
        self.early = Counter[str]()  # what was used before there was someone to tell

    @workflow.signal
    def used(self, tokens: dict[str, int]) -> None:
        """An activity asked a model of its own, for a judge or a guard. It says so before it ends."""
        if self.live:
            self.live(RunEvent("usage", tokens))
        else:
            self.early.update(tokens)

    @workflow.run
    async def run(self, run_id: str) -> None:
        await _running[workflow.info().task_queue].inside(run_id)


class Reporter:
    """Sends the events of a run in the order in which they were reported, from workflow code or an activity."""

    def __init__(self, send: Callable[[RunEvent], Awaitable[None]], loop: asyncio.AbstractEventLoop) -> None:
        self._send, self._loop = send, loop
        self._waiting = deque[RunEvent]()
        self._task: asyncio.Task[None] | None = None

    def __call__(self, event: RunEvent) -> None:
        self._loop.call_soon_threadsafe(self._take, event)  # workflow code has a thread and a loop of its own

    def _take(self, event: RunEvent) -> None:
        self._waiting.append(event)
        if self._task is None:
            self._task = asyncio.create_task(self._drain())

    async def _drain(self) -> None:
        while self._waiting:
            with contextlib.suppress(Exception):  # an answer does not fail because nobody could watch it
                await self._send(self._waiting[0])
            self._waiting.popleft()
        self._task = None

    async def flush(self) -> None:
        await asyncio.sleep(0)
        while self._task:
            await asyncio.wait({self._task})


class Aside:
    """Reports from one activity. What it used goes to the workflow, which holds the run to its limit."""

    def __init__(self, report: Reporter) -> None:
        self._report, self.used = report, Counter[str]()

    def __call__(self, event: RunEvent) -> None:
        if event.type == "usage":
            self.used.update(event.data)
        else:
            self._report(event)

    async def flush(self) -> None:
        await self._report.flush()


@dataclass
class Work:
    """One workflow, as this process knows it."""

    prepared: Prepared
    report: Aside
    more: dict[str, Any] = field(default_factory=dict)
    """What the runtime keeps for it between activities."""


class Thinking(Protocol):
    """What a runtime does for an agent inside a workflow."""

    def enter(self, work: Work) -> None:
        """Set what the parts of an agent find in context variables. The task that calls it ends with the work."""
        ...

    async def think(self, run_id: str, report: Reporter) -> None:
        """Workflow code: from the last checkpoint to an answer, or to a question to the user."""
        ...

    async def act(self, work: Work, name: str, args: Sequence[RawValue]) -> Any:
        """One activity of an agent."""
        ...


_adapters: dict[Any, TypeAdapter[Any]] = {}


def _adapter(kind: Any) -> TypeAdapter[Any]:
    if kind not in _adapters:
        try:
            _adapters[kind] = TypeAdapter(
                kind, config=ConfigDict(ser_json_bytes="base64", val_json_bytes="base64")
            )
        except PydanticUserError:  # a class that has its own configuration
            _adapters[kind] = TypeAdapter(kind)
    return _adapters[kind]


def failure(e: BaseException) -> ApplicationError:
    """An error of the application is not repeated by Temporal: whoever can try again has done so already."""
    if isinstance(e, errors.AgentburstError):
        return ApplicationError(e.message, type=e.code, non_retryable=True)
    if isinstance(e, ApplicationError):
        return ApplicationError(e.message, *e.details, type=e.type, non_retryable=True)
    return ApplicationError(str(e), type=type(e).__name__, non_retryable=True)


def _causes(e: BaseException | None) -> list[ApplicationError]:
    found = []
    while e is not None:
        if isinstance(e, ApplicationError):
            found.append(e)
        e = e.__cause__
    return found


def original(e: BaseException) -> Exception | None:
    """The error behind one that came through Temporal, where somebody asks what kind it is."""
    for cause in _causes(e):
        if cause.type in _ERRORS:
            return _ERRORS[cause.type](cause.message)
        if cause.type in _FILES:
            return _FILES[cause.type](cause.message)
    return None


class Workflows:
    def __init__(
        self,
        client: Client,
        settings: Settings,
        bus: EventBus,
        contents: LargeContents,
        prepare: Callable[[str], Awaitable[Prepared]],
        actions: ActionService,
        runtime: Thinking,
    ) -> None:
        q = settings.queue
        self._client, self._bus, self._contents = client, bus, contents
        self._prepare, self._actions, self._drain, self.runtime = prepare, actions, actions.drain, runtime
        self._queue = f"{q.topic}-agents"
        self._longest = timedelta(seconds=settings.runs.timeout_seconds)
        self._patience = settings.runs.shutdown_seconds
        self._works: OrderedDict[str, asyncio.Task[Work]] = OrderedDict()
        self._reporters: dict[str, Reporter] = {}
        self._loop = asyncio.get_running_loop()
        self._calls: dict[str, tuple[Context, Any, Call]] = {}
        self._started: dict[str, WorkflowHandle[Any, Any]] = {}

    # --- in the process that has claimed the run ---

    async def execute(self, run: Run, round: int) -> AsyncIterator[RunEvent]:
        """Start the workflow, or wait for the one that is already there, and pass on what it has used."""
        for _ in range(3):
            handle = await self._client.start_workflow(
                AgentWorkflow.run,
                args=[run.id],
                id=f"{self._queue}-{run.id}-{round}",
                task_queue=self._queue,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                id_reuse_policy=WorkflowIDReusePolicy.ALLOW_DUPLICATE,
            )
            self._started[run.id] = handle
            try:
                async for event in self._follow(run.id, handle):
                    yield event
                self._started.pop(run.id, None)
                return
            except WorkflowFailureError as e:
                if REPLAY_FAILED in str(e.cause):
                    if await self._actions.results([run.id]) or (
                        (await self._prepare(run.id)).run.request or {}
                    ).get("changed"):
                        # a new one would not know that, and do it again
                        raise errors.Unavailable(CHANGED) from None
                    log.warning(
                        "a workflow does not fit this version, a new one goes on", extra={"run_id": run.id}
                    )
                    with contextlib.suppress(RPCError):
                        await self._delete(handle.id, handle.first_execution_run_id or "")
                    continue
                raise original(e) or e from None
        raise errors.Unavailable(CHANGED)

    async def _follow(self, run_id: str, handle: WorkflowHandle[Any, Any]) -> AsyncIterator[RunEvent]:
        told: asyncio.Queue[RunEvent | None] = asyncio.Queue()

        async def listen() -> None:
            async for event in self._bus.subscribe(work_channel(run_id)):
                if event:
                    told.put_nowait(event)

        async def wait() -> None:
            await handle.result()
            async with asyncio.timeout(5):  # what it said last may still be on its way
                await over.wait()

        over = asyncio.Event()
        listening, waiting = asyncio.create_task(listen()), asyncio.create_task(wait())
        waiting.add_done_callback(lambda _: told.put_nowait(None))
        try:
            while event := await told.get():
                if event.type != "end":
                    yield event
                elif event.data["run"] == handle.first_execution_run_id:
                    over.set()
            with contextlib.suppress(TimeoutError):
                await waiting
        finally:
            listening.cancel()
            waiting.cancel()
            await asyncio.gather(listening, waiting, return_exceptions=True)

    async def stop(self, run_id: str) -> None:
        """End the workflow of a run that is given up, once its calls to other systems are over."""
        if not (handle := self._started.pop(run_id, None)):
            return
        with contextlib.suppress(RPCError, WorkflowFailureError, TimeoutError):
            await handle.cancel()
            async with asyncio.timeout(self._patience):
                await handle.result()

    async def purge(self, before: datetime) -> None:
        await self._contents.purge(before)

    async def forget(self, run_id: str, rounds: int) -> None:
        """Delete what Temporal has of a run, and what was kept beside it. A workflow is named after the number of decisions before it."""
        for round in range(rounds + 1):
            try:
                await self._delete(f"{self._queue}-{run_id}-{round}")
            except RPCError as e:
                if e.status != RPCStatusCode.NOT_FOUND:  # two decisions at once leave a gap
                    raise
        await self._contents.forget(run_id)
        await self._bus.forget([work_channel(run_id)])

    async def _delete(self, workflow_id: str, run_id: str = "") -> None:
        from temporalio.api.common.v1 import WorkflowExecution
        from temporalio.api.workflowservice.v1 import DeleteWorkflowExecutionRequest

        await self._client.workflow_service.delete_workflow_execution(
            DeleteWorkflowExecutionRequest(
                namespace=self._client.namespace,
                workflow_execution=WorkflowExecution(workflow_id=workflow_id, run_id=run_id),
            )
        )

    # --- in a worker ---

    async def consume(self) -> None:
        """Run until cancelled."""
        _running[self._queue] = self

        @activity.defn(dynamic=True)
        async def anything(args: Sequence[RawValue]) -> Any:
            return await self._activity(args)

        async with Worker(
            self._client,
            task_queue=self._queue,
            workflows=[AgentWorkflow],
            activities=[anything],
            workflow_runner=UnsandboxedWorkflowRunner(),
            graceful_shutdown_timeout=timedelta(seconds=min(5, self._patience)),  # runs had their time before
        ):  # and not `run()`: cancelled right after its start, that would keep the queue occupied
            await asyncio.Event().wait()

    def reporter(self, run_id: str) -> Reporter:
        if run_id not in self._reporters:

            async def send(event: RunEvent) -> None:
                if event.type in ("total", "end", "sources"):
                    await self._bus.publish(work_channel(run_id), event)
                if event.type not in ("total", "end"):
                    await self._bus.publish(run_id, event)

            self._reporters[run_id] = Reporter(send, self._loop)
            if len(self._reporters) > 1000:
                self._reporters.pop(next(iter(self._reporters)))
        return self._reporters[run_id]

    async def _work(self, workflow_id: str, workflow_run_id: str) -> Work:
        """Made once for each workflow in each process. It is not part of what Temporal keeps."""

        async def make() -> Work:
            run_id = run_of(workflow_id)
            return Work(await self._prepare(run_id), Aside(self.reporter(run_id)))

        if workflow_run_id not in self._works:
            self._works[workflow_run_id] = asyncio.create_task(make())
            if len(self._works) > 256:
                self._works.popitem(last=False)
        self._works.move_to_end(workflow_run_id)
        try:
            work = await asyncio.shield(self._works[workflow_run_id])
            return replace(work, report=Aside(self.reporter(work.prepared.run.id)))
        except Exception:
            self._works.pop(workflow_run_id, None)
            raise

    @asynccontextmanager
    async def entered(self) -> AsyncGenerator[Work]:
        """The run to which the current activity belongs, with all that its parts look for."""
        info = activity.info()
        work = await self._work(str(info.workflow_id), str(info.workflow_run_id))
        current_reach.set(None)
        current_prepared.set(work.prepared)
        self.runtime.enter(work)
        try:
            yield work
        finally:
            await self._ended(work)

    async def _ended(self, work: Work) -> None:
        await work.report.flush()
        if work.report.used:
            info = activity.info()
            handle = self._client.get_workflow_handle(str(info.workflow_id), run_id=info.workflow_run_id)
            with contextlib.suppress(RPCError):  # the workflow has been stopped
                await handle.signal(AgentWorkflow.used, dict(work.report.used))

    async def _activity(self, args: Sequence[RawValue]) -> Any:
        info = activity.info()
        work = await self._work(str(info.workflow_id), str(info.workflow_run_id))

        async def beat() -> None:
            while True:
                activity.heartbeat()
                await asyncio.sleep(3)

        async def do() -> Any:
            if not info.is_local:
                self.runtime.enter(work)
                return await self.runtime.act(work, info.activity_type, args)
            token = activity.payload_converter().from_payload(args[0].payload, str)
            context, kind, call = self._calls[token]

            async def called() -> str:
                used = getattr(trace.counts.get(), "used", {})  # so far, as the workflow knows it
                current_reach.set(None)
                current_prepared.set(work.prepared)
                self.runtime.enter(work)
                limit = work.prepared.run.token_limit
                budget = (
                    Budget(limit, used.get("input_tokens", 0) + used.get("output_tokens", 0))
                    if limit
                    else None
                )
                current_budget.set(budget)
                try:
                    text = _adapter(kind).dump_json(await call()).decode()
                except Exception:
                    if budget and budget.spent:  # the framework may have wrapped it in an error of its own
                        raise errors.QuotaExceeded("the token limit of this answer is reached") from None
                    raise
                # Not with a signal: one that arrives while a workflow ends would have it repeat its local activities.
                return json.dumps([text, work.report.used])

            return await asyncio.create_task(called(), context=context)

        beating = None if info.is_local else asyncio.create_task(beat())
        try:
            return await do()
        except asyncio.CancelledError:
            await self._drain(work.prepared.run.id)  # what was sent to another system comes to its end
            raise
        except Exception as e:
            if type(e).__name__ == "CompleteAsyncError":
                raise
            raise failure(e) from e
        finally:
            if beating:
                beating.cancel()
            await (work.report.flush() if info.is_local else self._ended(work))

    # --- inside a workflow ---

    async def inside(self, run_id: str) -> None:
        run, count = workflow.info().run_id, 0

        async def reach(name: str, kind: Any, call: Call) -> Any:
            nonlocal count
            count += 1
            token = f"{run} {count}"
            self._calls[token] = (copy_context(), kind, call)
            try:
                # A local activity runs in the process that runs the workflow, so the work itself need not travel.
                text = await workflow.execute_local_activity(
                    name,
                    args=[token],
                    result_type=str,
                    start_to_close_timeout=self._longest,
                    retry_policy=RetryPolicy(maximum_attempts=1),
                )
            except FailureError as e:
                if is_cancelled_exception(e):
                    raise
                raise original(e) or e from None
            finally:
                self._calls.pop(token, None)
            text, used = json.loads(text)
            if used:
                workflow.instance().used(used)
            return _adapter(kind).validate_json(text)

        current_reach.set(reach)
        try:
            await self.runtime.think(run_id, self.reporter(run_id))
        except BaseException as e:
            if is_cancelled_exception(e):
                raise
            raise failure(original(e) or e) from e
        finally:
            if not workflow.unsafe.is_replaying():
                self.reporter(run_id)(RunEvent("end", {"run": run}))


class Live:
    """Reports from workflow code: at once, and not again when the workflow is rebuilt. Also adds up what was used."""

    def __init__(self, report: Reporter, used: dict[str, int]) -> None:
        self._report, self.used = report, used
        inside = workflow.instance()
        inside.live = self
        if inside.early:
            self(RunEvent("usage", dict(inside.early)))

    def __call__(self, event: RunEvent) -> None:
        if event.type == "usage":
            for k, v in event.data.items():
                self.used[k] = self.used.get(k, 0) + v
            event = RunEvent("total", copy.copy(self.used))
        if not workflow.unsafe.is_replaying():
            self._report(event)
