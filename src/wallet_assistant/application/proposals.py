"""Skills that agents propose. An administrator reads each one, and only then agents use it."""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from typing import Any

import yaml

from wallet_assistant.application.agents import AgentService
from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import RunContext, UowFactory
from wallet_assistant.domain.errors import ActionFailed, Conflict, NotFound
from wallet_assistant.domain.models import Principal, SkillProposal, now

MOST_WAITING = 20
MAX_CHARS = 20_000


class SkillProposals:
    def __init__(
        self,
        uow: UowFactory,
        audit: Audit,
        agents: AgentService,
        save: Callable[[Principal, str, dict[str, str]], Awaitable[Any]],
    ) -> None:
        self._uow, self._audit, self._agents, self._save = uow, audit, agents, save

    async def propose(self, run: RunContext, name: str, description: str, instructions: str) -> str:
        """Text only: a skill with scripts is written by people."""
        if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name) or len(name) > 64:
            raise ActionFailed(
                "the name has lower-case letters, digits and single hyphens, 64 characters at most"
            )
        if (
            not description.strip()
            or not instructions.strip()
            or len(description) > 1000
            or len(instructions) > MAX_CHARS
        ):
            raise ActionFailed(
                f"a skill needs a description of at most 1000 characters and instructions of at most {MAX_CHARS}"
            )
        header = yaml.safe_dump(
            {"name": name, "description": " ".join(description.split())}, allow_unicode=True, sort_keys=False
        )
        async with self._uow() as uow:
            await uow.lock(f"proposals:{run.user_id}")
            waiting = await uow.skill_proposals.find(
                limit=MOST_WAITING, user_id=run.user_id, status="pending"
            )
            if any(x.name == name for x in waiting):
                return "A proposal with this name is waiting already."
            if len(waiting) >= MOST_WAITING:
                raise ActionFailed(
                    "too many proposals are waiting; try again once an administrator has looked at them"
                )
            made = await uow.skill_proposals.add(
                SkillProposal(
                    run.user_id, run.agent_id, name, f"---\n{header}---\n\n{instructions.strip()}\n"
                )
            )
            await self._audit.record(
                uow,
                self._audit.ref(run.user_id),
                "skill.proposed",
                f"skill:{name}",
                proposal=made.id,
                agent=run.agent_id,
            )
            await uow.commit()
        return "Proposed. It can be used once an administrator has approved it."

    async def list(self, status: str | None, limit: int, after: Any = None) -> list[SkillProposal]:
        where: dict[str, Any] = {"status": status} if status else {}
        async with self._uow() as uow:
            return await uow.skill_proposals.find(limit=limit, after=after, **where)

    async def decide(self, principal: Principal, proposal_id: str, approve: bool) -> SkillProposal:
        """Approved, it becomes a skill of the live configuration, and the agent that wrote it gets it."""
        async with self._uow() as uow:
            found = await uow.skill_proposals.get(proposal_id)
        if not found:
            raise NotFound("proposal not found")
        if found.status != "pending":
            raise Conflict(f"this proposal was {found.status} already")
        if approve:
            await self._save(principal, found.name, {"SKILL.md": found.text})
            _, config = await self._agents.get(found.agent_id)
            if found.name not in (skills := config.get("skills") or []):
                await self._agents.patch(
                    principal,
                    found.agent_id,
                    name=None,
                    description=None,
                    config={"skills": [*skills, found.name]},
                    expected_version=None,
                )
        status = "approved" if approve else "rejected"
        async with self._uow() as uow:
            done = await uow.skill_proposals.cas(
                proposal_id,
                {"status": "pending"},
                status=status,
                decided_by=principal.subject,
                decided_at=now(),
            )
            if not done:
                raise Conflict("somebody else has decided meanwhile")
            await self._audit.record(
                uow, principal.subject, f"skill.{status}", f"skill:{found.name}", proposal=found.id
            )
            await uow.commit()
        return done
