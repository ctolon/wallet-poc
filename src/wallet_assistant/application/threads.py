"""Conversations, user memory, feedback and the user's data rights."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import (
    AgentRuntime,
    EventBus,
    ObjectStorage,
    RunWorkflows,
    Telemetry,
    UowFactory,
)
from wallet_assistant.application.runs import find_agent, user_of
from wallet_assistant.domain.errors import Conflict, NotFound
from wallet_assistant.domain.models import (
    ACTIVE_STATUSES,
    Approval,
    Feedback,
    Memory,
    MemoryOff,
    Principal,
    Run,
    RunStatus,
    SpentTokens,
    Thread,
    now,
)


class ThreadService:
    def __init__(
        self,
        uow: UowFactory,
        runtime: AgentRuntime,
        storage: ObjectStorage | None,
        audit: Audit,
        telemetry: Telemetry,
        bus: EventBus,
        artifacts: Any = None,
    ) -> None:
        self._bus, self._artifacts = bus, artifacts
        self.workflows: RunWorkflows | None = None
        self._uow, self._runtime, self._storage, self._audit, self._telemetry = (
            uow,
            runtime,
            storage,
            audit,
            telemetry,
        )

    async def create(
        self, principal: Principal, agent_ref: str, title: str | None, metadata: dict[str, Any]
    ) -> Thread:
        async with self._uow() as uow:
            agent = await find_agent(uow, agent_ref, principal)
            thread = await uow.threads.add(Thread(user_of(principal), agent.id, title, metadata))
            await uow.commit()
        return thread

    async def get(self, principal: Principal, thread_id: str) -> Thread:
        async with self._uow() as uow:
            thread = await uow.threads.get(thread_id, user_id=user_of(principal), ephemeral=False)
        if not thread:
            raise NotFound("thread not found")
        return thread

    async def list(self, principal: Principal, limit: int, after: Any = None) -> list[Thread]:
        async with self._uow() as uow:
            return await uow.threads.find(
                limit=limit, after=after, user_id=user_of(principal), ephemeral=False
            )

    async def runs(self, principal: Principal, limit: int, after: Any = None, **where: Any) -> list[Run]:
        async with self._uow() as uow:
            return await uow.runs.find(
                limit=limit, after=after, user_id=user_of(principal), ephemeral=False, **where
            )

    async def approvals(
        self, principal: Principal, limit: int, after: Any = None, **where: Any
    ) -> list[Approval]:
        async with self._uow() as uow:
            return await uow.approvals.find(limit=limit, after=after, user_id=user_of(principal), **where)

    async def approval(self, principal: Principal, approval_id: str) -> Approval:
        async with self._uow() as uow:
            found = await uow.approvals.get(approval_id, user_id=user_of(principal))
        if not found:
            raise NotFound("approval not found")
        return found

    async def patch(self, principal: Principal, thread_id: str, **changes: Any) -> Thread:
        await self.get(principal, thread_id)
        async with self._uow() as uow:
            thread = await uow.threads.cas(thread_id, {}, **changes)
            await uow.commit()
        if not thread:
            raise NotFound("thread not found")
        return thread

    async def state(self, principal: Principal, thread_id: str) -> dict[str, Any]:
        return await self._runtime.state(thread_id, await self._config(principal, thread_id))

    async def history(self, principal: Principal, thread_id: str, limit: int) -> list[dict[str, Any]]:
        return await self._runtime.history(thread_id, await self._config(principal, thread_id), limit)

    async def messages(self, principal: Principal, thread_id: str) -> list[dict[str, Any]]:
        return await self._runtime.messages(thread_id, await self._config(principal, thread_id))

    async def branch_before(self, principal: Principal, run_id: str) -> Thread:
        """As `branch`, but without this run, so that its question can be asked again in other words."""
        user = user_of(principal)
        async with self._uow() as uow:
            run = await uow.runs.get(run_id, user_id=user, ephemeral=False)
            if not run:
                raise NotFound("run not found")
            earlier = await uow.runs.find(
                limit=1, thread_id=run.thread_id, status=RunStatus.SUCCEEDED, created_at__lt=run.created_at
            )
            first = (await uow.runs.find(limit=1, thread_id=run.thread_id, ascending=True))[0]
        if earlier:
            return await self.branch(principal, earlier[0].id)
        source = await self.get(principal, run.thread_id)
        # Nothing before it was asked here, but a conversation that branched off began with what it took over.
        if branch := await self._branch(principal, source, first.id, before=True):
            return branch
        return await self.create(principal, source.agent_id, source.title, source.metadata)

    async def branch(self, principal: Principal, run_id: str) -> Thread:
        """A new conversation that begins with this one, up to the end of the run. What came later stays where it is."""
        user = user_of(principal)
        async with self._uow() as uow:
            run = await uow.runs.get(run_id, user_id=user, ephemeral=False)
            source = run and await uow.threads.get(run.thread_id, user_id=user)
            if not run or not source:
                raise NotFound("run not found")
            if run.status != RunStatus.SUCCEEDED:
                raise Conflict("a conversation can only branch off after a finished answer")
        if branch := await self._branch(principal, source, run.id):
            return branch
        raise Conflict("the state after this answer is no longer kept")

    async def _branch(
        self, principal: Principal, source: Thread, run_id: str, before: bool = False
    ) -> Thread | None:
        user = user_of(principal)
        async with self._uow() as uow:
            thread = await uow.threads.add(
                Thread(
                    user,
                    source.agent_id,
                    source.title,
                    source.metadata,
                    exposed=source.exposed,
                    branched_from=source.id,
                )
            )
            await uow.commit()
        try:
            copied = await self._runtime.branch(
                source.id, run_id, thread.id, await self._config(principal, thread.id), before=before
            )
            if copied and self._artifacts:
                await self._artifacts.copy(user, source.id, thread.id)
            await self.get(principal, thread.id)  # the user's data may have been erased meanwhile
        except BaseException:
            await self._runtime.delete_thread(thread.id)
            async with self._uow() as uow:
                if self._artifacts:
                    await self._artifacts.remove(uow, thread_id=thread.id)
                await uow.threads.delete(id=thread.id)
                await uow.commit()
            raise
        return thread

    async def delete(self, principal: Principal, thread_id: str) -> None:
        thread = await self.get(principal, thread_id)
        async with self._uow() as uow:
            await self._remove(uow, thread.id)
            await self._audit.record(
                uow,
                self._audit.ref(thread.user_id),
                "thread.deleted",
                f"thread:{thread.id}",
                by=principal.kind,
            )
            await uow.commit()

    async def feedback(self, principal: Principal, run_id: str, score: int, comment: str | None) -> Feedback:
        user = user_of(principal)
        async with self._uow() as uow:
            if not await uow.runs.get(run_id, user_id=user):
                raise NotFound("run not found")
            await uow.feedback.delete(run_id=run_id, user_id=user)
            entry = await uow.feedback.add(Feedback(run_id, user, score, comment))
            await uow.commit()
        await self._telemetry.score(run_id, score, comment)
        return entry

    # --- memory ---

    async def memories(self, principal: Principal) -> list[Memory]:
        async with self._uow() as uow:
            return await uow.memories.find(limit=500, user_id=user_of(principal))

    async def remembers(self, principal: Principal) -> bool:
        async with self._uow() as uow:
            return not await uow.memory_off.get(user_of(principal))

    async def switch_memory(self, principal: Principal, on: bool) -> None:
        """Off keeps what is there, unread. Deleting it is a request of its own."""
        user = user_of(principal)
        async with self._uow() as uow:
            await uow.memory_off.delete(id=user)
            if not on:
                await uow.memory_off.add(MemoryOff(user))
            await uow.commit()

    async def forget(self, principal: Principal, memory_id: str | None = None) -> int:
        where = {"id": memory_id} if memory_id else {}
        async with self._uow() as uow:
            count = await uow.memories.delete(user_id=user_of(principal), **where)
            await uow.commit()
        if memory_id and not count:
            raise NotFound("memory not found")
        return count

    # --- KVKK / GDPR ---

    async def export(self, principal: Principal) -> dict[str, Any]:
        user = user_of(principal)
        out: dict[str, Any] = {"user_id": user, "threads": []}
        async with self._uow() as uow:
            threads = await _all(uow.threads, user_id=user, ephemeral=False)
            out["runs"] = [
                {
                    "id": r.id,
                    "thread_id": r.thread_id,
                    "status": r.status,
                    "input": r.input,
                    "output": r.output,
                    "created_at": r.created_at,
                }
                for r in await _all(uow.runs, user_id=user)
            ]
            out["memories"] = [
                {"id": x.id, "kind": x.kind, "text": x.text, "created_at": x.created_at}
                for x in await _all(uow.memories, user_id=user)
            ]
            out["schedules"] = [
                {"cron": s.cron, "timezone": s.timezone, "input": s.input}
                for s in await _all(uow.schedules, user_id=user)
            ]
            out["conversation_messages"] = [
                {
                    "from_thread": x.from_thread,
                    "to_thread": x.to_thread,
                    "text": x.text,
                    "created_at": x.created_at,
                }
                for x in await _all(uow.conversation_messages, user_id=user)
            ]
            out["feedback"] = [
                {"run_id": f.run_id, "score": f.score, "comment": f.comment}
                for f in await _all(uow.feedback, user_id=user)
            ]
            out["approvals"] = [
                {"id": a.id, "tool": a.tool, "args": a.args, "status": a.status, "decided_at": a.decided_at}
                for a in await _all(uow.approvals, user_id=user)
            ]
            out["actions"] = [
                {"tool": x.tool, "status": x.status, "result": x.result, "created_at": x.created_at}
                for x in await _all(uow.tool_executions, user_id=user)
            ]  # fmt: skip
            flows = await _all(uow.flows, user_id=user)
            out["files"] = [
                {"id": f.id, "filename": f.filename, "size": f.size}
                for f in await _all(uow.files, owner=f"user:{user}")
            ]
            out["artifacts"] = [
                {
                    "id": x.id,
                    "thread_id": x.thread_id,
                    "path": x.path,
                    "size": x.size,
                    "created_at": x.created_at,
                }
                for x in await _all(uow.artifacts, user_id=user)
            ]
            out["skill_proposals"] = [
                {"name": x.name, "text": x.text, "status": x.status, "created_at": x.created_at}
                for x in await _all(uow.skill_proposals, user_id=user)
            ]
            await self._audit.record(
                uow, self._audit.ref(user), "privacy.exported", "user", by=principal.kind
            )
            await uow.commit()
        out["flows"] = [
            {
                "id": x.id,
                "name": x.name,
                "status": x.status,
                "thread_id": x.thread_id,
                "created_at": x.created_at,
                "state": await self._runtime.flow_state(x),
            }
            for x in flows
        ]
        out["agent_files"] = await self._runtime.files(user)
        for t in threads:
            config = await self._config(principal, t.id)
            out["threads"].append(
                {
                    "id": t.id,
                    "title": t.title,
                    "metadata": t.metadata,
                    "created_at": t.created_at,
                    "messages": await self._runtime.messages(t.id, config),
                }
            )
        return out

    async def erase(self, principal: Principal) -> dict[str, int]:
        """Delete the user's conversations, memory and files.

        The action ledger and the pseudonymous audit trail stay: they are the record of what was done.
        """
        user = user_of(principal)
        async with self._uow() as uow:
            threads = await _all(uow.threads, user_id=user)
            for thread in sorted(threads, key=lambda t: t.id):
                await self._hold(uow, thread.id)  # all of them first: either everything goes or nothing
            for thread in threads:
                await self._remove(uow, thread.id)
            memories = await uow.memories.delete(user_id=user)
            await uow.schedules.delete(user_id=user)
            await uow.credentials.delete(user_id=user)
            await uow.skill_proposals.delete(user_id=user)
            await uow.images.delete(user_id=user)  # also those no message names yet
            notes = await self._runtime.delete_files(user)
            await uow.idempotency.delete(user_id=user)  # these hold copies of earlier answers
            files = await _all(uow.files, owner=f"user:{user}")
            for f in files:  # before the rows go: a failure here leaves the references, so it can be repeated
                if self._storage:
                    await self._storage.delete(f.storage_key)
            if files:
                await uow.files.delete(id=[f.id for f in files])
            await self._audit.record(
                uow,
                self._audit.ref(user),
                "privacy.erased",
                "user",
                by=principal.kind,
                threads=len(threads),
            )
            await uow.commit()
        return {"threads": len(threads), "memories": memories, "files": len(files), "agent_files": notes}

    async def purge(self, older_than: datetime) -> int:
        """Retention: delete conversations nobody has written in since `older_than`."""
        removed = 0
        async with self._uow() as uow:
            old = await uow.threads.find(
                limit=100, ascending=True, order_by="updated_at", updated_at__lt=older_than
            )
        for thread in old:
            async with self._uow() as uow:
                try:
                    await self._hold(uow, thread.id)
                except Conflict:
                    continue
                if not await uow.threads.get(thread.id, updated_at__lt=older_than):
                    continue  # used again since the list was made
                await self._remove(uow, thread.id)
                await self._audit.record(
                    uow, self._audit.ref(thread.user_id), "thread.expired", f"thread:{thread.id}"
                )
                await uow.commit()
            removed += 1
        return removed

    @staticmethod
    async def _hold(uow: Any, thread_id: str) -> None:
        """Until the transaction ends no run can start in this conversation, and none is active."""
        await uow.lock(f"thread:{thread_id}")
        if await uow.runs.find(limit=1, thread_id=thread_id, status=list(ACTIVE_STATUSES)):
            raise Conflict("a run is still active; cancel it first", thread_id=thread_id)

    async def _remove(self, uow: Any, thread_id: str) -> None:
        await self._hold(uow, thread_id)
        # Checkpoints go first: if the transaction then fails, the call can simply be repeated.
        await self._runtime.forget_flows(await _all(uow.flows, thread_id=thread_id))
        await self._runtime.delete_thread(thread_id)
        runs = await _all(uow.runs, thread_id=thread_id)
        await self._bus.forget([r.id for r in runs])
        if self.workflows:
            for r in runs:
                await self.workflows.forget(r.id, len(await _all(uow.approvals, run_id=r.id)))
        for r in runs:  # they still count for the user's quota
            tokens = r.usage.get("input_tokens", 0) + r.usage.get("output_tokens", 0)
            if tokens and r.created_at > now() - timedelta(hours=24):
                await uow.spent_tokens.add(SpentTokens(r.user_id, tokens, r.created_at))
        await self._hand_over(uow, thread_id)
        if self._artifacts:
            await self._artifacts.remove(uow, thread_id=thread_id)
        await uow.threads.delete(id=thread_id)  # runs, approvals and feedback cascade

    async def _hand_over(self, uow: Any, thread_id: str) -> None:
        """Images that a branch of this conversation still shows move there; the rest goes."""
        branches = await _all(uow.threads, branched_from=thread_id)
        if not branches:
            return
        gone, heir = await uow.threads.get(thread_id), branches[0]
        left = {x.id for x in await _all(uow.images, thread_id=thread_id)}
        below = [*branches]
        while left and below:  # also what branched off from a branch
            branch = below.pop(0)
            below += await _all(uow.threads, branched_from=branch.id)
            version = (await uow.agent_versions.find(limit=1, agent_id=branch.agent_id))[0]
            shown = {
                i["id"]
                for m in await self._runtime.messages(branch.id, version.config)
                for i in m.get("images") or []
            }
            for image in left & shown:
                await uow.images.cas(image, {}, thread_id=heir.id)
            left -= shown
        for branch in branches:  # the first one takes the place, so that the others are still found from it
            await uow.threads.cas(
                branch.id, {}, branched_from=gone.branched_from if branch is heir else heir.id
            )

    async def _config(self, principal: Principal, thread_id: str) -> dict[str, Any]:
        thread = await self.get(principal, thread_id)
        async with self._uow() as uow:
            versions = await uow.agent_versions.find(limit=1, agent_id=thread.agent_id)
        return versions[0].config


async def _all(repo: Any, **where: Any) -> list[Any]:
    out: list[Any] = []
    after = None
    while batch := await repo.find(limit=500, after=after, **where):
        out += batch
        after = (batch[-1].created_at, batch[-1].id)
    return out
