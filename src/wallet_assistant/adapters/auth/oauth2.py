from __future__ import annotations

import hashlib
import time
from collections import OrderedDict
from typing import Any

import httpx

from wallet_assistant.adapters.auth.claims import principal_of
from wallet_assistant.config.settings import OAuth2Settings
from wallet_assistant.domain.errors import Unauthorized, Unavailable
from wallet_assistant.domain.models import Principal


class OAuth2Authenticator:
    """Opaque access tokens: the identity provider is asked what they are worth (RFC 7662)."""

    def __init__(self, settings: OAuth2Settings, transport: Any = None) -> None:
        self._s = settings
        secret = settings.client_secret.get_secret_value() if settings.client_secret else ""
        self._http = httpx.AsyncClient(
            auth=(settings.client_id, secret), timeout=settings.timeout, transport=transport
        )
        self._seen: OrderedDict[str, tuple[float, Principal]] = OrderedDict()

    async def authenticate(self, credential: str) -> Principal:
        key = hashlib.sha256(credential.encode()).hexdigest()
        until, known = self._seen.get(key, (0.0, None))
        if known and until > time.time():
            return known
        try:
            reply = await self._http.post(
                self._s.introspection_url, data={"token": credential, "token_type_hint": "access_token"}
            )
            reply.raise_for_status()
            claims = reply.json()
        except (httpx.HTTPError, ValueError):
            raise Unavailable("the identity provider cannot be reached") from None
        expires, audience = claims.get("exp") or float("inf"), claims.get("aud")
        meant = self._s.audience is None or self._s.audience in (
            audience if isinstance(audience, list) else [audience]
        )
        if claims.get("active") is not True or expires <= time.time() or not meant:
            raise Unauthorized("the access token is not valid")
        principal = principal_of({"sub": claims.get("client_id"), **claims}, self._s, "oauth2")
        self._seen[key] = (min(expires, time.time() + self._s.cache_seconds), principal)
        if len(self._seen) > 10_000:
            self._seen.popitem(last=False)
        return principal

    async def close(self) -> None:
        await self._http.aclose()
