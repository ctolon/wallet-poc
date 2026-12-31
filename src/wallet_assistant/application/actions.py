"""Rules every tool call that changes another system goes through, whichever agent triggers it.

A write tool calls `ActionService.run`. It writes a ledger entry first, uses up the user's approval, sends the call
with an idempotency key and saves the answer. A call whose answer was lost is never repeated blindly.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from collections import defaultdict
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from typing import Any

from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import RunContext, Telemetry, UowFactory
from wallet_assistant.domain.errors import (
    ActionFailed,
    AgentburstError,
    Conflict,
    Forbidden,
    NotFound,
    OutcomeUnknown,
)
from wallet_assistant.domain.models import Approval, ApprovalStatus, RunStatus, ToolExecution, args_hash, now

log = logging.getLogger(__name__)

OUTCOME_UNKNOWN = "The other system did not confirm the operation. It may have been applied. Do not repeat it; tell the user to check."
RECONCILE_AFTER = timedelta(minutes=2)

Result = dict[str, Any]
Call = Callable[[str], Awaitable[Result]]
"""Sends the operation. Gets the idempotency key, which must be passed on to the other system."""
Lookup = Callable[[str, str], Awaitable[Result | None]]
"""Finds the result of an earlier call by user id and idempotency key. None when the system never got the call."""


class ActionService:
    def __init__(
        self,
        uow: UowFactory,
        audit: Audit,
        telemetry: Telemetry,
        needs_approval: Callable[[RunContext, str], bool],
    ) -> None:
        self._uow, self._audit, self._telemetry, self._needs_approval = uow, audit, telemetry, needs_approval
        self._lookups: dict[str, Lookup] = {}
        self._inflight: defaultdict[str, set[asyncio.Task[Any]]] = defaultdict(set)

    def lookup(self, tool: str, find: Lookup) -> None:
        """Say how to find out what became of a lost call of `tool`. Without this a lost call stays "unknown"."""
        self._lookups[tool] = find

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

    async def _execute(
        self, ctx: RunContext, call_id: str, tool: str, args: dict[str, Any], call: Call
    ) -> Result:
        key, digest = f"{ctx.run_id}:{call_id}", args_hash(tool, args)
        async with self._uow() as uow:
            await uow.lock(f"action:{ctx.user_id}")
            entry = await uow.tool_executions.get(key)
            if entry is None and ctx.attempt > 1 and not await self._approval(uow, ctx, tool, digest):
                # After a crash the model may have been asked again and produced a new call id for the
                # same operation. Treat it as the one already on the ledger. An unused approval means the
                # user allowed a further identical operation, which is not a repeat.
                same = await uow.tool_executions.find(limit=1, run_id=ctx.run_id, tool=tool, args_hash=digest)
                entry = same[0] if same else None
            known = entry is not None
            if entry is not None:
                if entry.args_hash != digest:
                    raise Conflict("this call id was already used with different arguments")
                if entry.status == "succeeded":
                    return entry.result or {}
                if entry.status == "failed":
                    raise ActionFailed((entry.result or {}).get("error", "the operation was refused"))
            else:
                if await self._cancelled(uow, ctx):
                    raise Forbidden("the run was cancelled")
                if self._needs_approval(ctx, tool):
                    await self._consume_approval(uow, ctx, tool, digest)
                entry = ToolExecution(key, ctx.run_id, ctx.user_id, tool, digest)
                await uow.tool_executions.add(entry)
                await self._audit.record(
                    uow, self._audit.ref(ctx.user_id), f"{tool}.started", f"run:{ctx.run_id}", key=key
                )
                await uow.commit()
        # The database connection is released here: a slow system must not use up the pool.
        if known:
            # The entry has no final result: send again only if the other system says it never got the call.
            if tool not in self._lookups:
                raise await self._unknown(entry)
            try:
                found = await self._find(entry)
            except Exception:
                raise await self._unknown(entry) from None
            if found:
                return await self._finish(entry, "succeeded", found)
        return await self._send(entry, call)

    async def _find(self, entry: ToolExecution) -> Result | None:
        find = self._lookups.get(entry.tool)
        return await find(entry.user_id, entry.id) if find else None

    async def _send(self, entry: ToolExecution, call: Call) -> dict[str, Any]:
        try:
            result = await call(entry.id)
        except ActionFailed as e:
            await self._finish(entry, "failed", {"error": e.message})
            raise
        except Exception:
            # Timeout, dropped connection, unreadable reply: the other system may have applied it.
            with contextlib.suppress(Exception):
                if found := await self._find(entry):
                    return await self._finish(entry, "succeeded", found)
            raise await self._unknown(entry) from None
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
        expect = "pending" if status == "unknown" else ["pending", "unknown"]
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
                limit=200, after=after, ascending=True, status=["pending", "unknown"], created_at__lt=before
            )

    async def settle(self, key: str, status: str, note: str) -> None:
        """Close an entry whose outcome people found out themselves."""
        async with self._uow() as uow:
            entry = await uow.tool_executions.get(key)
        if not entry:
            raise NotFound("action not found")
        if entry.status != "unknown" or not await self._record(
            entry, status, {"note": note, "settled_by": "operator"}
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
        out: dict[str, dict[str, str]] = {}
        for x in rows:
            if x.status == "succeeded":
                text = json.dumps(x.result, ensure_ascii=False)
            elif x.status == "failed":
                text = tool_error(ActionFailed((x.result or {}).get("error", "the operation was refused")))
            else:
                text = tool_error(OutcomeUnknown(OUTCOME_UNKNOWN))
            out.setdefault(x.run_id, {})[x.id.removeprefix(f"{x.run_id}:")] = text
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
