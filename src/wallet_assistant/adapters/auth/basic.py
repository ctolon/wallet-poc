from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import secrets
import time

from wallet_assistant.config.settings import BasicSettings
from wallet_assistant.domain.errors import Unauthorized
from wallet_assistant.domain.models import Principal

COST = (2**14, 8, 1)


def hash_password(password: str) -> str:
    salt, (n, r, p) = secrets.token_bytes(16), COST
    digest = hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p)
    return f"scrypt${n}${r}${p}${salt.hex()}${digest.hex()}"


def matches(password: str, stored: str) -> bool:
    try:
        kind, n, r, p, salt, digest = stored.split("$")
        found = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=int(n), r=int(r), p=int(p))
        return kind == "scrypt" and hmac.compare_digest(found, bytes.fromhex(digest))
    except ValueError:
        return False


class BasicAuthenticator:
    """Names and passwords from the configuration: for a small team or a tool that knows nothing else. Needs TLS."""

    def __init__(self, settings: BasicSettings) -> None:
        self._users = settings.users
        self._nobody = hash_password(
            secrets.token_hex()
        )  # so an unknown name takes as long as a wrong password
        self._key, self._known = secrets.token_bytes(32), dict[bytes, float]()

    def _seen(self, credential: str) -> bytes:
        return hmac.digest(self._key, credential.encode(), "sha256")

    def remembers(self, credential: str) -> bool:
        """Whether this one was right a short while ago."""
        return self._known.get(self._seen(credential), 0) >= time.monotonic()

    async def authenticate(self, credential: str) -> Principal:
        try:
            name, _, password = base64.b64decode(credential, validate=True).decode().partition(":")
        except (binascii.Error, UnicodeDecodeError):
            raise Unauthorized("the credentials are not valid") from None
        user = self._users.get(name)
        # Checking a password is slow on purpose. A right one is remembered for a while, as a keyed hash.
        if not self.remembers(credential):
            stored = user.password_hash.get_secret_value() if user else self._nobody
            if not await asyncio.to_thread(matches, password, stored) or not user:
                raise Unauthorized("the credentials are not valid")
            self._known[self._seen(credential)] = time.monotonic() + 300
        if not user:
            raise Unauthorized("the credentials are not valid")
        return Principal(
            f"basic:{name}",
            "basic",
            frozenset(user.scopes),
            user.user_id or name,
            groups=frozenset(user.groups) or None,
        )

    async def close(self) -> None: ...
