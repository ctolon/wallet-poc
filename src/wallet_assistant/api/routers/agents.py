from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Response

from wallet_assistant.api.deps import C, IdempotentRoute, Paged, if_match, require, run_limit
from wallet_assistant.api.schemas import (
    AgentCreate,
    AgentDetail,
    AgentOut,
    AgentPatch,
    AgentVersionOut,
    Listing,
    Page,
    Rollback,
    RunCreate,
    RunOut,
)
from wallet_assistant.api.views import check_streams, run_view, stream_run
from wallet_assistant.domain.models import Agent, Principal, Scope

router = APIRouter(prefix="/v1/agents", tags=["agents"], route_class=IdempotentRoute)
Reader = Annotated[Principal, require(Scope.AGENTS_READ)]
Writer = Annotated[Principal, require(Scope.AGENTS_WRITE)]
Chat = Annotated[Principal, require(Scope.CHAT)]


def view(agent: Agent, config: dict[str, Any] | None = None) -> dict[str, Any]:
    out = {
        k: getattr(agent, k)
        for k in (
            "id",
            "slug",
            "name",
            "description",
            "allowed_groups",
            "version",
            "created_at",
            "updated_at",
        )
    }
    return out if config is None else {**out, "config": config}


def _seen_by(p: Principal) -> Principal | None:
    """Whoever may change agents sees all of them."""
    return None if p.has(Scope.AGENTS_WRITE) else p


def answer(response: Response, agent: Agent, config: dict[str, Any]) -> dict[str, Any]:
    response.headers["ETag"] = f'"{agent.version}"'
    return view(agent, config)


@router.post("", response_model=AgentDetail, status_code=201)
async def create_agent(body: AgentCreate, c: C, p: Writer, response: Response) -> dict[str, Any]:
    return answer(
        response,
        *await c.agents.create(p, body.slug, body.name, body.description, body.config, body.allowed_groups),
    )


@router.get("", response_model=Page[AgentOut])
async def list_agents(c: C, p: Reader, page: Paged) -> dict[str, Any]:
    return page.wrap(await c.agents.list(page.limit, page.after, _seen_by(p)), view)


@router.get("/{agent_id}", response_model=AgentDetail)
async def get_agent(agent_id: str, c: C, p: Reader, response: Response) -> dict[str, Any]:
    return answer(response, *await c.agents.get(agent_id, _seen_by(p)))


@router.patch("/{agent_id}", response_model=AgentDetail)
async def update_agent(
    agent_id: str,
    body: AgentPatch,
    c: C,
    p: Writer,
    response: Response,
    version: Annotated[int | None, Depends(if_match)],
) -> dict[str, Any]:
    result = await c.agents.patch(
        p,
        agent_id,
        name=body.name,
        description=body.description,
        config=body.config,
        expected_version=version,
        allowed_groups=body.allowed_groups,
    )
    return answer(response, *result)


@router.delete("/{agent_id}", status_code=204)
async def delete_agent(agent_id: str, c: C, p: Writer) -> None:
    await c.agents.delete(p, agent_id)


@router.get("/{agent_id}/versions", response_model=Listing[AgentVersionOut])
async def list_versions(agent_id: str, c: C, p: Reader) -> dict[str, Any]:
    fields = ("version", "config", "created_by", "created_at")
    return {
        "data": [{k: getattr(v, k) for k in fields} for v in await c.agents.versions(agent_id, _seen_by(p))]
    }


@router.post("/{agent_id}/rollback", response_model=AgentDetail)
async def rollback(agent_id: str, body: Rollback, c: C, p: Writer, response: Response) -> dict[str, Any]:
    return answer(response, *await c.agents.rollback(p, agent_id, body.version))


@router.post("/{agent_id}/invoke", response_model=RunOut, tags=["runs"], dependencies=[Depends(run_limit)])
async def invoke(agent_id: str, body: RunCreate, c: C, p: Chat, response: Response) -> dict[str, Any]:
    """Run and wait for the answer. `status` is `interrupted` when the user has to approve something."""
    run = await c.runs.create(
        p,
        agent_id,
        body.messages(),
        thread_id=body.thread_id,
        metadata=body.metadata,
        system_prompt=body.system_prompt,
    )
    response.headers["X-Run-Id"] = run.id
    return await run_view(c, await c.runs.wait(p, run.id, c.runs.start_inline(run.id)))


@router.post("/{agent_id}/stream", tags=["runs"], dependencies=[Depends(run_limit)])
async def stream(agent_id: str, body: RunCreate, c: C, p: Chat) -> Response:
    """Run and stream events (SSE). After a dropped connection continue at `/v1/runs/{id}/events`."""
    check_streams(c, p)
    run = await c.runs.create(
        p,
        agent_id,
        body.messages(),
        thread_id=body.thread_id,
        metadata=body.metadata,
        system_prompt=body.system_prompt,
    )
    c.runs.start_inline(run.id)
    return stream_run(c, p, run.id)


@router.post(
    "/{agent_id}/runs",
    response_model=RunOut,
    tags=["runs"],
    status_code=202,
    dependencies=[Depends(run_limit)],
)
async def create_run(agent_id: str, body: RunCreate, c: C, p: Chat, response: Response) -> dict[str, Any]:
    """Queue a run for a worker."""
    run = await c.runs.create(
        p,
        agent_id,
        body.messages(),
        thread_id=body.thread_id,
        metadata=body.metadata,
        system_prompt=body.system_prompt,
        enqueue=True,
    )
    response.headers["Location"] = f"/v1/runs/{run.id}"
    return await run_view(c, run)
