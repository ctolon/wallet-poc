from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Any

from fastapi import APIRouter, Query

from wallet_assistant.api.deps import C, Paged, require
from wallet_assistant.api.schemas import (
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    ApiKeyRotate,
    AuditEntry,
    FeatureInfo,
    FeedbackOut,
    Listing,
    Page,
    ToolInfo,
    Usage,
    WebhookCreate,
    WebhookCreated,
    WebhookOut,
)
from wallet_assistant.domain.errors import NotFound
from wallet_assistant.domain.models import ApiKey, Principal, Scope, Webhook, now
from wallet_assistant.domain.pii import redact
from wallet_assistant.summary import harness

router = APIRouter(prefix="/v1/admin", tags=["admin"])
webhooks_router = APIRouter(prefix="/v1/webhooks", tags=["webhooks"])
Admin = Annotated[Principal, require(Scope.ADMIN)]


def key_view(k: ApiKey) -> dict[str, Any]:
    return {
        f: getattr(k, f)
        for f in ("id", "name", "prefix", "scopes", "groups", "expires_at", "revoked_at", "created_at")
    }


@router.post("/api-keys", response_model=ApiKeyCreated, status_code=201)
async def create_key(body: ApiKeyCreate, c: C, p: Admin) -> dict[str, Any]:
    """The key is shown only in this response."""
    entity, plain = await c.api_keys.create(p.subject, body.name, body.scopes, body.expires_at, body.groups)
    return {**key_view(entity), "key": plain}


@router.get("/api-keys", response_model=Page[ApiKeyOut])
async def list_keys(c: C, p: Admin, page: Paged) -> dict[str, Any]:
    return page.wrap(await c.api_keys.list(page.limit, page.after), key_view)


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_key(key_id: str, c: C, p: Admin) -> None:
    await c.api_keys.revoke(p.subject, key_id)


@router.post("/api-keys/{key_id}/rotate", response_model=ApiKeyCreated, status_code=201)
async def rotate_key(key_id: str, body: ApiKeyRotate, c: C, p: Admin) -> dict[str, Any]:
    entity, plain = await c.api_keys.rotate(p.subject, key_id, body.grace_seconds)
    return {**key_view(entity), "key": plain}


@router.get("/audit-logs", response_model=Page[AuditEntry])
async def audit_logs(
    c: C, p: Admin, page: Paged, action: str | None = None, resource: str | None = None
) -> dict[str, Any]:
    where = {k: v for k, v in {"action": action, "resource": resource}.items() if v}
    async with c.uow() as uow:
        rows = await uow.audit_logs.find(limit=page.limit, after=page.after, **where)  # type: ignore[arg-type]
    return page.wrap(
        rows,
        lambda a: {
            f: getattr(a, f)
            for f in ("seq", "id", "created_at", "actor", "action", "resource", "detail", "hash")
        },
    )


@router.get("/usage", response_model=Usage)
async def usage(
    c: C, p: Admin, since: datetime | None = None, until: datetime | None = None
) -> dict[str, Any]:
    """Runs and tokens per day, agent and status. Covers the last 30 days unless dates are given."""
    until = until or now()
    since = since or until - timedelta(days=30)
    async with c.uow() as uow:
        return {"since": since, "until": until, "data": await uow.usage(since, until)}


@router.get("/feedback", response_model=Page[FeedbackOut])
async def feedback(
    c: C, p: Admin, page: Paged, score: Annotated[int | None, Query(ge=-1, le=1)] = None
) -> dict[str, Any]:
    """User ratings, newest first. Comments are redacted and the user is not named."""
    where: dict[str, Any] = {} if score is None else {"score": score}
    async with c.uow() as uow:
        rows = await uow.feedback.find(limit=page.limit, after=page.after, **where)
    return page.wrap(
        rows,
        lambda f: {
            "id": f.id, "run_id": f.run_id, "score": f.score, "comment": f.comment and redact(f.comment), "created_at": f.created_at,
        },
    )  # fmt: skip


@router.get("/features", response_model=FeatureInfo)
async def features(c: C, p: Admin) -> dict[str, Any]:
    s = c.settings
    ports = [n for n in ("queue", "eventbus", "vector", "storage") if hasattr(s, n)]
    backends = {name: getattr(s, name).backend for name in ports}
    return {
        "features": s.features.model_dump(),
        "backends": backends,
        "models": {k: {"provider": m.provider, "model": m.model} for k, m in s.llm.models.items()},
    }


@router.get("/tools", response_model=Listing[ToolInfo])
async def tools(c: C, p: Admin) -> dict[str, Any]:
    return {"data": c.runtime.tools()}


@router.get("/harness")
async def harness_summary(c: C, p: Admin) -> dict[str, Any]:
    """What is running: features, backends, models, tools, skills, and every agent with the parts of its harness."""
    if not c.settings.features.harness_info:
        raise NotFound("features.harness_info is off")
    return await harness(c)


def webhook_view(w: Webhook) -> dict[str, Any]:
    return {f: getattr(w, f) for f in ("id", "url", "events", "created_at")}


@webhooks_router.post("", response_model=WebhookCreated, status_code=201)
async def create_webhook(body: WebhookCreate, c: C, p: Admin) -> dict[str, Any]:
    """The signing secret is shown only in this response."""
    hook = await c.webhooks.create(p, body.url, body.events)
    return {**webhook_view(hook), "secret": hook.secret}


@webhooks_router.get("", response_model=Page[WebhookOut])
async def list_webhooks(c: C, p: Admin, page: Paged) -> dict[str, Any]:
    return page.wrap(await c.webhooks.list(page.limit, page.after), webhook_view)


@webhooks_router.delete("/{webhook_id}", status_code=204)
async def delete_webhook(webhook_id: str, c: C, p: Admin) -> None:
    await c.webhooks.delete(p, webhook_id)
