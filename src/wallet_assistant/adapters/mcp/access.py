"""Who an MCP server sees: this application, the user of the run, or the user's own account there."""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx2
from mcp.client.oauth import (
    AuthorizationFailedError,
    AuthorizationRequiredError,
    GrantContext,
    OAuthApp,
    OAuthUnavailableError,
    RegisteredClient,
    ServerSettings,
    StoreKey,
    UserAuth,
    client_credentials,
)

from wallet_assistant.application.client_headers import select
from wallet_assistant.application.ports import UowFactory
from wallet_assistant.config.settings import McpAuth, McpServer
from wallet_assistant.domain.errors import BadRequest, Conflict, Unavailable
from wallet_assistant.domain.models import Credential, now

ENTRA = "urn:ietf:params:oauth:grant-type:jwt-bearer"
EXCHANGE = "urn:ietf:params:oauth:grant-type:token-exchange"
ACCESS_TOKEN = "urn:ietf:params:oauth:token-type:access_token"


@dataclass(frozen=True)
class Caller:
    """On whose behalf a server is called."""

    user_id: str
    headers: Mapping[str, str] = field(
        default_factory=dict, repr=False
    )  # of the client's request, as far as the settings let them through


_caller: ContextVar[Caller | None] = ContextVar("mcp_caller", default=None)


class SignIn(Exception):
    """The user has to connect an account before the server can be used. `url` is where, None when they enter a key here."""

    def __init__(self, server: str, url: str | None, hint: str = "") -> None:
        super().__init__(server)
        self.server, self.url, self.hint = server, url, hint


class CredentialStore:
    """Tokens and keys of users in the application's database, encrypted. The `OAuthStore` of the MCP SDK."""

    def __init__(self, uow: UowFactory) -> None:
        self._uow = uow

    async def get(self, key: StoreKey) -> str | None:
        return await self.read(str(key))

    async def compare_and_set(
        self, key: StoreKey, expected: str | None, value: str | None, ttl: int | None
    ) -> bool:
        id_, owner = str(key), key.context.user_id if key.context else ""
        async with self._uow() as uow:
            await uow.lock(f"credential:{id_}")
            found = await uow.credentials.get(id_)
            if (found.value if found and not found.expired else None) != expected:
                return False
            await uow.credentials.delete(id=id_)
            if value is not None:
                try:
                    await uow.credentials.add(
                        Credential(
                            id_, owner, value, now() + timedelta(seconds=ttl) if ttl is not None else None
                        )
                    )
                except Conflict:  # another process was faster
                    return False
            await uow.commit()
        return True

    async def read(self, id_: str) -> str | None:
        async with self._uow() as uow:
            found = await uow.credentials.get(id_)
        return found.value if found and not found.expired else None

    async def write(self, id_: str, user_id: str, value: str | None, seconds: int | None = None) -> None:
        async with self._uow() as uow:
            await uow.lock(f"credential:{id_}")
            await uow.credentials.delete(id=id_)
            if value is not None:
                await uow.credentials.add(
                    Credential(id_, user_id, value, now() + timedelta(seconds=seconds) if seconds else None)
                )
            await uow.commit()


def _bearer(caller: Caller) -> str:
    kind, _, token = caller.headers.get("authorization", "").partition(" ")
    if kind.lower() != "bearer" or not token:
        raise BadRequest(
            "this MCP server needs the user's own bearer token, and the request came without one"
        )
    return token


async def _on_behalf(context: GrantContext, style: str, audience: str | None) -> Mapping[str, str]:
    """Trades the token the user came with for one that is meant for the server."""
    caller = _caller.get()
    token = _bearer(caller) if caller else ""
    if style == "entra":
        return {"grant_type": ENTRA, "assertion": token, "requested_token_use": "on_behalf_of"}
    return {
        "grant_type": EXCHANGE, "subject_token": token, "subject_token_type": ACCESS_TOKEN,
        **({"audience": audience} if audience else {}),
    }  # fmt: skip


class McpAccess:
    """Headers and tokens for one server, by `auth` of its settings."""

    def __init__(self, name: str, server: McpServer, store: CredentialStore) -> None:
        self._name, self._server, self._store, self._auth = name, server, store, server.auth
        self._app = self._oauth(server.auth) if server.auth and server.auth.type != "user_key" else None

    def _oauth(self, a: McpAuth) -> OAuthApp:
        client = None
        if a.client_id and a.issuer:
            client = RegisteredClient(
                issuer=a.issuer,
                client_id=a.client_id,
                client_secret=a.client_secret.get_secret_value() if a.client_secret else None,
            )

        async def exchanged(context: GrantContext) -> Mapping[str, str]:
            return await _on_behalf(context, a.exchange, a.audience)

        settings = ServerSettings(
            client=client, issuer=None if client else a.issuer, scopes=a.scopes or None, redirect_uri=a.redirect_uri,
            allow_fixed_redirect_uri=bool(a.redirect_uri) and "{issuer_hash}" not in str(a.redirect_uri),
            grant={"client_credentials": client_credentials, "token_exchange": exchanged}.get(a.type),
            token_params=a.token_params, resource=a.resource, allow_insecure_http=a.allow_http,
        )  # fmt: skip
        return OAuthApp(
            "Wallet Assistant",
            store=self._store,
            client_metadata_url=a.client_metadata_url,
            server_settings={self._server.url: settings},
        )

    @property
    def personal(self) -> bool:
        """Whether every user has a connection of their own."""
        return self._auth is not None and self._auth.type in ("oauth", "user_key")

    def _key_id(self, user_id: str) -> str:
        return f"mcp-key/{self._name}/{user_id}"

    def _user(self, caller: Caller) -> UserAuth:
        session = None
        if (
            self._auth and self._auth.type == "token_exchange"
        ):  # what was traded for one token is of no use without it
            session = hashlib.sha256(_bearer(caller).encode()).hexdigest()[:32]
        return self._oauth_app.auth(self._server.url, user_id=caller.user_id, account=session)

    @property
    def _oauth_app(self) -> OAuthApp:
        if not self._app:
            raise BadRequest(f"nobody signs in at '{self._name}' with OAuth")
        return self._app

    async def http(self, caller: Caller | None) -> dict[str, Any]:
        """Headers and sign-in for the HTTP client. Without a caller, for reading the list of tools at the start."""
        _caller.set(caller)
        headers = {k: v.get_secret_value() for k, v in self._server.headers.items()}
        if caller:
            taken = {name.lower() for name in headers}
            headers |= {
                k: v
                for k, v in select(caller.headers, self._server.forward_headers).items()
                if k not in taken
            }
        a = self._auth
        if not a:
            return {"headers": headers}
        if a.type == "client_credentials":
            return {"headers": headers, "auth": self._user(Caller("application"))}
        if not caller:
            return {"headers": headers}
        headers = {
            k: v for k, v in headers.items() if k.lower() not in ("authorization", a.header.lower())
        }  # that one is for the list only
        if a.type == "user_key":
            key = await self._store.read(self._key_id(caller.user_id))
            if key is None:
                raise SignIn(self._name, None, a.hint)
            return {"headers": {**headers, a.header: a.prefix + key}}
        user = self._user(caller)
        if a.type == "oauth":
            try:
                await (
                    user.get_access_token()
                )  # asked for here, where the answer is not yet wrapped in the errors of a connection
            except AuthorizationRequiredError as e:
                raise await self.sign_in(caller, e) from e
            except OAuthUnavailableError as e:
                raise Unavailable(
                    f"signing in at the MCP server '{self._name}' does not work at the moment"
                ) from e
        return {"headers": headers, "auth": user}

    async def sign_in(self, caller: Caller, reason: AuthorizationRequiredError | None = None) -> SignIn:
        """Where the user connects an account. The answer is accepted from the same user only."""
        if not self._auth or not self.personal:
            raise BadRequest(f"users do not connect an account of their own to '{self._name}'")
        if self._auth.type == "user_key":
            return SignIn(self._name, None, self._auth.hint)
        started = await self._user(caller).start_authorization(
            reason.challenge if reason else None, session_id=caller.user_id
        )
        await self._store.write(f"mcp-state/{started.state}", caller.user_id, self._name, 3600)
        return SignIn(self._name, started.url, self._auth.hint)

    async def finish(self, caller: Caller, callback_url: str) -> None:
        """Takes the address the user came back to."""
        try:
            await self._oauth_app.finish_authorization(
                callback_url, user_id=caller.user_id, session_id=caller.user_id
            )
        except AuthorizationFailedError as e:
            raise BadRequest(f"signing in at '{self._name}' failed: {e}") from e
        except OAuthUnavailableError as e:
            raise Unavailable(
                f"signing in at the MCP server '{self._name}' does not work at the moment"
            ) from e

    async def set_key(self, caller: Caller, value: str) -> None:
        if not self._auth or self._auth.type != "user_key":
            raise BadRequest(f"the MCP server '{self._name}' takes no keys of users")
        await self._store.write(self._key_id(caller.user_id), caller.user_id, value)

    async def connected(self, caller: Caller) -> bool | None:
        """None when users need no connection of their own."""
        if not self.personal:
            return None
        if not self._app:
            return await self._store.read(self._key_id(caller.user_id)) is not None
        return (await self._user(caller).status()).state == "authorized"

    async def disconnect(self, caller: Caller) -> None:
        if not self.personal:
            raise BadRequest(f"users have no connection of their own to '{self._name}'")
        if self._app:
            await self._user(caller).delete_tokens()
        else:
            await self._store.write(self._key_id(caller.user_id), caller.user_id, None)


def client(options: dict[str, Any], timeout: float) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(**options, timeout=httpx2.Timeout(30, read=timeout), follow_redirects=False)
