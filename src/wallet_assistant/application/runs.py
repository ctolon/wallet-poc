"""Run lifecycle: creation, execution, approval, cancellation and recovery."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from wallet_assistant.application.actions import ActionService
from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import (
    AgentRuntime,
    Decisions,
    EventBus,
    Exposure,
    Prepared,
    RunContext,
    RunEvent,
    RunProbe,
    RunWorkflows,
    Telemetry,
    UnitOfWork,
    UowFactory,
)
from wallet_assistant.application.remembering import without_memory
from wallet_assistant.domain.errors import (
    AgentburstError,
    BadRequest,
    Conflict,
    Expired,
    Forbidden,
    NotFound,
    QuotaExceeded,
    ValidationFailed,
)
from wallet_assistant.domain.forms import form_answer
from wallet_assistant.domain.models import (
    ACTIVE_STATUSES,
    ASK_USER,
    Approval,
    ApprovalStatus,
    FlowRun,
    OutboxMessage,
    Principal,
    Run,
    RunStatus,
    Scope,
    Thread,
    Webhook,
    WebhookDelivery,
    allowed,
    args_hash,
    new_id,
    now,
)

log = logging.getLogger(__name__)

Attach = Callable[[UnitOfWork, str, str, list[dict[str, Any]]], Awaitable[list[dict[str, Any]]]]
"""Settles the images of messages for a user and a conversation."""
RUN_JOB = "run.execute"
WEBHOOK_JOB = "webhook.deliver"
END_EVENTS = {"run.succeeded", "run.failed", "run.cancelled", "run.expired", "run.interrupted"}


@dataclass(frozen=True)
class RunPolicy:
    lease_seconds: int
    poll_seconds: float
    timeout_seconds: int
    max_attempts: int
    max_input_chars: int
    shutdown_seconds: float
    tokens_per_day: int  # per user; 0 means no limit
    tokens_per_run: int  # set aside for each run; 0 sets nothing aside
    hitl: Callable[[str], tuple[Sequence[str], int]]  # tool -> (allowed decisions, seconds until expiry)
    step_by_step: bool = False  # give the run back after every step
    queued: bool = False  # the queue calls for every step, also for requests that wait for the answer


def user_of(principal: Principal) -> str:
    if not principal.user_id:
        raise BadRequest("this endpoint needs a user; send X-User-Id with a key that has the act_as scope")
    return principal.user_id


def _wanted(request: dict[str, Any] | None) -> dict[str, Any] | None:
    """What of it concerns the agent."""
    return (
        {k: request[k] for k in ("schema", "tools", "author") if request.get(k)} or None if request else None
    )


def make_title(messages: list[dict[str, Any]]) -> str:
    text = " ".join(str(messages[0]["content"]).split()) or "Image"
    return text if len(text) <= 60 else text[:59].rstrip() + "…"


def summarize(tool: str, args: dict[str, Any]) -> str:
    """Text for the approval screen. Built from the arguments only, never from what the model wrote."""
    return f"{tool}: " + ", ".join(f"{k}={v}" for k, v in args.items())


async def queue_webhooks(uow: UnitOfWork, event: str, payload: dict[str, Any]) -> None:
    hooks: list[Webhook] = await uow.webhooks.find(limit=100)
    for hook in hooks:
        if event in hook.events:
            delivery = await uow.webhook_deliveries.add(WebhookDelivery(hook.id, event, payload))
            await uow.outbox.add(OutboxMessage(WEBHOOK_JOB, delivery.id))


async def end_flows(uow: Any, run: Run) -> None:
    """After a run ended on its way: its flows end with it, unless one has a call whose result nobody knows."""
    for flow in await uow.flows.find(limit=100, run_id=run.id, status=["running", "waiting"]):
        open_ = run.status == RunStatus.FAILED and (
            flow.reason
            or await uow.tool_executions.find(limit=1, flow_id=flow.id, status=["pending", "unknown"])
        )
        if open_:
            await uow.flows.cas(
                flow.id, {}, status="held", reason=flow.reason or "outcome_unknown", updated_at=now()
            )
        else:
            stopped = run.status in (RunStatus.CANCELLED, RunStatus.EXPIRED)
            await uow.flows.cas(
                flow.id, {}, status="cancelled" if stopped else "failed", updated_at=now(), finished_at=now()
            )


class RunService:
    def __init__(
        self,
        uow: UowFactory,
        runtime: AgentRuntime,
        bus: EventBus,
        actions: ActionService,
        audit: Audit,
        telemetry: Telemetry,
        policy: RunPolicy,
        attach: Attach,
    ) -> None:
        self._uow, self._runtime, self._bus, self._actions = uow, runtime, bus, actions
        self._audit, self._telemetry, self._policy, self._attach = audit, telemetry, policy, attach
        self._tasks: set[asyncio.Task[Any]] = set()
        self.workflows: RunWorkflows | None = None  # with queue.temporal_mode: workflow

    def use(self, policy: RunPolicy) -> None:
        """New limits, for what happens from now on."""
        self._policy = policy

    @property
    def max_input_chars(self) -> int:
        return self._policy.max_input_chars

    # --- commands ---

    async def create(
        self,
        principal: Principal,
        agent_ref: str,
        messages: list[dict[str, Any]],
        *,
        thread_id: str | None = None,
        metadata: dict[str, Any] | None = None,
        system_prompt: str | None = None,
        request: dict[str, Any] | None = None,
        ephemeral: bool = False,
        enqueue: bool = False,
        open_thread: bool = False,
        together: Callable[[UnitOfWork, Run], Awaitable[None]] | None = None,
    ) -> Run:
        """`open_thread` starts a conversation under `thread_id` if there is none yet. `together` works in the same transaction."""
        user = user_of(principal)
        if not messages:
            raise ValidationFailed("at least one message is required")
        if system_prompt and not principal.has(
            Scope.AGENTS_WRITE
        ):  # who may change the agent may also try another prompt
            raise Forbidden("system_prompt needs the scope agents:write")
        if sum(len(str(x["content"])) for x in messages) > self._policy.max_input_chars:
            raise ValidationFailed(f"input is longer than {self._policy.max_input_chars} characters")
        if thread_id and ephemeral:  # it would be deleted at the end
            raise ValidationFailed("a one-off run has no conversation")
        async with self._uow() as uow:
            limit = await self._set_aside(uow, user)
            agent = await find_agent(uow, agent_ref, principal)
            wanted = _wanted(request)
            if system_prompt or wanted:
                version = await uow.agent_versions.find(limit=1, agent_id=agent.id, version=agent.version)
                config = version[0].config
                self._runtime.validate(
                    {**config, "system_prompt": system_prompt or config["system_prompt"]}, wanted
                )
            if thread_id:
                await uow.lock(f"thread:{thread_id}")  # it may be being deleted
                thread = await uow.threads.get(thread_id, user_id=user, ephemeral=False)
                if not thread and open_thread:
                    if await uow.threads.get(thread_id):  # another user's
                        raise NotFound("thread not found")
                    thread = await uow.threads.add(Thread(user, agent.id, id=thread_id))
                if not thread:
                    raise NotFound("thread not found")
                if thread.agent_id != agent.id:
                    raise Conflict("the thread belongs to another agent")
            else:
                thread = await uow.threads.add(Thread(user, agent.id, ephemeral=ephemeral))
            if await uow.runs.find(limit=1, thread_id=thread.id, status=list(ACTIVE_STATUSES)):
                raise Conflict("the thread already has an active run")
            run = Run(
                thread.id,
                agent.id,
                agent.version,
                user,
                await self._attach(uow, user, thread.id, messages),
                metadata=metadata or {},
                ephemeral=ephemeral,
                client_headers=principal.client_headers or None,
                groups=principal.member_of,
                system_prompt=system_prompt,
                request={**(request or {}), "trusted": True}
                if principal.has(Scope.AGENTS_WRITE)
                else request,
                token_limit=limit,
            )
            await uow.runs.add(run)  # a partial unique index settles the race between two callers
            title = {} if thread.title or ephemeral else {"title": make_title(messages)}
            await uow.threads.cas(thread.id, {}, updated_at=now(), **title)
            if enqueue:
                await uow.outbox.add(OutboxMessage(RUN_JOB, run.id))
            if together:
                await together(uow, run)
            await uow.commit()
        return run

    async def go_on(self, flow: FlowRun, together: Callable[[UnitOfWork, Run], Awaitable[None]]) -> Run:
        """A run in which an operator lets a flow go on. It has the rights of the run that the flow began in."""
        async with self._uow() as uow:
            await uow.lock(f"thread:{flow.thread_id}")
            before = await uow.runs.get(flow.run_id)
            if not before:
                raise NotFound("the run of this flow is gone")
            if await uow.runs.find(limit=1, thread_id=flow.thread_id, status=list(ACTIVE_STATUSES)):
                raise Conflict("the conversation has an active run; wait until it is over")
            request = {k: v for k, v in (before.request or {}).items() if k != "changed"}
            request["flow"] = {
                "id": flow.id,
                "name": flow.name,
                "call": f"call_{new_id()}",
                "request": flow.data.get("request", ""),
            }
            run = Run(
                flow.thread_id, before.agent_id, before.agent_version, flow.user_id, [{"role": "user", "content": f"(continued by an operator: {flow.name})"}],
                groups=before.groups, system_prompt=before.system_prompt, request=request, token_limit=await self._set_aside(uow, flow.user_id),
            )  # fmt: skip
            await uow.runs.add(run)
            await uow.threads.cas(flow.thread_id, {}, updated_at=now())
            await uow.outbox.add(OutboxMessage(RUN_JOB, run.id))
            await together(uow, run)
            await uow.commit()
        return run

    async def _set_aside(self, uow: UnitOfWork, user: str) -> int | None:
        """The tokens a new run may use. Runs that are still going count with all that was set aside for them."""
        day, each = self._policy.tokens_per_day, self._policy.tokens_per_run
        if not day:
            return each or None
        if each:
            await uow.lock(f"quota:{user}")
        left = day - await uow.tokens_since(user, now() - timedelta(hours=24))
        if left <= 0:
            raise QuotaExceeded("the daily token quota is used up")
        return min(left, each) if each else None

    async def get(self, principal: Principal, run_id: str) -> Run:
        async with self._uow() as uow:
            return await self._owned(uow, principal, run_id)

    async def newest(self, thread_id: str) -> Run:
        async with self._uow() as uow:
            return (await uow.runs.find(limit=1, thread_id=thread_id))[0]

    async def waiting(self, principal: Principal, thread_id: str) -> Run:
        """The run of this conversation that waits for a decision."""
        async with self._uow() as uow:
            found = await uow.runs.find(
                limit=1, thread_id=thread_id, user_id=user_of(principal), status=RunStatus.INTERRUPTED
            )
        if not found:
            raise Conflict("nothing in this thread is waiting for a decision")
        return found[0]

    async def approvals(self, run_id: str) -> list[Approval]:
        async with self._uow() as uow:
            return await uow.approvals.find(run_id=run_id, status=ApprovalStatus.PENDING, ascending=True)

    async def resume(
        self, principal: Principal, run_id: str, decisions: list[dict[str, Any]], *, enqueue: bool
    ) -> Run:
        """Record the user's decision on every pending approval, then let the run continue."""
        async with self._uow() as uow:
            await uow.lock(f"resume:{run_id}")
            run = await self._owned(uow, principal, run_id)
            await find_agent(uow, run.agent_id, principal)
            if run.status != RunStatus.INTERRUPTED:
                raise Conflict(f"the run is {run.status}, not waiting for a decision")
            pending = {
                a.id: a for a in await uow.approvals.find(run_id=run.id, status=ApprovalStatus.PENDING)
            }
            given = {d["approval_id"]: d for d in decisions}
            if len(given) != len(decisions) or set(given) != set(pending):
                raise ValidationFailed("decide every pending approval exactly once", pending=sorted(pending))
            if any(a.expires_at <= now() for a in pending.values()):
                raise Expired("the approval has expired")
            # The run is updated before its approvals, as cancelling and expiry do, so they cannot deadlock.
            updated = await uow.runs.cas(
                run.id,
                {"status": RunStatus.INTERRUPTED},
                status=RunStatus.QUEUED,
                attempt=0,
                lease_until=self._lease(),
                client_headers=principal.client_headers
                or run.client_headers,  # a token may have been renewed
            )
            if not updated:
                raise Conflict("the run is no longer waiting for a decision")
            for approval_id, approval in pending.items():
                kind = given[approval_id]["type"]
                if kind not in approval.allowed_decisions:
                    raise ValidationFailed(f"decision '{kind}' is not allowed for {approval.tool}")
                message = given[approval_id].get("message")
                if kind == "answer" and not (message or "").strip():
                    raise ValidationFailed("an answer needs a message")
                if approval.tool == ASK_USER and kind == "answer" and approval.args.get("form"):
                    message = form_answer(approval.args["form"], message or "")
                status = ApprovalStatus.REJECTED if kind == "reject" else ApprovalStatus.APPROVED
                changed = await uow.approvals.cas(
                    approval_id,
                    {"status": ApprovalStatus.PENDING},
                    status=status,
                    message=message,
                    decided_by=principal.subject,
                    decided_at=now(),
                )
                if not changed:
                    raise Conflict("the approval was already decided")
            if enqueue:
                await uow.outbox.add(OutboxMessage(RUN_JOB, run.id))
            for approval_id, approval in pending.items():
                await self._audit.record(
                    uow, self._audit.ref(run.user_id), f"approval.{given[approval_id]['type']}", f"approval:{approval_id}",
                    tool=approval.tool, args_hash=approval.args_hash, by=principal.kind,
                )  # fmt: skip
            await uow.commit()
        for approval_id, approval in pending.items():
            self._telemetry.approval_decided(approval.tool, given[approval_id]["type"])
        return updated

    async def cancel(self, principal: Principal, run_id: str) -> Run:
        while True:
            async with self._uow() as uow:
                run = await self._owned(uow, principal, run_id)
                if run.status.terminal:
                    return run
                # Not started or waiting for a decision: nothing is executing, so finish it here.
                done = await uow.runs.cas(
                    run.id, {"status": [RunStatus.QUEUED, RunStatus.INTERRUPTED]}, status=RunStatus.CANCELLED, client_headers=None,
                    cancel_requested=True, finished_at=now(),
                )  # fmt: skip
                if done:
                    await self._close_approvals(uow, run.id, ApprovalStatus.CANCELLED)
                    await end_flows(uow, done)
                    await queue_webhooks(uow, "run.cancelled", self._webhook_payload(done))
                flagged = done or await uow.runs.cas(
                    run.id, {"status": RunStatus.RUNNING}, cancel_requested=True
                )
                await uow.commit()
            if done:
                await self._closed(done)
            if flagged:
                return flagged
            # The run changed state between the two updates; look again.

    async def _closed(self, run: Run) -> None:
        """What follows once a run that nobody is executing has been ended."""
        await self._emit(
            run.id, f"run.{run.status}", {"output": None, "error": run.error, "usage": run.usage}
        )
        self._telemetry.run_finished(run.status, None, run.usage)
        with contextlib.suppress(Exception):  # what stays behind has a lifetime of its own
            await self._runtime.run_ended(run.id)
        if run.ephemeral:
            with contextlib.suppress(Exception):
                await self._discard(run)

    # --- execution ---

    def start_inline(self, run_id: str) -> asyncio.Task[None]:
        """Execute in this process. The run outlives the request, so a dropped client loses nothing."""
        task = asyncio.create_task(
            self._through_queue(run_id) if self._policy.queued else self.execute(run_id)
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _through_queue(self, run_id: str) -> None:
        """Leave it to a worker, and wait until it is over or needs a decision."""
        async with self._uow() as uow:
            await uow.outbox.add(OutboxMessage(RUN_JOB, run_id))
            await uow.commit()
        async for event in self._bus.subscribe(run_id):
            if event is None or event.type in END_EVENTS:  # an event may be from before the last decision
                async with self._uow() as uow:
                    run = await uow.runs.get(run_id)
                if not run or run.status not in (RunStatus.QUEUED, RunStatus.RUNNING):
                    return

    async def wait(self, principal: Principal, run_id: str, task: asyncio.Task[None]) -> Run:
        await asyncio.shield(task)
        return await self.get(principal, run_id)

    async def claim(self, run_id: str) -> Run | None:
        """Take the lease. None means the job is a duplicate or the run is already finished."""
        async with self._uow() as uow:
            run = await uow.runs.get(run_id)
            if not run or run.status != RunStatus.QUEUED:
                return None
            claimed = await uow.runs.cas(
                run_id, {"status": RunStatus.QUEUED}, status=RunStatus.RUNNING, attempt=run.attempt + 1,
                lease_owner=new_id(), lease_until=self._lease(), started_at=run.started_at or now(),
            )  # fmt: skip
            await uow.commit()
            return claimed

    async def execute(self, run_id: str) -> None:
        if run := await self.claim(run_id):
            await self.execute_claimed(run)

    async def execute_claimed(self, run: Run) -> str:
        """Execute it to its end, or until it needs a decision. With `queued` one step only; then this says what follows."""
        after = await self._advance(run)
        while after and not self._policy.queued and (again := await self.claim(run.id)):
            after = await self._advance(again)
        return after

    async def _advance(self, run: Run) -> str:
        started, usage = time.monotonic(), dict(run.usage)
        work = asyncio.create_task(self._work(run, usage))
        guard = asyncio.create_task(self._guard(run, work, usage))
        reason: dict[str, Any] | None = None
        status, output = RunStatus.FAILED, None
        try:
            async with asyncio.timeout(self._policy.timeout_seconds):
                probe = await work
            if probe.pending:
                await self._interrupt(run, probe, usage)
                return ""
            if probe.next and self._policy.step_by_step:
                return await self._release(run, probe, usage)
            status, output = RunStatus.SUCCEEDED, probe.output
        except TimeoutError:
            reason = {"code": "timeout", "message": "the run took too long"}
        except asyncio.CancelledError:
            if not guard.done():  # the process is shutting down: leave the lease to expire and be recovered
                work.cancel()
                guard.cancel()
                await self._actions.drain(run.id)
                raise
            if guard.result() == "lost":
                return ""
            status = RunStatus.CANCELLED
        except AgentburstError as e:
            reason = {"code": e.code, "message": e.message}
        except Exception as e:
            log.exception("run failed", extra={"run_id": run.id})
            reason = {"code": "agent_error", "message": f"the agent could not finish ({type(e).__name__})"}
        finally:
            guard.cancel()
        keeper = asyncio.create_task(self._keep_lease(run))
        try:
            if self.workflows and status != RunStatus.SUCCEEDED:
                await self.workflows.stop(run.id)
            await self._actions.drain(run.id)
        finally:
            keeper.cancel()
        await self._finish(run, status, output, reason, usage, time.monotonic() - started)
        return ""

    async def _release(self, run: Run, probe: RunProbe, usage: dict[str, int]) -> str:
        """Give the run back after a step. Whoever claims it next goes on from the checkpoint."""
        async with self._uow() as uow:
            updated = await uow.runs.cas(
                run.id, {"status": RunStatus.RUNNING, "lease_owner": run.lease_owner, "cancel_requested": False},
                status=RunStatus.QUEUED, usage=usage, sources=run.sources, attempt=0, lease_owner=None, lease_until=self._lease(),
            )  # fmt: skip
            await uow.commit()
        if updated:
            return probe.next
        await self._finish(run, RunStatus.CANCELLED, None, None, usage, None)
        return ""

    async def _keep_lease(self, run: Run) -> None:
        """Hold the run while a call that cannot be cancelled comes to its end."""
        while True:
            with contextlib.suppress(Exception):
                async with self._uow() as uow:
                    await uow.runs.cas(
                        run.id,
                        {"status": RunStatus.RUNNING, "lease_owner": run.lease_owner},
                        lease_until=self._lease(),
                    )
                    await uow.commit()
            await asyncio.sleep(self._policy.lease_seconds / 3)

    async def _prepare(self, run: Run) -> tuple[Prepared, RunProbe]:
        async with self._uow() as uow:
            version = await uow.agent_versions.find(limit=1, agent_id=run.agent_id, version=run.agent_version)
            thread = await uow.threads.get(run.thread_id)
            no_memory = await uow.memory_off.get(run.user_id)
            decided = await uow.approvals.find(
                run_id=run.id,
                status=[ApprovalStatus.APPROVED, ApprovalStatus.REJECTED, ApprovalStatus.CONSUMED],
                ascending=True,
            )
        config = version[0].config
        if run.system_prompt:
            config = {**config, "system_prompt": run.system_prompt}
        wanted = _wanted(run.request) or {}
        if config.get("writes_capabilities") or config.get("writes_answer_formats"):
            wanted["author"] = {"agent": run.agent_id, "may": bool((run.request or {}).get("trusted"))}
        if wanted:
            config = {**config, "request": wanted}
        if no_memory:
            config = without_memory(config)

        async def expose() -> None:
            async with self._uow() as uow:
                await uow.threads.cas(run.thread_id, {}, exposed=True)
                await uow.commit()

        async def changes() -> None:
            async with self._uow() as uow:
                await uow.runs.cas(run.id, {}, request={**(run.request or {}), "changed": True})
                await uow.commit()

        ctx = RunContext(
            run.id,
            run.thread_id,
            run.user_id,
            run.agent_id,
            run.attempt,
            run.ephemeral,
            tuple(config.get("knowledge_base_ids", ())),
            config.get("knowledge") or {},
            run.client_headers or {},
            config.get("approvals", {}),
            tuple(run.groups),
            Exposure(bool(thread and thread.exposed), expose),
            lasting=self.workflows is not None,
            changes=changes if self.workflows else None,
            lease=run.lease_owner,
            flow=(run.request or {}).get("flow"),
        )
        # The checkpoint, not the job, says what to do next. That makes a repeated or recovered job safe.
        probe = await self._runtime.probe(run, config)
        decisions = self._decisions(probe, decided) if probe.pending else None
        return Prepared(run, config, ctx, decisions, probe.started, len(decided)), probe

    async def prepare(self, run_id: str) -> Prepared:
        """For whoever executes a run that another process has claimed."""
        async with self._uow() as uow:
            run = await uow.runs.get(run_id)
        if not run:
            raise NotFound("run not found")
        return (await self._prepare(run))[0]

    async def _work(self, run: Run, usage: dict[str, int]) -> RunProbe:
        found, probe = await self._prepare(run)
        config = found.config
        if not (
            self._policy.step_by_step and probe.started and not probe.pending and run.attempt == 1
        ):  # not for every step
            await self._emit(run.id, "run.started", {"attempt": run.attempt, "thread_id": run.thread_id})
        if probe.finished:
            return probe
        if not probe.started:
            await self._settle(run, config)
        if probe.pending and found.decisions is None:
            return probe
        events = (
            self.workflows.execute(run, found.round)
            if self.workflows
            else self._runtime.execute(
                run,
                config,
                found.ctx,
                found.decisions,
                resume=probe.started,
                one_step=self._policy.step_by_step,
            )
        )
        async for event in events:
            if event.type == "usage":
                for k, v in event.data.items():
                    usage[k] = usage.get(k, 0) + v
            elif event.type == "total":
                usage.update(event.data)
            else:
                if event.type == "sources":
                    known = {(x["document_id"], x["text"]) for x in run.sources}
                    run.sources += [
                        x for x in event.data["sources"] if (x["document_id"], x["text"]) not in known
                    ]
                if not self.workflows:  # there the workflow does it
                    await self._emit(run.id, event.type, event.data)
        return await self._runtime.probe(run, config)

    async def _settle(self, run: Run, config: dict[str, Any]) -> None:
        """Tell the model how calls of earlier, broken off runs ended.

        A run that timed out, was cancelled or lost its worker leaves its last tool calls without an answer, and
        the model would assume that they never happened although they may have been applied.
        """
        async with self._uow() as uow:
            earlier = await uow.runs.find(limit=6, thread_id=run.thread_id, id__ne=run.id)
        broken = [r.id for r in earlier if r.status != RunStatus.SUCCEEDED]
        if broken and (results := await self._actions.results(broken)):
            await self._runtime.settle(run, config, results)

    @staticmethod
    def _decisions(probe: RunProbe, decided: list[Approval]) -> Decisions | None:
        by_place = {(a.interrupt_id, a.position): a for a in decided}
        out: Decisions = {}
        for action in probe.pending:
            approval = by_place.get((action.interrupt_id, action.position))
            if approval is None or approval.args_hash != args_hash(action.tool, action.args):
                return None
            if approval.status == ApprovalStatus.REJECTED:
                why = (
                    "did not want to answer"
                    if "answer" in approval.allowed_decisions
                    else "rejected this operation. Do not retry it"
                )
                answer = {"type": "reject", "message": approval.message or f"The user {why}."}
            elif "answer" in approval.allowed_decisions:
                answer = {"type": "answer", "message": approval.message or ""}
            else:
                answer = {"type": "approve"}
            out.setdefault(action.interrupt_id, []).append(answer)
        return out

    async def _guard(self, run: Run, work: asyncio.Task[Any], usage: dict[str, int]) -> str:
        """Extend the lease, note what was used so far and watch for cancellation. Returns why it stopped the work."""
        extended = time.monotonic()
        while True:
            await asyncio.sleep(self._policy.poll_seconds)
            try:
                async with asyncio.timeout(self._policy.lease_seconds / 3), self._uow() as uow:
                    held = await uow.runs.cas(
                        run.id,
                        {"status": RunStatus.RUNNING, "lease_owner": run.lease_owner},
                        lease_until=self._lease(),
                        usage=dict(usage),
                    )
                    await uow.commit()
                extended = time.monotonic()
            except Exception:
                if time.monotonic() - extended < self._policy.lease_seconds / 2:
                    continue
                held = None  # cannot prove the lease is still ours
            if held is None or held.cancel_requested:
                work.cancel()
                return "lost" if held is None else "cancelled"

    async def _interrupt(self, run: Run, probe: RunProbe, usage: dict[str, int]) -> None:
        approvals = []
        async with self._uow() as uow:
            for action in probe.pending:
                theirs = action.tool in (
                    (run.request or {}).get("tools") or {}
                )  # the client runs it and answers
                allowed, ttl = self._policy.hitl(ASK_USER if theirs else action.tool)
                approvals.append(
                    Approval(
                        run.id, run.thread_id, run.user_id, action.interrupt_id, action.position, action.tool, action.args,
                        args_hash(action.tool, action.args), summarize(action.tool, action.args), list(allowed),
                        now() + timedelta(seconds=ttl),
                    )
                )  # fmt: skip
            updated = await uow.runs.cas(
                run.id, {"status": RunStatus.RUNNING, "lease_owner": run.lease_owner, "cancel_requested": False},
                status=RunStatus.INTERRUPTED, usage=usage, sources=run.sources, lease_until=None,
            )  # fmt: skip
            if updated:
                for approval in approvals:
                    await uow.approvals.add(approval)
                await queue_webhooks(uow, "run.interrupted", self._webhook_payload(updated))
                await uow.commit()
        if updated:
            await self._emit(run.id, "run.interrupted", {"approvals": [approval_view(a) for a in approvals]})
        else:
            await self._finish(run, RunStatus.CANCELLED, None, None, usage, None)

    async def _finish(
        self,
        run: Run,
        status: RunStatus,
        output: str | None,
        error: dict[str, Any] | None,
        usage: dict[str, int],
        seconds: float | None,
    ) -> None:
        async with self._uow() as uow:
            updated = await uow.runs.cas(
                run.id, {"status": RunStatus.RUNNING, "lease_owner": run.lease_owner},
                status=status, output=output, error=error, usage=usage, sources=run.sources, finished_at=now(), lease_until=None, client_headers=None,
            )  # fmt: skip
            if not updated:
                return
            await end_flows(uow, updated)
            await queue_webhooks(uow, f"run.{status}", self._webhook_payload(updated))
            await uow.commit()
        await self._emit(run.id, f"run.{status}", {"output": output, "error": error, "usage": usage})
        self._telemetry.run_finished(status, seconds, usage)
        try:
            await self._runtime.run_ended(run.id)
            if run.ephemeral:
                await self._discard(run)
        except Exception:  # the answer is saved and stays right
            log.exception("could not clean up after a run", extra={"run_id": run.id})

    async def _discard(self, run: Run) -> None:
        """Nobody can continue a one-off conversation."""
        async with self._uow() as uow:
            flows = await uow.flows.find(limit=100, thread_id=run.thread_id)
        await self._runtime.forget_flows(flows)
        await self._runtime.delete_thread(run.thread_id)
        if self.workflows:
            await self.workflows.forget(run.id, 0)  # nobody was asked anything
        async with self._uow() as uow:
            await uow.images.delete(thread_id=run.thread_id)
            await uow.commit()

    # --- recovery (called periodically by workers) ---

    async def recover(self) -> int:
        """Requeue runs whose worker died, expire overdue approvals. Safe to run in many workers."""
        touched, closed = 0, []
        async with self._uow() as uow:
            for run in await uow.runs.find(status=RunStatus.RUNNING, lease_until__lt=now()):
                retry = run.attempt < self._policy.max_attempts and not run.cancel_requested
                status = (
                    RunStatus.QUEUED
                    if retry
                    else RunStatus.CANCELLED
                    if run.cancel_requested
                    else RunStatus.FAILED
                )
                changes: dict[str, Any] = {"status": status, "lease_until": self._lease() if retry else None}
                if not retry:
                    changes |= {
                        "finished_at": now(),
                        "client_headers": None,
                        "error": None
                        if run.cancel_requested
                        else {"code": "worker_lost", "message": "the run was interrupted too many times"},
                    }
                if done := await uow.runs.cas(
                    run.id, {"status": RunStatus.RUNNING, "lease_until__lt": now()}, **changes
                ):
                    touched += 1
                    if retry:
                        await uow.outbox.add(OutboxMessage(RUN_JOB, run.id))
                    else:
                        closed.append(done)
                        await end_flows(uow, done)
                        await queue_webhooks(uow, f"run.{status}", self._webhook_payload(done))
            # A process can die between saving a run and starting it; its creation-time lease covers that.
            stale = now() - timedelta(seconds=self._policy.lease_seconds)
            for run in await uow.runs.find(status=RunStatus.QUEUED, lease_until=None, created_at__lt=stale):
                if await uow.runs.cas(
                    run.id, {"status": RunStatus.QUEUED, "lease_until": None}, lease_until=self._lease()
                ):
                    await uow.outbox.add(OutboxMessage(RUN_JOB, run.id))
                    touched += 1
            for run in await uow.runs.find(status=RunStatus.QUEUED, lease_until__lt=now()):
                if await uow.runs.cas(
                    run.id, {"status": RunStatus.QUEUED, "lease_until__lt": now()}, lease_until=self._lease()
                ):
                    await uow.outbox.add(OutboxMessage(RUN_JOB, run.id))
                    touched += 1
            expired: set[str] = set()
            for approval in await uow.approvals.find(status=ApprovalStatus.PENDING, expires_at__lt=now()):
                if approval.run_id in expired:
                    continue
                if done := await uow.runs.cas(
                    approval.run_id,
                    {"status": RunStatus.INTERRUPTED},
                    status=RunStatus.EXPIRED,
                    client_headers=None,
                    finished_at=now(),
                ):
                    expired.add(approval.run_id)
                    closed.append(done)
                    await self._close_approvals(uow, approval.run_id, ApprovalStatus.EXPIRED)
                    await end_flows(uow, done)
                    await queue_webhooks(uow, "run.expired", self._webhook_payload(done))
            await uow.commit()
        for run in closed:
            await self._closed(run)
        return touched + len(expired)

    # --- queries ---

    async def position(self, run_id: str) -> str | None:
        """The newest event so far. A stream opened after a decision starts here, not at the beginning."""
        with contextlib.suppress(Exception):
            return await self._bus.last_id(run_id)
        return None

    async def events(
        self, principal: Principal, run_id: str, after: str | None = None
    ) -> AsyncIterator[RunEvent]:
        """Follow a run. Ends when the run finishes or starts waiting for a decision."""
        await self.get(principal, run_id)
        seen, position, waited = after is not None, after, False
        async for event in self._bus.subscribe(run_id, after):
            if event is not None:
                seen, position, waited = True, event.id, False
                if event.type != "run.interrupted":
                    yield event
                    if event.type in END_EVENTS:
                        return
                    continue
                yield event
            # Idle, or an interrupt that a later resume may already have answered: the database decides.
            run = await self.get(principal, run_id)
            if event is not None and run.status == RunStatus.INTERRUPTED:
                shown = {a["id"] for a in event.data.get("approvals", [])}
                if shown == {a.id for a in await self.approvals(run.id)}:
                    return  # otherwise it is an earlier question; the current one follows
            if event is None and (run.status.terminal or run.status == RunStatus.INTERRUPTED):
                # It may have ended after the bus was found idle: what it said last comes first.
                if not waited and await self._bus.last_id(run_id) not in (None, position):
                    waited = True
                    continue
                if not seen or run.status.terminal:  # the stored events are gone; report the outcome anyway
                    data: dict[str, Any] = {"output": run.output, "error": run.error, "usage": run.usage}
                    if run.status == RunStatus.INTERRUPTED:
                        data = {"approvals": [approval_view(a) for a in await self.approvals(run.id)]}
                    yield RunEvent(f"run.{run.status}", data)
                return

    async def shutdown(self) -> None:
        """Give inline runs a moment to finish; the rest are recovered by a worker."""
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=self._policy.shutdown_seconds)
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _owned(self, uow: UnitOfWork, principal: Principal, run_id: str) -> Run:
        run = await uow.runs.get(run_id, user_id=user_of(principal))
        if not run:
            raise NotFound("run not found")
        return run

    async def _close_approvals(self, uow: UnitOfWork, run_id: str, status: ApprovalStatus) -> None:
        for approval in await uow.approvals.find(run_id=run_id, status=ApprovalStatus.PENDING):
            await uow.approvals.cas(approval.id, {"status": ApprovalStatus.PENDING}, status=status)

    async def _emit(self, run_id: str, type_: str, data: dict[str, Any]) -> None:
        # Live events are a convenience; losing the bus must not fail a run that may have changed something.
        with contextlib.suppress(Exception):
            await self._bus.publish(run_id, RunEvent(type_, data))

    def _lease(self) -> Any:
        return now() + timedelta(seconds=self._policy.lease_seconds)

    @staticmethod
    def _webhook_payload(run: Run) -> dict[str, Any]:
        # Ids and status only: receivers fetch the content through the API with their own credentials.
        return {"run_id": run.id, "thread_id": run.thread_id, "status": run.status}


def approval_view(a: Approval) -> dict[str, Any]:
    return {
        "id": a.id,
        "run_id": a.run_id,
        "thread_id": a.thread_id,
        "tool": a.tool,
        "args": a.args,
        "summary": a.summary,
        "allowed_decisions": a.allowed_decisions,
        "status": a.status,
        "expires_at": a.expires_at.isoformat(),
        "created_at": a.created_at.isoformat(),
    }


async def find_agent(uow: UnitOfWork, ref: str, who: Principal | None = None) -> Any:
    """Look an agent up by id or slug. With `who`, one that is not for them does not exist."""
    agent = await uow.agents.get(ref, deleted_at=None) or next(
        iter(await uow.agents.find(limit=1, slug=ref, deleted_at=None)), None
    )
    if not agent or (who and not allowed(who.member_of, agent.allowed_groups)):
        raise NotFound("agent not found")
    return agent


__all__ = [
    "END_EVENTS",
    "RUN_JOB",
    "WEBHOOK_JOB",
    "Forbidden",
    "RunPolicy",
    "RunService",
    "approval_view",
    "find_agent",
    "queue_webhooks",
    "user_of",
]
