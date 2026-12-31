"""Users that a gateway in front of the application has signed in, see `auth.gateway`."""

from __future__ import annotations

import hmac
import os
from ipaddress import ip_address
from typing import Any

from fastapi import Request
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from wallet_assistant.config.settings import GatewaySettings
from wallet_assistant.domain.errors import BadRequest, Unauthorized
from wallet_assistant.domain.models import EVERY_GROUP, Principal, Scope

PEER = "wallet_assistant.peer"


class Peer:
    """Notes who opened the connection, and only then lets X-Forwarded-For change the address: anybody can write that header."""

    def __init__(self, app: Any) -> None:
        self._app = ProxyHeadersMiddleware(
            app, trusted_hosts=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1")
        )

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "http":
            scope[PEER] = (scope.get("client") or ("",))[0]
        await self._app(scope, receive, send)


def gateway_user(request: Request, s: GatewaySettings) -> Principal | None:
    """None when the request does not come from the gateway, or names nobody."""
    given = request.headers.getlist(s.user_header)
    try:
        peer = ip_address(request.scope.get(PEER, ""))
    except ValueError:
        return None
    peer = getattr(peer, "ipv4_mapped", None) or peer
    if not given or not any(peer in network for network in s.addresses):
        return None
    if s.secret and not hmac.compare_digest(
        request.headers.get("x-gateway-secret", "").encode(), s.secret.get_secret_value().encode()
    ):
        raise Unauthorized("the gateway did not identify itself")
    if (
        len(given) > 1 or not 0 < len(given[0]) <= 128 or not given[0].isprintable()
    ):  # two: the gateway added its own to the one of the client
        raise BadRequest(f"{s.user_header} is not valid")
    groups = request.headers.getlist(s.groups_header) if s.groups_header else []
    named = {g for x in groups for part in x.split(",") if (g := part.strip())}
    return Principal(
        f"gateway:{given[0]}",
        "gateway",
        frozenset({Scope.CHAT}),
        given[0],
        groups=frozenset(named - {EVERY_GROUP}),
    )
