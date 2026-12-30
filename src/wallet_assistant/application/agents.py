"""Agent definitions. Every change creates a version; runs stay on the version they started with."""

from __future__ import annotations

from typing import Any

from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import AgentRuntime, UowFactory
from wallet_assistant.application.runs import find_agent
from wallet_assistant.domain.errors import Conflict, NotFound, PreconditionFailed, ValidationFailed
from wallet_assistant.domain.models import Agent, AgentVersion, Principal, allowed, now


class AgentService:
    def __init__(self, uow: UowFactory, runtime: AgentRuntime, audit: Audit) -> None:
        self._uow, self._runtime, self._audit = uow, runtime, audit

    async def create(
        self,
        principal: Principal,
        slug: str,
        name: str,
        description: str,
        config: dict[str, Any],
        allowed_groups: list[str] | None = None,
    ) -> tuple[Agent, dict[str, Any]]:
        config = self._runtime.validate(config)
        async with self._uow() as uow:
            if await uow.agents.find(limit=1, slug=slug, deleted_at=None):
                raise Conflict(f"an agent with slug '{slug}' already exists")
            await self._check_kbs(uow, config)
            agent = await uow.agents.add(Agent(slug, name, description, allowed_groups or []))
            await uow.agent_versions.add(AgentVersion(agent.id, 1, config, principal.subject))
            await self._audit.record(uow, principal.subject, "agent.created", f"agent:{agent.id}", slug=slug)
            await uow.commit()
        return agent, config

    async def get(self, ref: str, who: Principal | None = None) -> tuple[Agent, dict[str, Any]]:
        async with self._uow() as uow:
            agent = await find_agent(uow, ref, who)
            return agent, (await self._version(uow, agent.id, agent.version)).config

    async def list(self, limit: int, after: Any = None, who: Principal | None = None) -> list[Agent]:
        """With `who`, only those that they may use."""
        out: list[Agent] = []
        async with self._uow() as uow:
            while len(out) < limit:
                batch = await uow.agents.find(limit=limit, after=after, deleted_at=None)
                out += [a for a in batch if not who or allowed(who.member_of, a.allowed_groups)]
                if len(batch) < limit:
                    break
                after = (batch[-1].created_at, batch[-1].id)
        return out[:limit]

    async def patch(
        self,
        principal: Principal,
        ref: str,
        *,
        name: str | None,
        description: str | None,
        config: dict[str, Any] | None,
        expected_version: int | None,
        allowed_groups: list[str] | None = None,
    ) -> tuple[Agent, dict[str, Any]]:
        async with self._uow() as uow:
            agent = await find_agent(uow, ref)
            if expected_version is not None and expected_version != agent.version:
                raise PreconditionFailed("the agent changed since you read it", current_version=agent.version)
            current = (await self._version(uow, agent.id, agent.version)).config
            # A field set to null goes back to its default.
            chosen = {k: v for k, v in {**current, **(config or {})}.items() if v is not None}
            merged = self._runtime.validate(chosen) if config else current
            await self._check_kbs(uow, merged)
            return await self._new_version(
                uow,
                principal,
                agent,
                merged,
                "agent.updated",
                name=name or agent.name,
                description=agent.description if description is None else description,
                allowed_groups=agent.allowed_groups if allowed_groups is None else allowed_groups,
            )

    async def rollback(self, principal: Principal, ref: str, version: int) -> tuple[Agent, dict[str, Any]]:
        async with self._uow() as uow:
            agent = await find_agent(uow, ref)
            old = await self._version(uow, agent.id, version)
            # Validate again: a tool or model the old version used may be gone.
            return await self._new_version(
                uow, principal, agent, self._runtime.validate(old.config), "agent.rolled_back"
            )

    async def versions(self, ref: str, who: Principal | None = None) -> list[AgentVersion]:
        async with self._uow() as uow:
            agent = await find_agent(uow, ref, who)
            return await uow.agent_versions.find(limit=200, agent_id=agent.id)

    async def delete(self, principal: Principal, ref: str) -> None:
        async with self._uow() as uow:
            agent = await find_agent(uow, ref)
            await uow.agents.cas(agent.id, {}, deleted_at=now())
            await self._audit.record(uow, principal.subject, "agent.deleted", f"agent:{agent.id}")
            await uow.commit()

    async def _new_version(
        self,
        uow: Any,
        principal: Principal,
        agent: Agent,
        config: dict[str, Any],
        action: str,
        **changes: Any,
    ) -> tuple[Agent, dict[str, Any]]:
        updated = await uow.agents.cas(
            agent.id, {"version": agent.version}, version=agent.version + 1, updated_at=now(), **changes
        )
        if not updated:
            raise PreconditionFailed("the agent was changed by someone else")
        await uow.agent_versions.add(AgentVersion(agent.id, updated.version, config, principal.subject))
        await self._audit.record(uow, principal.subject, action, f"agent:{agent.id}", version=updated.version)
        await uow.commit()
        return updated, config

    @staticmethod
    async def _version(uow: Any, agent_id: str, version: int) -> AgentVersion:
        found = await uow.agent_versions.find(limit=1, agent_id=agent_id, version=version)
        if not found:
            raise NotFound("agent version not found")
        return found[0]

    @staticmethod
    async def _check_kbs(uow: Any, config: dict[str, Any]) -> None:
        for kb in config.get("knowledge_base_ids", ()):
            if not await uow.knowledge_bases.get(kb):
                raise ValidationFailed(f"knowledge base '{kb}' does not exist")
