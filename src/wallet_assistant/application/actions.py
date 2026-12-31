"""Rules every tool call that changes another system goes through, whichever agent triggers it.

A write tool calls `ActionService.run`. It writes a ledger entry first, uses up the user's approval, sends the call
with an idempotency key and saves the answer. A call whose answer was lost is never repeated blindly.

While the result of an operation is not known, no other one with the same target leaves for this user, from whichever run
it comes. The target is whom or what it is aimed at, see `Registry.add`; what it says or how much it moves does not count.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import unicodedata
from collections import defaultdict
from collections.abc import Awaitable, Callable, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import RunContext, Telemetry, UowFactory, Waits
from wallet_assistant.domain.errors import (
    ActionFailed,
    ActionUnresolved,
    AgentburstError,
    ArgumentsChanged,
    Conflict,
    Forbidden,
    NotFound,
    OutcomeUnknown,
)
from wallet_assistant.domain.models import Approval, ApprovalStatus, RunStatus, ToolExecution, args_hash, now

log = logging.getLogger(__name__)

OUTCOME_UNKNOWN = "The other system did not confirm the operation. It may have been applied. Do not repeat it; tell the user to check."
UNRESOLVED = "An earlier operation with the same target ({tool}, {at} UTC) has no confirmed result and may have been applied. This one was not sent. Tell the user that it has to be cleared up first, and do not try again."
NOW_RESOLVED = "An earlier operation with the same target ({tool}, {at} UTC) has just been confirmed: {result}. This one was not sent. Tell the user, who can ask again if it is still wanted."
CHANGED = "The step ran again and asks for something else than the first time. Nothing was sent."
RECONCILE_AFTER = timedelta(minutes=2)
OPEN = ["pending", "unknown"]

Result = dict[str, Any]
Call = Callable[[str], Awaitable[Result]]
"""Sends the operation. Gets the idempotency key, which must be passed on to the other system."""
Lookup = Callable[[str, str], Awaitable[Result | None]]
"""Finds the result of an earlier call by user id and idempotency key. None when the system never got the call."""
Target = Sequence[str] | Callable[[RunContext, dict[str, Any]], str | Awaitable[str]]
"""The arguments that say whom or what an operation is aimed at, or a function that finds its lasting id."""


class Unclear(Exception):
    """The other system answered, but its answer does not say whether the operation was applied."""


@dataclass(frozen=True)
class FlowCall:
    """The place of a call in a flow. It stays the same when a step runs again, also in another run."""

    flow_id: str
    call: str
    changed: str = "stop"  # flows.changed_arguments
    accepted: bool = False  # an operator said that the first result counts, whatever the step asks for now


current_flow_call: ContextVar[FlowCall | None] = ContextVar("current_flow_call", default=None)
asking_run: ContextVar[RunContext | None] = ContextVar("asking_run", default=None)
"""For a lookup: the run that wants to know. None when it happens in the background, where nobody's headers are there."""


def same_name(value: Any) -> str:
    """Spaces and capitals do not make another target."""
    return " ".join(unicodedata.normalize("NFKC", str(value)).split()).casefold()


class ActionService:
    def __init__(
        self, uow: UowFactory, audit: Audit, telemetry: Telemetry, needs_approval: Callable[[RunContext, str], bool],
        aim: Callable[[str], tuple[str, Target | None]] = lambda tool: (tool, None),
    ) -> None:  # fmt: skip
        self._uow, self._audit, self._telemetry, self._needs_approval, self._aim = (
            uow,
            audit,
            telemetry,
            needs_approval,
            aim,
        )
        self._lookups: dict[str, Lookup] = {}
        self._resends: set[str] = set()
        self._sending: dict[str, asyncio.Task[Any]] = {}  # by key, in this process
        self._inflight: defaultdict[str, set[asyncio.Task[Any]]] = defaultdict(set)

    def lookup(self, tool: str, find: Lookup, *, resend: bool = True) -> None:
        """Say how to find out what became of a lost call of `tool`. Without this a lost call stays "unknown".

        `resend`: the other system refuses a second operation with the same key, so a call it does not know may be sent again.
        """
        self._lookups[tool] = find
        (self._resends.add if resend else self._resends.discard)(tool)

    async def run(self, ctx: RunContext, call_id: str, tool: str, args: dict[str, Any], call: Call) -> Result:
        task = asyncio.create_task(self._execute(ctx, call_id, tool, args, call))
        self._inflight[ctx.run_id].add(task)
        task.add_done_callback(lambda t: self._inflight[ctx.run_id].discard(t))  # noqa: PLW0108 - the set may be a new one by then
        return await asyncio.shield(task)

    async def drain(self, run_id: str) -> None:
        """Wait for the calls this run already sent to other systems. Cancelling a run must not lose their outcome."""
        while tasks := self._inflight.get(run_id):
            await asyncio.gather(*tasks, return_exceptions=True)
            await asyncio.sleep(0)  # let finished tasks remove themselves
        self._inflight.pop(run_id, None)

    async def _target(self, ctx: RunContext, tool: str, args: dict[str, Any]) -> tuple[str, str | None]:
        """What the operation is and a hash of what it is aimed at; None when that is not known, which stands for everything."""
        operation, target = self._aim(tool)
        if target is None:
            return operation, None
        if callable(target):
            found = target(ctx, args)
            values = [await found if inspect.isawaitable(found) else found]
        else:
            values = [args.get(name) for name in target]
        if any(v is None or v == "" for v in values):
            return operation, None
        return operation, args_hash(operation, {"target": [same_name(v) for v in values]})

    @staticmethod
    async def _blocking(
        uow: Any, user_id: str, key: str, operation: str, target: str | None
    ) -> ToolExecution | None:
        """An operation of this user with the same target whose result nobody knows."""
        after = None
        while rows := await uow.tool_executions.find(
            limit=200, after=after, ascending=True, user_id=user_id, status=OPEN
        ):
            for x in rows:
                if (
                    x.id != key
                    and (x.operation or x.tool) == operation
                    and (x.target_hash is None or target is None or x.target_hash == target)
                ):
                    return x
            after = (rows[-1].created_at, rows[-1].id)
        return None

    async def blocked(self, ctx: RunContext, tool: str, args: dict[str, Any]) -> bool:
        """Whether `run` would refuse the call. Then there is no point in asking the user to approve it."""
        operation, target = await self._target(ctx, tool, args)
        async with self._uow() as uow:
            found = await self._blocking(uow, ctx.user_id, "", operation, target)
        return (
            found is not None
            and found.id not in self._sending
            and not (found.run_id == ctx.run_id and ctx.attempt > 1)
        )

    async def has_entries(self, flow_id: str) -> bool:
        """Whether a flow has done something, or tried to."""
        async with self._uow() as uow:
            return bool(await uow.tool_executions.find(limit=1, flow_id=flow_id))

    async def look(self, ctx: RunContext, tool: str, args: dict[str, Any]) -> str:
        """Before a step of a flow asks for approval. "known": the ledger has the call already. "ask": the user has to
        be asked whatever the settings say, because the step wants something else than the time before."""
        flow = current_flow_call.get()
        if flow is None:
            raise RuntimeError("only steps of flows look first")
        key, digest = f"flow:{flow.call}", args_hash(tool, args)
        operation, target = await self._target(ctx, tool, args)
        async with self._uow() as uow:
            entry, key, again = await self._known(uow, ctx, key, tool, digest, flow)
            if entry is not None:
                return "known"
            blocking = await self._blocking(uow, ctx.user_id, key, operation, target)
        if blocking and blocking.id not in self._sending:
            raise await self._unresolved(ctx, blocking)
        return "ask" if again else ""

    async def _known(
        self, uow: Any, ctx: RunContext, key: str, tool: str, digest: str, flow: FlowCall | None
    ) -> tuple[ToolExecution | None, str, bool]:
        """The entry of this call, or the key for a new one, and whether that is a second attempt with other arguments."""
        entry, n = await uow.tool_executions.get(key), 1
        while flow and entry and (later := await uow.tool_executions.get(f"{key}~{n + 1}")):
            entry, n = later, n + 1
        if (
            entry is None
            and not flow
            and ctx.attempt > 1
            and not await self._approval(uow, ctx, tool, digest)
        ):
            # After a crash the model may have been asked again and produced a new call id for the
            # same operation. Treat it as the one already on the ledger. An unused approval means the
            # user allowed a further identical operation, which is not a repeat.
            same = await uow.tool_executions.find(limit=1, run_id=ctx.run_id, tool=tool, args_hash=digest)
            entry = same[0] if same else None
        if entry is None:
            return None, key, False
        if entry.user_id != ctx.user_id:
            raise Forbidden("this call belongs to another user")
        if entry.args_hash == digest or (flow and flow.accepted):
            return entry, entry.id, False
        if flow and entry.status == "waiting":  # nothing has been sent
            return None, f"{key}~{n + 1}", False
        if flow and entry.status == "failed" and flow.changed == "first_wins":
            return entry, entry.id, False
        if flow and entry.status == "failed" and flow.changed == "ask_user" and not ctx.ephemeral:
            return None, f"{key}~{n + 1}", True
        raise ArgumentsChanged(CHANGED)

    async def _execute(
        self, ctx: RunContext, call_id: str, tool: str, args: dict[str, Any], call: Call
    ) -> Result:
        flow = current_flow_call.get()
        if flow and not call_id.startswith(flow.call):  # not the call of the step itself
            flow = None
        first, digest = f"flow:{call_id}" if flow else f"{ctx.run_id}:{call_id}", args_hash(tool, args)
        operation, target = await self._target(ctx, tool, args)
        while True:
            async with self._uow() as uow:
                await uow.lock(f"action:{ctx.user_id}")
                entry, key, again = await self._known(uow, ctx, first, tool, digest, flow)
                known = entry is not None and entry.status != "waiting"
                if entry is not None and entry.status == "succeeded":
                    return entry.result or {}
                if entry is not None and entry.status == "failed":
                    raise ActionFailed((entry.result or {}).get("error", "the operation was refused"))
                blocking = None if known else await self._blocking(uow, ctx.user_id, key, operation, target)
                if not known and not blocking:
                    if await self._cancelled(uow, ctx):
                        raise Forbidden("the run was cancelled")
                    if entry is not None:  # the user has answered what the other system asked
                        entry = await uow.tool_executions.cas(key, {"status": "waiting"}, status="pending")
                        if entry is None:
                            raise Conflict("this call is under way already")
                    else:
                        if again or self._needs_approval(ctx, tool):
                            await self._consume_approval(uow, ctx, tool, digest)
                        entry = await uow.tool_executions.add(
                            ToolExecution(
                                key,
                                ctx.run_id,
                                ctx.user_id,
                                tool,
                                digest,
                                operation=operation,
                                target_hash=target,
                                flow_id=flow.flow_id if flow else None,
                            )
                        )
                    await self._audit.record(
                        uow, self._audit.ref(ctx.user_id), f"{tool}.started", f"run:{ctx.run_id}", key=key
                    )
                    if current := asyncio.current_task():
                        self._sending[key] = current
                        current.add_done_callback(lambda _, key=key: self._sending.pop(key, None))
                    await uow.commit()
            if not blocking:
                break
            if under_way := self._sending.get(
                blocking.id
            ):  # two calls of one answer: the second waits for the first
                await asyncio.wait({under_way})
                continue
            raise await self._unresolved(ctx, blocking)
        if entry is None:
            raise RuntimeError("no entry was made")
        # The database connection is released here: a slow system must not use up the pool.
        if known:
            # The entry has no final result: send again only if the other system says it never got the call.
            if tool not in self._lookups:
                raise await self._unknown(entry)
            try:
                found = await self._find(entry, ctx)
            except Exception:
                raise await self._unknown(entry) from None
            if found:
                return await self._finish(entry, "succeeded", found)
            if tool not in self._resends:
                raise await self._unknown(entry)
        return await self._send(ctx, entry, call)

    async def _unresolved(self, ctx: RunContext, entry: ToolExecution) -> ActionUnresolved:
        """Asks the other system about the earlier operation. This one is not sent, whatever it says."""
        about, found = {"tool": entry.tool, "at": f"{entry.created_at:%Y-%m-%d %H:%M}"}, None
        with contextlib.suppress(Exception):
            found = await self._find(entry, ctx)
        if found:
            await self._finish(entry, "succeeded", found)
            return ActionUnresolved(
                NOW_RESOLVED.format(**about, result=json.dumps(found, ensure_ascii=False))
            )
        return ActionUnresolved(UNRESOLVED.format(**about))

    async def _find(self, entry: ToolExecution, ctx: RunContext | None = None) -> Result | None:
        find = self._lookups.get(entry.tool)
        if not find:
            return None
        token = asking_run.set(ctx)
        try:
            return await find(entry.user_id, entry.id)
        finally:
            asking_run.reset(token)

    async def _send(self, ctx: RunContext, entry: ToolExecution, call: Call) -> dict[str, Any]:
        try:
            result = await call(entry.id)
        except ActionFailed as e:
            await self._finish(entry, "failed", {"error": e.message})
            raise
        except Waits:
            async with self._uow() as uow:
                await uow.tool_executions.cas(entry.id, {"status": "pending"}, status="waiting")
                await uow.commit()
            raise
        except Exception as e:
            # Timeout, dropped connection, unreadable reply: the other system may have applied it.
            with contextlib.suppress(Exception):
                if found := await self._find(entry, ctx):
                    return await self._finish(entry, "succeeded", found)
            unknown = await self._unknown(entry)
            if isinstance(e, Unclear):
                unknown = OutcomeUnknown(f"{OUTCOME_UNKNOWN} It said: {e}")
            raise unknown from None
        return await self._finish(entry, "succeeded", result)

    async def _unknown(self, entry: ToolExecution) -> OutcomeUnknown:
        await self._finish(entry, "unknown", None)
        return OutcomeUnknown(OUTCOME_UNKNOWN)

    async def _finish(
        self, entry: ToolExecution, status: str, result: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Save the answer. The operation may have happened, so a database hiccup is worth waiting out;
        if it lasts, the entry stays pending and `reconcile` settles it later."""
        for wait in (0.2, 1, 3, None):
            try:
                changed = await self._record(entry, status, result)
                break
            except Exception:
                if wait is None:
                    log.exception("the result of a call could not be saved", extra={"key": entry.id})
                    if status == "failed":
                        return {}
                    raise OutcomeUnknown(OUTCOME_UNKNOWN) from None
                await asyncio.sleep(wait)
        if changed:
            self._telemetry.tool_finished(entry.tool, status)
        return result or {}

    async def _record(self, entry: ToolExecution, status: str, result: Result | None) -> bool:
        # "unknown" never replaces an answer another process already obtained.
        expect = "pending" if status == "unknown" else OPEN
        async with self._uow() as uow:
            if not await uow.tool_executions.cas(
                entry.id, {"status": expect}, status=status, result=result, finished_at=now()
            ):
                return False
            await self._audit.record(
                uow,
                self._audit.ref(entry.user_id),
                f"{entry.tool}.{status}",
                f"run:{entry.run_id}",
                key=entry.id,  # the result is in the ledger, encrypted
            )
            await uow.commit()
        return True

    async def reconcile(self) -> int:
        """Settle calls whose outcome was lost, by asking the other system. Returns how many are still open.

        A call that the other system does not know stays "unknown": whether it can still arrive is for people to judge.
        """
        cutoff, open_ = now() - RECONCILE_AFTER, 0
        after = None
        while rows := await self.unsettled(cutoff, after):
            open_ += await self._reconcile(rows)
            after = (rows[-1].created_at, rows[-1].id)
        self._telemetry.actions_open(open_)
        return open_

    async def unsettled(self, before: datetime, after: Any = None) -> list[ToolExecution]:
        async with self._uow() as uow:
            return await uow.tool_executions.find(
                limit=200, after=after, ascending=True, status=OPEN, created_at__lt=before
            )

    async def settle(
        self, key: str, status: str, note: str, result: Result | None = None, by: str = "operator"
    ) -> None:
        """Close an entry whose outcome people found out themselves. `result` is what the other system would have answered:
        a step of a flow that goes on reads it as if it had."""
        async with self._uow() as uow:
            entry = await uow.tool_executions.get(key)
        if not entry:
            raise NotFound("action not found")
        if entry.status != "unknown" or not await self._record(
            entry, status, {**(result or {}), "note": note, "settled_by": by}
        ):
            raise Conflict(f"only an unknown outcome can be settled; this one is {entry.status}")

    async def _reconcile(self, rows: list[ToolExecution]) -> int:
        open_ = 0
        async with self._uow() as uow:
            active = {
                r.id
                for r in await uow.runs.find(
                    limit=200, id=list({x.run_id for x in rows}), status=[RunStatus.QUEUED, RunStatus.RUNNING]
                )
            }
        for entry in rows:
            if entry.run_id in active:  # its own run will settle it
                continue
            found = None
            with contextlib.suppress(Exception):
                found = await self._find(entry)
            if found:
                await self._finish(entry, "succeeded", found)
                continue
            if entry.status == "pending":
                await self._finish(entry, "unknown", None)
            open_ += 1
        return open_

    async def results(self, run_ids: list[str]) -> dict[str, dict[str, str]]:
        """What the model should be told about earlier calls, by run and tool call id."""
        async with self._uow() as uow:
            rows = await uow.tool_executions.find(limit=200, run_id=run_ids)
            flows = {
                f.id: f.call
                for f in await uow.flows.find(limit=200, id=list({x.flow_id for x in rows if x.flow_id}))
            }
        out: dict[str, dict[str, str]] = {}
        for x in rows:
            if x.status == "succeeded":
                text = json.dumps(x.result, ensure_ascii=False)
            elif x.status == "failed":
                text = tool_error(ActionFailed((x.result or {}).get("error", "the operation was refused")))
            elif x.status == "waiting":
                continue  # nothing was sent
            else:
                text = tool_error(OutcomeUnknown(OUTCOME_UNKNOWN))
            place = f"{flows[x.flow_id]}.{x.id}" if x.flow_id in flows else x.id.removeprefix(f"{x.run_id}:")
            out.setdefault(x.run_id, {})[place] = text
        return out

    async def _cancelled(self, uow: Any, ctx: RunContext) -> bool:
        """Also true for a worker that stalled so long that its run was closed or given to another one."""
        run = await uow.runs.get(ctx.run_id)
        return (
            run is None
            or run.cancel_requested
            or run.status
            not in ((RunStatus.RUNNING, RunStatus.QUEUED) if ctx.lasting else (RunStatus.RUNNING,))
            or (not ctx.lasting and run.attempt != ctx.attempt)
            or (not ctx.lasting and ctx.lease is not None and run.lease_owner != ctx.lease)
        )

    @staticmethod
    async def _approval(uow: Any, ctx: RunContext, tool: str, digest: str) -> Approval | None:
        found = await uow.approvals.find(
            limit=1, run_id=ctx.run_id, tool=tool, args_hash=digest, status=ApprovalStatus.APPROVED
        )
        return found[0] if found else None

    async def _consume_approval(self, uow: Any, ctx: RunContext, tool: str, digest: str) -> None:
        """Second lock on the door: works even if an agent was built without the approval step."""
        found = await self._approval(uow, ctx, tool, digest)
        if not found or not await uow.approvals.cas(
            found.id, {"status": ApprovalStatus.APPROVED}, status=ApprovalStatus.CONSUMED
        ):
            raise Forbidden("this operation has no user approval")


def tool_error(e: AgentburstError) -> str:
    """What the model is told when a tool fails."""
    return json.dumps({"error": e.code, "message": e.message}, ensure_ascii=False)
