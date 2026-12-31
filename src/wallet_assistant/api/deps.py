"""Authentication, authorisation, rate limits, pagination and idempotent requests."""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Annotated, Any
from urllib.parse import urlsplit

from fastapi import Depends, Header, Query, Request, Response
from fastapi.routing import APIRoute
from starlette.responses import StreamingResponse

from wallet_assistant.api.gateway import gateway_user
from wallet_assistant.application.admin import KEY_PREFIX
from wallet_assistant.application.client_headers import MAX_BYTES, select
from wallet_assistant.bootstrap import Container
from wallet_assistant.domain.errors import (
    BadRequest,
    Conflict,
    Forbidden,
    RateLimited,
    Unauthorized,
    ValidationFailed,
)
from wallet_assistant.domain.models import EVERY_GROUP, IdempotencyRecord, Principal, Scope


def container(request: Request) -> Container:
    return request.app.state.container


async def authenticate(request: Request) -> Principal:
    if cached := getattr(request.state, "principal", None):
        return cached
    c = container(request)
    try:
        return await _signed_in(request, c)
    except (Unauthorized, RateLimited):
        if (
            kind := "api_key"
            if "x-api-key" in request.headers
            else request.headers.get("authorization", "").partition(" ")[0].lower()
        ):
            c.telemetry.sign_in_refused(kind if kind in ("api_key", "basic", "bearer") else "other")
        raise


async def _with_password(request: Request, c: Container, basic: Any, credential: str) -> Principal:
    """Guessing gets slow: wrong passwords count for a name and an address, a right one starts from zero."""
    if basic.remembers(credential) or not (most := c.settings.auth.basic.attempts):
        return await basic.authenticate(credential)
    try:
        name = base64.b64decode(credential).partition(b":")[0]
    except ValueError:
        name = b""
    address = request.client.host if request.client else ""
    key = f"login:{hashlib.sha256(address.encode() + b'|' + name).hexdigest()[:32]}"
    window = c.settings.auth.basic.attempts_minutes * 60
    allowed, _, reset = await c.limiter.hit(key, most, window)
    if not allowed:
        raise RateLimited("too many wrong passwords", headers={"Retry-After": str(reset)})
    principal = await basic.authenticate(credential)
    await c.limiter.forget(key, window)
    return principal


async def _signed_in(request: Request, c: Container) -> Principal:
    methods, headers = c.settings.auth.methods, request.headers
    kind, _, credential = headers.get("authorization", "").partition(" ")
    credential, token = credential.strip(), credential.strip() if kind.lower() == "bearer" else ""
    key = headers.get("x-api-key") or (token if token.startswith(KEY_PREFIX) else "")
    user = headers.get("x-user-id") or None
    if user and (len(user) > 128 or not user.isprintable()):
        raise BadRequest("X-User-Id is not valid")
    if (
        "gateway" in methods
        and not (key and "api_key" in methods)
        and (found_user := gateway_user(request, c.settings.auth.gateway))
    ):
        _from_here(request)
        principal = found_user
    elif key and "api_key" in methods:
        found = await c.api_keys.authenticate(key)
        if not found:
            raise Unauthorized("the API key is not valid")
        principal = Principal(
            f"api_key:{found.id}", "api_key", frozenset(found.scopes), groups=frozenset(found.groups) or None
        )
        if user:
            if not principal.has(Scope.ACT_AS):
                raise Forbidden("this key may not act for a user")
            principal = replace(principal, user_id=user, groups=_groups_of(headers, principal))
    elif token or (c.logins.basic and kind.lower() == "basic"):
        if token:
            principal = await c.logins.bearer(token)
        else:
            _from_here(request)
            principal = await _with_password(request, c, c.logins.basic, credential)
        if user and user != principal.user_id:
            raise Forbidden("a user cannot act for another user")
    elif not methods:  # refused at startup in production
        _from_here(request)
        principal = Principal("anonymous", "anonymous", frozenset({Scope.ADMIN}), user)
    else:
        ways = ['Basic charset="UTF-8"'] if c.logins.basic else ["Bearer"]
        raise Unauthorized("sign in: " + " or ".join(methods), headers={"WWW-Authenticate": ways[0]})
    if patterns := c.settings.client_headers:
        sent = select(headers, patterns)
        if sum(len(k) + len(v) for k, v in sent.items()) > MAX_BYTES:
            raise BadRequest("the headers to pass on are too large")
        principal = replace(principal, client_headers=sent)
    request.state.principal = principal
    return principal


def _groups_of(headers: Mapping[str, str], key: Principal) -> frozenset[str] | None:
    """The groups of the user that a key acts for: those that it names, out of its own."""
    given = headers.get("x-user-groups")
    if given is None:  # in none, unless the key is an administrator
        return None if key.has(Scope.ADMIN) else frozenset()
    named = {g for x in given.split(",") if (g := x.strip())}
    if EVERY_GROUP not in key.member_of and not named <= set(key.member_of):
        raise Forbidden("X-User-Groups names a group that this key does not have")
    return frozenset(named - {EVERY_GROUP})


def _from_here(request: Request) -> None:
    """Browsers send a remembered password, or reach an open port, for any website. Keys and tokens they do not send."""
    api = container(request).settings.api
    if not api.csrf or request.method in ("GET", "HEAD", "OPTIONS"):
        return
    origin, site = request.headers.get("origin"), request.headers.get("sec-fetch-site", "none")
    own = origin is None or urlsplit(origin).netloc == request.headers.get("host")
    if origin not in api.cors_origins and (not own or site not in ("none", "same-origin")):
        raise Forbidden("this request comes from another website")


def require(scope: Scope) -> Any:
    async def check(principal: Annotated[Principal, Depends(authenticate)]) -> Principal:
        if not principal.has(scope):
            raise Forbidden(f"the '{scope}' scope is required")
        return principal

    return Depends(check)


C = Annotated[Container, Depends(container)]


async def _limit(request: Request, response: Response, principal: Principal, bucket: str, limit: int) -> None:
    c = container(request)
    if not c.settings.features.rate_limit:
        return
    who = hashlib.sha256(f"{principal.subject}|{principal.user_id}".encode()).hexdigest()[:32]
    allowed, remaining, reset = await c.limiter.hit(f"{bucket}:{who}", limit, 60)
    values = {
        "RateLimit-Limit": str(limit),
        "RateLimit-Remaining": str(remaining),
        "RateLimit-Reset": str(reset),
    }
    if not allowed:
        raise RateLimited("too many requests", headers={**values, "Retry-After": str(reset)})
    response.headers.update(values)


async def request_limit(
    request: Request, response: Response, principal: Annotated[Principal, Depends(authenticate)]
) -> None:
    await _limit(
        request, response, principal, "req", container(request).settings.rate_limit.requests_per_minute
    )


async def run_limit(
    request: Request, response: Response, principal: Annotated[Principal, Depends(authenticate)]
) -> None:
    await _limit(request, response, principal, "run", container(request).settings.rate_limit.runs_per_minute)


class Page:
    def __init__(self, limit: Annotated[int, Query(ge=1, le=100)] = 20, cursor: str | None = None) -> None:
        self.limit, self.after = limit, None
        if cursor:
            try:
                when, id_ = json.loads(base64.urlsafe_b64decode(cursor))
                self.after = (datetime.fromisoformat(when), str(id_))
            except (ValueError, TypeError):
                raise BadRequest("the cursor is not valid") from None

    def wrap(self, rows: list[Any], view: Callable[[Any], Any]) -> dict[str, Any]:
        cursor = None
        if len(rows) == self.limit:
            cursor = base64.urlsafe_b64encode(
                json.dumps([rows[-1].created_at.isoformat(), rows[-1].id]).encode()
            ).decode()
        return {"data": [view(r) for r in rows], "next_cursor": cursor}


Paged = Annotated[Page, Depends()]


def if_match(value: Annotated[str | None, Header(alias="If-Match")] = None) -> int | None:
    if value is None or value == "*":
        return None
    try:
        return int(value.removeprefix("W/").strip('"'))
    except ValueError:
        raise BadRequest("If-Match must be the agent version") from None


class IdempotentRoute(APIRoute):
    """Honours `Idempotency-Key` on POST: a repeated request gets the first answer instead of running twice."""

    def get_route_handler(self) -> Callable[[Request], Any]:
        handle = super().get_route_handler()

        async def wrapped(request: Request) -> Response:
            key = request.headers.get("idempotency-key")
            if request.method != "POST" or not key:
                return await handle(request)
            if len(key) > 255:
                raise ValidationFailed("Idempotency-Key is too long")
            principal, c = await authenticate(request), container(request)
            digest = hashlib.sha256((request.url.query + "\n").encode() + await request.body()).hexdigest()
            who = f"{principal.subject}|{principal.user_id}|{request.url.path}|{key}"
            record = IdempotencyRecord(
                hashlib.sha256(who.encode()).hexdigest(), digest, user_id=principal.user_id
            )
            async with c.uow() as uow:
                seen = await uow.idempotency.get(record.id)
                if not seen:
                    try:
                        await uow.idempotency.add(record)
                        await uow.commit()
                    except Conflict:
                        raise Conflict("a request with this Idempotency-Key is in progress") from None
            if seen:
                if seen.request_hash != digest:
                    raise ValidationFailed("this Idempotency-Key was used with a different request")
                if seen.run_id:
                    raise Conflict(
                        "this request already started a run; follow it at /v1/runs/{id}/events",
                        run_id=seen.run_id,
                    )
                if seen.status_code is None:
                    raise Conflict("a request with this Idempotency-Key is in progress")
                return Response(
                    seen.body, seen.status_code, {"Idempotent-Replayed": "true"}, "application/json"
                )
            try:
                response = await handle(request)
            except Exception:  # not a cancelled request: its run may go on, so the key stays used
                async with c.uow() as uow:  # it failed, so the caller may try again
                    await uow.idempotency.delete(id=record.id)
                    await uow.commit()
                raise
            changes: dict[str, Any] = {"status_code": response.status_code}
            if isinstance(response, StreamingResponse) or not hasattr(response, "body"):
                changes["run_id"] = response.headers.get("x-run-id")
            else:
                changes["body"] = bytes(response.body).decode()
            async with c.uow() as uow:
                await uow.idempotency.cas(record.id, {}, **changes)
                await uow.commit()
            return response

        return wrapped
