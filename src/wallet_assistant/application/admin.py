"""API keys, webhooks and their delivery."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from wallet_assistant.application.audit import Audit
from wallet_assistant.application.ports import UowFactory, WebhookSender
from wallet_assistant.application.runs import WEBHOOK_JOB
from wallet_assistant.domain.errors import NotFound, ValidationFailed
from wallet_assistant.domain.models import (
    ApiKey,
    OutboxMessage,
    Principal,
    Scope,
    Webhook,
    WebhookDelivery,
    new_id,
    now,
)

log = logging.getLogger(__name__)
KEY_PREFIX = "abk_"
WEBHOOK_EVENTS = {"run.succeeded", "run.failed", "run.cancelled", "run.expired", "run.interrupted"}


class ApiKeyService:
    def __init__(self, uow: UowFactory, audit: Audit, pepper: str) -> None:
        self._uow, self._audit, self._pepper = uow, audit, pepper.encode()

    def _hash(self, key: str) -> str:
        return hmac.new(self._pepper, key.encode(), hashlib.sha256).hexdigest()

    async def create(
        self,
        actor: str,
        name: str,
        scopes: list[str],
        expires_at: datetime | None = None,
        groups: list[str] | None = None,
    ) -> tuple[ApiKey, str]:
        if unknown := set(scopes) - set(Scope):
            raise ValidationFailed(f"unknown scopes: {', '.join(sorted(unknown))}")
        async with self._uow() as uow:
            entity, plain = self._make(name, scopes, expires_at, groups or [])
            await uow.api_keys.add(entity)
            await self._audit.record(
                uow,
                actor,
                "api_key.created",
                f"api_key:{entity.id}",
                name=name,
                scopes=scopes,
                groups=entity.groups,
            )
            await uow.commit()
        return entity, plain

    def _make(
        self, name: str, scopes: list[str], expires_at: datetime | None, groups: list[str]
    ) -> tuple[ApiKey, str]:
        prefix = secrets.token_hex(6)
        plain = f"{KEY_PREFIX}{prefix}_{secrets.token_urlsafe(32)}"
        return ApiKey(name, prefix, self._hash(plain), scopes, expires_at, groups), plain

    async def ensure(
        self, actor: str, name: str, scopes: list[str], plain: str, groups: list[str] | None = None
    ) -> bool:
        """Register a key that was generated elsewhere, such as a deployment secret. True when it is new."""
        prefix, _, secret = plain.removeprefix(KEY_PREFIX).partition("_")
        if not plain.startswith(KEY_PREFIX) or len(prefix) != 12 or len(secret) < 32:
            raise ValidationFailed(
                f"the key must look like {KEY_PREFIX}<12 characters>_<32 or more characters>"
            )
        if unknown := set(scopes) - set(Scope):
            raise ValidationFailed(f"unknown scopes: {', '.join(sorted(unknown))}")
        async with self._uow() as uow:
            if await uow.api_keys.find(limit=1, prefix=prefix):
                return False
            entity = await uow.api_keys.add(
                ApiKey(name, prefix, self._hash(plain), scopes, groups=groups or [])
            )
            await self._audit.record(
                uow, actor, "api_key.created", f"api_key:{entity.id}", name=name, scopes=scopes
            )
            await uow.commit()
        return True

    async def authenticate(self, key: str) -> ApiKey | None:
        prefix = key.removeprefix(KEY_PREFIX).split("_", 1)[0]
        async with self._uow() as uow:
            found = await uow.api_keys.find(limit=1, prefix=prefix)
        entity = found[0] if found else None
        if not entity or not hmac.compare_digest(entity.key_hash, self._hash(key)):
            return None
        if (entity.revoked_at and entity.revoked_at <= now()) or (
            entity.expires_at and entity.expires_at <= now()
        ):
            return None
        return entity

    async def list(self, limit: int, after: Any = None) -> list[ApiKey]:
        async with self._uow() as uow:
            return await uow.api_keys.find(limit=limit, after=after)

    async def revoke(self, actor: str, key_id: str) -> None:
        async with self._uow() as uow:
            if not await uow.api_keys.cas(key_id, {}, revoked_at=now()):
                raise NotFound("api key not found")
            await self._audit.record(uow, actor, "api_key.revoked", f"api_key:{key_id}")
            await uow.commit()

    async def rotate(self, actor: str, key_id: str, grace_seconds: int) -> tuple[ApiKey, str]:
        """Issue a replacement. The old key keeps working for the grace period."""
        async with self._uow() as uow:
            old = await uow.api_keys.get(key_id)
            if not old or old.revoked_at:
                raise NotFound("api key not found")
            entity, plain = self._make(old.name, old.scopes, old.expires_at, old.groups)
            await uow.api_keys.add(entity)
            await uow.api_keys.cas(key_id, {}, revoked_at=now() + timedelta(seconds=grace_seconds))
            await self._audit.record(
                uow, actor, "api_key.rotated", f"api_key:{key_id}", replacement=entity.id
            )
            await uow.commit()
        return entity, plain


class WebhookService:
    def __init__(
        self,
        uow: UowFactory,
        sender: WebhookSender,
        audit: Audit,
        max_attempts: int,
        wait: Callable[[int], float],
    ) -> None:
        self._uow, self._sender, self._audit, self._max_attempts, self._wait = (
            uow,
            sender,
            audit,
            max_attempts,
            wait,
        )
        self._owner = new_id()

    async def create(self, principal: Principal, url: str, events: list[str]) -> Webhook:
        if not events or not set(events) <= WEBHOOK_EVENTS:
            raise ValidationFailed(f"events must be among {', '.join(sorted(WEBHOOK_EVENTS))}")
        await self._sender.check_url(url)
        async with self._uow() as uow:
            hook = await uow.webhooks.add(Webhook(url, events, "whsec_" + secrets.token_urlsafe(32)))
            await self._audit.record(uow, principal.subject, "webhook.created", f"webhook:{hook.id}", url=url)
            await uow.commit()
        return hook

    async def list(self, limit: int, after: Any = None) -> list[Webhook]:
        async with self._uow() as uow:
            return await uow.webhooks.find(limit=limit, after=after)

    async def delete(self, principal: Principal, hook_id: str) -> None:
        async with self._uow() as uow:
            if not await uow.webhooks.delete(id=hook_id):
                raise NotFound("webhook not found")
            await self._audit.record(uow, principal.subject, "webhook.deleted", f"webhook:{hook_id}")
            await uow.commit()

    async def claim(self, delivery_id: str) -> WebhookDelivery | None:
        async with self._uow() as uow:
            delivery = await uow.webhook_deliveries.get(delivery_id)
            if not delivery:
                return None
            claimed = await uow.webhook_deliveries.cas(
                delivery_id, {"status": "queued"}, status="running", attempt=delivery.attempt + 1,
                lease_owner=self._owner, lease_until=now() + timedelta(minutes=2),
            )  # fmt: skip
            await uow.commit()
            return claimed

    async def deliver(self, delivery: WebhookDelivery) -> None:
        async with self._uow() as uow:
            hook = await uow.webhooks.get(delivery.webhook_id)
        if not hook:
            return
        body = json.dumps(
            {
                "id": delivery.id,
                "event": delivery.event,
                "created_at": delivery.created_at.isoformat(),
                "data": delivery.payload,
            }
        ).encode()
        stamp = str(int(time.time()))
        signature = hmac.new(hook.secret.encode(), f"{stamp}.".encode() + body, hashlib.sha256).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "X-Webhook-Id": delivery.id,
            "X-Webhook-Signature": f"t={stamp},v1={signature}",
        }
        status: int | None = None
        try:
            status = await self._sender.send(hook.url, body, headers)
        except Exception as e:
            log.warning(
                "webhook delivery failed", extra={"delivery_id": delivery.id, "reason": type(e).__name__}
            )
        changes: dict[str, Any] = {"response_status": status, "lease_until": None}
        if status is not None and 200 <= status < 300:
            changes["status"] = "delivered"
        elif delivery.attempt >= self._max_attempts:
            changes["status"] = "failed"
        else:  # left "running" until the backoff passes, then recover() queues it again
            changes["lease_until"] = now() + timedelta(seconds=self._wait(delivery.attempt))
        async with self._uow() as uow:
            await uow.webhook_deliveries.cas(delivery.id, {"lease_owner": self._owner}, **changes)
            await uow.commit()

    async def recover(self) -> int:
        count, wait = 0, timedelta(minutes=2)
        async with self._uow() as uow:
            for d in await uow.webhook_deliveries.find(status="running", lease_until__lt=now()):
                if await uow.webhook_deliveries.cas(
                    d.id,
                    {"status": "running", "lease_until__lt": now()},
                    status="queued",
                    lease_until=now() + wait,
                ):
                    await uow.outbox.add(OutboxMessage(WEBHOOK_JOB, d.id))
                    count += 1
            # A job can be lost before it is claimed; claiming twice is harmless.
            overdue: list[dict[str, Any]] = [
                {"lease_until": None, "created_at__lt": now() - wait},
                {"lease_until__lt": now()},
            ]
            for stale in overdue:
                for d in await uow.webhook_deliveries.find(status="queued", **stale):
                    if await uow.webhook_deliveries.cas(
                        d.id, {"status": "queued", **stale}, lease_until=now() + wait
                    ):
                        await uow.outbox.add(OutboxMessage(WEBHOOK_JOB, d.id))
                        count += 1
            await uow.commit()
        return count
