from __future__ import annotations

import asyncio
from typing import Any

import httpx
import jwt

from wallet_assistant.adapters.auth.claims import principal_of
from wallet_assistant.config.settings import JwtSettings, OidcSettings
from wallet_assistant.domain.errors import Unauthorized, Unavailable
from wallet_assistant.domain.models import Principal


class JwtAuthenticator:
    """Validates signed access tokens with a shared secret, a public key, or the keys an identity provider publishes."""

    kind = "jwt"

    def __init__(self, settings: JwtSettings | OidcSettings) -> None:
        self._s, self._algorithms = settings, settings.accepted
        self._keys: jwt.PyJWKClient | None = None

    async def _signing_key(self, token: str) -> Any:
        s = self._s
        fixed = isinstance(s, JwtSettings) and (s.secret or s.public_key)
        return (
            fixed.get_secret_value()
            if fixed
            else await self._published(getattr(s, "jwks_url", None) or "", token)
        )

    async def _published(self, url: str, token: str) -> Any:
        if self._keys is None:
            # Cached for a while, so a key the provider withdraws stops working soon after.
            self._keys = jwt.PyJWKClient(
                url, timeout=self._s.timeout, lifespan=max(1, self._s.cache_seconds)
            )  # it refuses 0
        return (await asyncio.to_thread(self._keys.get_signing_key_from_jwt, token)).key

    async def authenticate(self, credential: str) -> Principal:
        s = self._s
        options: Any = {"require": ["exp", "sub"], "verify_aud": s.audience is not None}
        try:
            key = await self._signing_key(credential)
            claims = jwt.decode(
                credential,
                key,
                algorithms=self._algorithms,
                issuer=s.issuer,
                audience=s.audience,
                options=options,
                leeway=s.leeway_seconds,
            )
        except (jwt.PyJWKClientConnectionError, httpx.HTTPError):
            raise Unavailable("the identity provider cannot be reached") from None
        except (jwt.PyJWTError, TypeError, ValueError):  # the last two: a key of another kind than the token
            raise Unauthorized("the access token is not valid") from None
        return principal_of(claims, s, self.kind)

    async def close(self) -> None: ...


class OidcAuthenticator(JwtAuthenticator):
    """OpenID Connect: only the issuer is configured, its discovery document says where the keys are."""

    kind = "oidc"
    _keys_at = ""

    async def _signing_key(self, token: str) -> Any:
        if not self._keys_at:
            issuer = self._s.issuer or ""
            async with httpx.AsyncClient(timeout=self._s.timeout) as http:
                found = (
                    (await http.get(f"{issuer.rstrip('/')}/.well-known/openid-configuration"))
                    .raise_for_status()
                    .json()
                )
            if found.get("issuer") != issuer:
                raise Unavailable("the identity provider calls itself something else than auth.oidc.issuer")
            self._keys_at = found["jwks_uri"]
        return await self._published(self._keys_at, token)
