"""Settings and skills that change while the application runs, with `features.live_config`."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Response

from wallet_assistant.api.deps import C, Paged, if_match, require
from wallet_assistant.api.schemas import ConfigRollback, SkillFiles
from wallet_assistant.application.proposals import SkillProposals
from wallet_assistant.domain.errors import NotFound
from wallet_assistant.domain.models import LiveVersion, Principal, Scope, SkillProposal
from wallet_assistant.live import LiveConfig

router = APIRouter(prefix="/v1/admin", tags=["live configuration"])
Admin = Annotated[Principal, require(Scope.ADMIN)]


def _live(c: C) -> LiveConfig:
    return c.live


Live = Annotated[LiveConfig, Depends(_live)]


def _entry(x: LiveVersion) -> dict[str, Any]:
    return {"version": x.version, "author": x.author, "created_at": x.created_at, "value": x.value}


def _answer(response: Response, view: dict[str, Any]) -> dict[str, Any]:
    response.headers["ETag"] = f'"{view["version"]}"'
    return view


@router.get("/config")
async def read_config(live: Live, p: Admin, response: Response) -> dict[str, Any]:
    """`changes` is what was changed here; `in_use` is the result together with the configuration files."""
    return _answer(response, live.view())


@router.patch("/config")
async def change_config(
    body: dict[str, Any],
    live: Live,
    p: Admin,
    response: Response,
    version: Annotated[int | None, Depends(if_match)],
) -> dict[str, Any]:
    """A JSON Merge Patch: maps are merged, and null takes a change back. All or nothing."""
    return _answer(response, await live.change(p, body, version))


@router.get("/config/history")
async def config_history(live: Live, p: Admin) -> dict[str, Any]:
    return {"data": [_entry(x) for x in await live.history()]}


@router.post("/config/rollback")
async def roll_back(body: ConfigRollback, live: Live, p: Admin, response: Response) -> dict[str, Any]:
    """Makes an earlier version the newest one again. Version 0 is the state without changes."""
    return _answer(response, await live.rollback(p, body.version))


@router.post("/config/reload")
async def reload(live: Live, p: Admin) -> dict[str, Any]:
    """Look for changes now, instead of after `live_config.refresh_seconds`. Only this process does."""
    return {"changed": await live.refresh(), "version": live.version}


@router.get("/skills")
async def list_skills(live: Live, p: Admin) -> dict[str, Any]:
    return {"data": await live.skills()}


@router.get("/skills/{name}")
async def read_skill(name: str, live: Live, p: Admin) -> dict[str, Any]:
    return {"name": name, **_entry(await live.skill(name))}


@router.put("/skills/{name}")
async def save_skill(name: str, body: SkillFiles, live: Live, p: Admin) -> dict[str, Any]:
    """Add a skill or replace the one that was added here. The next run uses it."""
    return {"name": name, "version": (await live.put_skill(p, name, body.files)).version}


@router.delete("/skills/{name}", status_code=204)
async def delete_skill(name: str, live: Live, p: Admin) -> None:
    await live.delete_skill(p, name)


def _proposals(c: C) -> SkillProposals:
    if not c.proposals:
        raise NotFound("features.skill_proposals is off")
    return c.proposals


Proposals = Annotated[SkillProposals, Depends(_proposals)]


def _proposal(x: SkillProposal) -> dict[str, Any]:
    return {
        k: getattr(x, k)
        for k in ("id", "name", "agent_id", "text", "status", "decided_by", "decided_at", "created_at")
    }


@router.get("/skill-proposals")
async def list_proposals(
    proposals: Proposals,
    p: Admin,
    page: Paged,
    status: Literal["pending", "approved", "rejected"] | None = None,
) -> dict[str, Any]:
    """Skills that agents wrote. Read the text: once approved, agents follow it."""
    return page.wrap(await proposals.list(status, page.limit, page.after), _proposal)


@router.post("/skill-proposals/{proposal_id}/approve")
async def approve_proposal(proposal_id: str, proposals: Proposals, p: Admin) -> dict[str, Any]:
    """Saves the skill and gives it to the agent that proposed it, as a new version of that agent."""
    return _proposal(await proposals.decide(p, proposal_id, True))


@router.post("/skill-proposals/{proposal_id}/reject")
async def reject_proposal(proposal_id: str, proposals: Proposals, p: Admin) -> dict[str, Any]:
    return _proposal(await proposals.decide(p, proposal_id, False))
