"""Graph flows that outlive their run: what is saved of them, and what an operator may do when one is stuck."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from wallet_assistant.application.actions import ActionService
from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import AgentRuntime, FlowPolicy, RunContext, Telemetry, UowFactory
from wallet_assistant.application.runs import RunService
from wallet_assistant.domain.errors import AgentburstError, Conflict, Forbidden, NotFound
from wallet_assistant.domain.models import (
    ACTIVE_STATUSES,
    FlowProposal,
    FlowRun,
    Principal,
    Run,
    Scope,
    ToolExecution,
    now,
)
from wallet_assistant.domain.pii import redact

ENDED = ("completed", "failed", "cancelled")
OPEN = ["pending", "unknown"]


def flow_id(*parts: str) -> str:
    """The same call finds the same flow, also in another process."""
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:32]


class FlowRecords:
    """For the engines in agent_runtime/flows."""

    def __init__(self, uow: UowFactory) -> None:
        self._uow = uow

    async def begin(
        self, run: RunContext, call: str, name: str, engine: str, *, keeps: str = "run"
    ) -> FlowRun:
        """The flow behind a tool call: a new one, or the one that a crash, a question or an operator interrupted."""
        taken_up = run.flow if run.flow and run.flow["call"] == call and run.flow["name"] == name else None
        id = (
            taken_up["id"]
            if taken_up
            else flow_id(run.thread_id, name)
            if keeps == "conversation"
            else flow_id(run.run_id, call)
        )
        async with self._uow() as uow:
            await uow.lock(f"flow:{id}")
            found = await uow.flows.get(id, user_id=run.user_id)
            if found is None:
                found = await uow.flows.add(
                    FlowRun(id, run.user_id, run.thread_id, run.run_id, call, name, engine)
                )
            elif taken_up or (found.call == call and found.run_id == run.run_id):
                ended = found.status in ENDED
                found = (
                    await uow.flows.cas(
                        id,
                        {},
                        run_id=run.run_id,
                        call=call,
                        updated_at=now(),
                        **({} if ended else {"status": "running", "reason": None}),
                    )
                    or found
                )
            elif found.status == "held":
                raise Conflict(
                    "The last request of this kind waits for an operator. Tell the user; do not try again."
                )
            else:  # the next round of a flow that is kept with the conversation
                other = await uow.runs.get(found.run_id)
                if found.status in ("running", "waiting") and other and other.status in ACTIVE_STATUSES:
                    raise Conflict("this flow is under way already")
                found = await uow.flows.cas(
                    id, {}, run_id=run.run_id, call=call, status="running", reason=None, data={}, updated_at=now(), finished_at=None
                ) or found  # fmt: skip
            await uow.commit()
        return found

    async def begun(self, run: RunContext, call: str) -> bool:
        """Whether this call has been at work before: in another process, before a question, or before an operator took over."""
        if run.flow and run.flow["call"] == call:
            return True
        async with self._uow() as uow:
            return bool(await uow.flows.find(limit=1, run_id=run.run_id, call=call))

    async def save(
        self, id: str, data: dict[str, Any], status: str | None = None, reason: str | None = None
    ) -> None:
        changes: dict[str, Any] = (
            {"status": status, "reason": reason, "finished_at": now() if status in ENDED else None}
            if status
            else {}
        )
        async with self._uow() as uow:
            await uow.flows.cas(id, {}, data=data, updated_at=now(), **changes)
            await uow.commit()


def _masked(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _masked(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(v) for v in value]
    if isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool)):
        text = redact(str(value))
        return text if isinstance(value, str) or text != str(value) else value
    return value


class FlowService:
    def __init__(
        self,
        uow: UowFactory,
        runtime: AgentRuntime,
        runs: RunService,
        actions: ActionService,
        audit: Audit,
        telemetry: Telemetry,
        policy: Callable[[], FlowPolicy],
    ) -> None:
        self._uow, self._runtime, self._runs, self._actions, self._audit, self._telemetry, self._policy = (
            uow,
            runtime,
            runs,
            actions,
            audit,
            telemetry,
            policy,
        )

    # --- reading ---

    @staticmethod
    def sees_all(principal: Principal) -> bool:
        return principal.has(Scope.FLOWS_READ)

    async def find(self, principal: Principal, limit: int, after: Any = None, **where: Any) -> list[FlowRun]:
        if not self.sees_all(principal):
            where["user_id"] = principal.user_id or ""
        async with self._uow() as uow:
            return await uow.flows.find(limit=limit, after=after, **where)

    async def get(self, principal: Principal, id: str) -> FlowRun:
        async with self._uow() as uow:
            found = await uow.flows.get(
                id, **({} if self.sees_all(principal) else {"user_id": principal.user_id or ""})
            )
        if not found:
            raise NotFound("flow not found")
        return found

    async def show(self, principal: Principal, id: str) -> dict[str, Any]:
        """The owner sees how far it is. Who may read all flows also sees its values, masked, and that is on record."""
        flow = await self.get(principal, id)
        out = self.view(flow) | {"steps": await self._steps(flow)}
        if not self.sees_all(principal):
            return out
        async with self._uow() as uow:
            actions = await uow.tool_executions.find(limit=200, ascending=True, flow_id=id)
            proposals = await uow.flow_proposals.find(limit=20, flow_id=id, status="pending")
        about = self._runtime.flow_about(flow.name)
        out |= {
            "state": _masked(await self._runtime.flow_state(flow)), "editable": about["editable"],
            "actions": [self._action(flow, x) for x in actions], "unresolved": self._unresolved(flow, actions),
            "warnings": [f"{x.tool} was done already ({x.id.removeprefix('flow:')}). It is not sent again." for x in actions if x.status == "succeeded"],
            "proposals": [self._proposal(p) for p in proposals],
        }  # fmt: skip
        await self._read(principal, flow)
        return out

    async def history(self, principal: Principal, id: str, limit: int) -> list[dict[str, Any]]:
        flow = await self.get(principal, id)
        found = await self._runtime.flow_history(flow, limit)
        if not self.sees_all(principal):
            return [{k: x[k] for k in ("at", "next")} for x in found]
        await self._read(principal, flow)
        return [_masked(x) for x in found]

    async def _steps(self, flow: FlowRun) -> list[dict[str, Any]]:
        found = await self._runtime.flow_history(flow, 100)
        return [{"step": step, "at": x["at"]} for x in reversed(found) for step in x["next"]]

    async def _read(self, principal: Principal, flow: FlowRun) -> None:
        await self._note(principal, flow, "flow.read")

    async def _note(self, principal: Principal, flow: FlowRun, action: str, **detail: Any) -> None:
        async with self._uow() as uow:
            await self._audit.record(
                uow,
                self._audit.ref(principal.subject),
                action,
                f"flow:{flow.id}",
                by=principal.kind,
                user=self._audit.ref(flow.user_id),
                **detail,
            )
            await uow.commit()

    @staticmethod
    def view(flow: FlowRun) -> dict[str, Any]:
        return {
            k: getattr(flow, k)
            for k in (
                "id",
                "name",
                "engine",
                "status",
                "reason",
                "thread_id",
                "run_id",
                "created_at",
                "updated_at",
                "finished_at",
            )
        }

    @staticmethod
    def _action(flow: FlowRun, x: ToolExecution) -> dict[str, Any]:
        call = x.id.removeprefix("flow:")
        return {
            "call": call, "tool": x.tool, "status": x.status, "result": _masked(x.result), "created_at": x.created_at,
            "changed": call in (flow.data.get("changed") or {}),
        }  # fmt: skip

    @staticmethod
    def _unresolved(flow: FlowRun, actions: list[ToolExecution]) -> list[dict[str, Any]]:
        """What keeps the flow from going on."""
        out = [
            {"call": x.id.removeprefix("flow:"), "tool": x.tool, "why": x.status}
            for x in actions
            if x.status in OPEN
        ]
        return out + [
            {"call": call, "tool": about["tool"], "why": "arguments_changed"}
            for call, about in (flow.data.get("changed") or {}).items()
        ]

    @staticmethod
    def _proposal(p: FlowProposal) -> dict[str, Any]:
        return {
            "id": p.id,
            "flow_id": p.flow_id,
            "kind": p.kind,
            "data": _masked(p.data),
            "status": p.status,
            "created_at": p.created_at,
        }

    # --- changing ---

    async def _held(self, principal: Principal, id: str) -> FlowRun:
        if not principal.has(Scope.FLOWS_WRITE):
            raise Forbidden("the 'flows:write' scope is required")
        async with self._uow() as uow:
            flow = await uow.flows.get(id)
        if not flow:
            raise NotFound("flow not found")
        if flow.status != "held":
            raise Conflict(f"only a flow that is held can be changed; this one is {flow.status}")
        return flow

    async def settle(
        self,
        principal: Principal,
        id: str,
        call: str,
        status: str,
        note: str,
        result: dict[str, Any] | None = None,
    ) -> None:
        """Record what became of a call, after asking the other system. `accept`: the first result counts, although the
        step asked for something else when it ran again."""
        flow = await self._held(principal, id)
        base = call.split("~")[0]
        async with self._uow() as uow:
            entry = await uow.tool_executions.get(f"flow:{call}", flow_id=id)
        if not entry:
            raise NotFound("this flow has no such call")
        changed = {**(flow.data.get("changed") or {})}
        if status == "accept":
            if base not in changed:
                raise Conflict("the step did not ask for anything else")
            if entry.status in OPEN:
                raise Conflict("find out first whether it was done, then settle it as succeeded or failed")
        else:
            await self._actions.settle(entry.id, status, note, result, by=self._audit.ref(principal.subject))
        if changed.pop(base, None):
            data = {**flow.data, "changed": changed, "accepted": [*(flow.data.get("accepted") or []), base]}
            async with self._uow() as uow:
                await uow.flows.cas(id, {"status": "held"}, data=data, updated_at=now())
                await uow.commit()
        await self._note(principal, flow, "flow.settled", call=call, status=status, note=note)

    async def close(self, principal: Principal, id: str, reason: str) -> None:
        """Give it up. Nothing that was done is taken back."""
        flow = await self._held(principal, id)
        async with self._uow() as uow:
            if await uow.tool_executions.find(limit=1, flow_id=id, status=OPEN):
                raise Conflict("settle its open calls first")
            await uow.flows.cas(
                id, {"status": "held"}, status="cancelled", updated_at=now(), finished_at=now()
            )
            await uow.commit()
        await self._note(principal, flow, "flow.closed", reason=reason)

    async def edit(
        self, principal: Principal, id: str, values: dict[str, Any], reason: str
    ) -> dict[str, Any]:
        flow = await self._held(principal, id)
        await self._runtime.flow_edit(flow, values, dry=True)
        return await self._propose(principal, flow, "edit", {"values": values, "reason": reason})

    async def resume(self, principal: Principal, id: str, reason: str) -> dict[str, Any]:
        flow = await self._held(principal, id)
        await self._ready(flow)
        return await self._propose(principal, flow, "resume", {"reason": reason})

    async def _ready(self, flow: FlowRun) -> None:
        async with self._uow() as uow:
            actions = await uow.tool_executions.find(limit=200, flow_id=flow.id)
        if open_ := self._unresolved(flow, actions):
            raise Conflict("the flow has calls whose result is not settled", unresolved=open_)

    async def _propose(
        self, principal: Principal, flow: FlowRun, kind: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        how = self._policy().edit if kind == "edit" else self._policy().resume
        if how == "off":
            raise Forbidden(f"flows.operator.{kind} is off")
        if how == "one":
            return await self._apply(principal, flow, kind, data)
        async with self._uow() as uow:
            proposal = await uow.flow_proposals.add(
                FlowProposal(flow.id, kind, data, await self._version(flow), principal.subject)
            )
            await uow.commit()
        await self._note(
            principal, flow, f"flow.{kind}_proposed", proposal=proposal.id, reason=data["reason"]
        )
        return {"proposal": self._proposal(proposal)}

    async def decide(self, principal: Principal, proposal_id: str, approve: bool) -> dict[str, Any]:
        async with self._uow() as uow:
            proposal = await uow.flow_proposals.get(proposal_id)
        if not proposal or not principal.has(Scope.FLOWS_WRITE):
            raise NotFound("proposal not found")
        if approve and proposal.proposed_by == principal.subject:
            raise Forbidden("somebody else has to approve it")
        flow = await self._held(principal, proposal.flow_id)
        if approve and proposal.version != await self._version(flow):
            raise Conflict("the flow has changed since this was proposed")
        if approve and proposal.kind == "resume":
            await self._ready(flow)
        async with self._uow() as uow:
            done = await uow.flow_proposals.cas(
                proposal.id, {"status": "pending"}, status="approved" if approve else "rejected", decided_by=principal.subject, decided_at=now()
            )  # fmt: skip
            await uow.commit()
        if not done:
            raise Conflict("this was decided already")
        if approve:
            try:
                return await self._apply(principal, flow, proposal.kind, proposal.data)
            except AgentburstError:  # such as a conversation that is in use: it can be approved again later
                async with self._uow() as uow:
                    await uow.flow_proposals.cas(
                        proposal.id,
                        {"status": "approved"},
                        status="pending",
                        decided_by=None,
                        decided_at=None,
                    )
                    await uow.commit()
                raise
        await self._note(principal, flow, f"flow.{proposal.kind}_rejected", proposal=proposal.id)
        return {}

    async def _version(self, flow: FlowRun) -> str:
        """What a proposal was made for: also settling a call in between makes it void."""
        kept = json.dumps(flow.data, sort_keys=True, default=str)
        return flow_id(
            flow.run_id,
            str(flow.edits),
            kept,
            json.dumps(await self._runtime.flow_state(flow), sort_keys=True, default=str),
        )

    async def _apply(
        self, principal: Principal, flow: FlowRun, kind: str, data: dict[str, Any]
    ) -> dict[str, Any]:
        if kind == "resume":
            run = await self._go_on(flow)
            await self._note(principal, flow, "flow.resumed", run=run.id, reason=data["reason"])
            return {"run_id": run.id}
        await self._note(principal, flow, "flow.edited", fields=sorted(data["values"]), reason=data["reason"])
        await self._runtime.flow_edit(flow, data["values"])
        kept = {k: v for k, v in flow.data.items() if k not in ("said", "waiting")} | {
            "edited": True
        }  # what the user approved was something else
        async with self._uow() as uow:
            await uow.flows.cas(flow.id, {}, data=kept, edits=flow.edits + 1, updated_at=now())
            await uow.commit()
        return {}

    async def _go_on(self, flow: FlowRun) -> Run:
        """A new run in the same conversation. The user is asked again for whatever still needs an approval."""
        kept = {k: v for k, v in flow.data.items() if k not in ("said", "waiting")}

        async def together(uow: Any, run: Run) -> None:
            if not await uow.flows.cas(
                flow.id,
                {"status": "held", "run_id": flow.run_id},
                run_id=run.id,
                status="running",
                data=kept,
                updated_at=now(),
            ):
                raise Conflict("somebody else has let it go on")

        return await self._runs.go_on(flow, together)

    # --- called periodically ---

    async def count_held(self) -> int:
        async with self._uow() as uow:
            held = await uow.flows.count(status="held")
        self._telemetry.flows_held(held)
        return held

    async def purge(self, before: datetime) -> int:
        """Retention: forget flows that ended before then. One that waits or is held stays."""
        async with self._uow() as uow:
            old = await uow.flows.find(limit=100, ascending=True, status=[*ENDED], finished_at__lt=before)
        for flow in old:
            await self._runtime.forget_flows([flow])
            async with self._uow() as uow:
                await uow.flows.delete(id=flow.id)
                await uow.commit()
        return len(old)
