"""Graph flows that ran, wait, or are held, and what an operator does with one of them."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from wallet_assistant.api.deps import C, Paged, authenticate, require
from wallet_assistant.api.schemas import (
    FlowChanged,
    FlowDetail,
    FlowEdit,
    FlowHistoryEntry,
    FlowOut,
    FlowReason,
    FlowSettle,
    FlowStatus,
    Listing,
    Page,
)
from wallet_assistant.application.flows import FlowService
from wallet_assistant.domain.errors import Forbidden
from wallet_assistant.domain.models import Principal, Scope

router = APIRouter(prefix="/v1/flows", tags=["flows"])


async def _reader(principal: Annotated[Principal, Depends(authenticate)]) -> Principal:
    if not (principal.has(Scope.CHAT) or principal.has(Scope.FLOWS_READ)):
        raise Forbidden("the 'chat' or the 'flows:read' scope is required")
    return principal


Reader = Annotated[Principal, Depends(_reader)]
Operator = Annotated[Principal, require(Scope.FLOWS_WRITE)]


@router.get("", response_model=Page[FlowOut])
async def list_flows(
    c: C, p: Reader, page: Paged, status: FlowStatus | None = None, thread_id: str | None = None
) -> dict[str, Any]:
    """Newest first. Without the scope `flows:read`, those of the user."""
    where = {k: v for k, v in {"status": status, "thread_id": thread_id}.items() if v}
    return page.wrap(await c.flows.find(p, page.limit, page.after, **where), FlowService.view)


@router.get("/{flow_id}", response_model=FlowDetail, response_model_exclude_unset=True)
async def get_flow(flow_id: str, c: C, p: Reader) -> dict[str, Any]:
    """The user sees which steps are done. With the scope `flows:read` also the state, masked, and what keeps the flow from going on; that is written to the audit log."""
    return await c.flows.show(p, flow_id)


@router.get("/{flow_id}/history", response_model=Listing[FlowHistoryEntry], response_model_exclude_unset=True)
async def flow_history(
    flow_id: str, c: C, p: Reader, limit: Annotated[int, Query(ge=1, le=100)] = 50
) -> dict[str, Any]:
    """The state after every step, newest first. A flow written with pydantic-graph has only the newest one."""
    return {"data": await c.flows.history(p, flow_id, limit)}


@router.post("/{flow_id}/edit", response_model=FlowChanged)
async def edit_flow(flow_id: str, body: FlowEdit, c: C, p: Operator) -> dict[str, Any]:
    """Correct fields that the flow names in `editable`. What the user has approved is asked again. With `flows.operator.edit: two` this is a proposal."""
    return await c.flows.edit(p, flow_id, body.values, body.reason)


@router.post("/{flow_id}/resume", response_model=FlowChanged)
async def resume_flow(flow_id: str, body: FlowReason, c: C, p: Operator) -> dict[str, Any]:
    """Let it go on from its last saved step, in a new run of the same conversation. 409 while the result of a call is not settled."""
    return await c.flows.resume(p, flow_id, body.reason)


@router.post("/{flow_id}/close", status_code=204)
async def close_flow(flow_id: str, body: FlowReason, c: C, p: Operator) -> None:
    """Give it up. Nothing that was done is taken back."""
    await c.flows.close(p, flow_id, body.reason)


@router.post("/{flow_id}/actions/{call:path}/settle", status_code=204)
async def settle_action(flow_id: str, call: str, body: FlowSettle, c: C, p: Operator) -> None:
    """Record what became of a call, after asking the other system. `accept`: the first result counts, although the step asked for something else the second time."""
    await c.flows.settle(p, flow_id, call, body.status, body.note, body.result)


@router.post("/proposals/{proposal_id}/approve", response_model=FlowChanged)
async def approve_proposal(proposal_id: str, c: C, p: Operator) -> dict[str, Any]:
    """Somebody else than who proposed it. 409 when the flow has changed since."""
    return await c.flows.decide(p, proposal_id, True)


@router.post("/proposals/{proposal_id}/reject", response_model=FlowChanged)
async def reject_proposal(proposal_id: str, c: C, p: Operator) -> dict[str, Any]:
    return await c.flows.decide(p, proposal_id, False)
