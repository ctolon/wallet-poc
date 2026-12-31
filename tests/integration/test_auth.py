"""Every way of signing in, alone and side by side."""

from __future__ import annotations

import base64
import time
from typing import Any

import httpx
import pytest

from tests.conftest import running
from wallet_assistant.adapters.auth.basic import hash_password, matches

SECRET = "s" * 40


def signed(key: Any = SECRET, algorithm: str = "HS256", **claims: Any) -> str:
    import jwt

    body = {"sub": "c-42", "iss": "idp", "aud": "svc", "exp": int(time.time()) + 60, **claims}
    return jwt.encode({k: v for k, v in body.items() if v}, key, algorithm, {"kid": "k1"})


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def password(name: str, text: str) -> dict[str, str]:
    return {"Authorization": "Basic " + base64.b64encode(f"{name}:{text}".encode()).decode()}


def test_passwords_are_hashed() -> None:
    stored = hash_password("correct horse")
    assert matches("correct horse", stored) and not matches("wrong", stored) and "horse" not in stored
    assert hash_password("correct horse") != stored and not matches("x", "plain text")


async def test_basic_and_cross_site_requests(make_settings: Any) -> None:
    users = {
        "ada": {"password_hash": hash_password("pw"), "scopes": ["admin"]},
        "bob": {"password_hash": hash_password("pb")},
    }
    settings = make_settings(auth={"methods": ["basic"], "basic": {"users": users}})
    async with running(settings, worker=False) as api:
        assert (await api.http.get("/v1/threads", headers=password("bob", "pb"))).status_code == 200
        assert (await api.http.get("/v1/admin/usage", headers=password("bob", "pb"))).status_code == 403
        assert (await api.http.get("/v1/admin/usage", headers=password("ada", "pw"))).status_code == 200
        for bad in (
            password("ada", "pb"),
            password("eve", "pw"),
            {"Authorization": "Basic %%"},
            {},
            api.admin,
        ):
            r = await api.http.get("/v1/threads", headers=bad)
            assert r.status_code == 401 and "www-authenticate" in r.headers
        assert (await api.http.get("/v1/threads")).headers["www-authenticate"].startswith("Basic")
        assert (
            await api.http.get("/v1/threads", headers={**password("bob", "pb"), "X-User-Id": "ada"})
        ).status_code == 403

        async def post(**headers: str) -> int:
            return (
                await api.http.post(
                    "/v1/threads",
                    headers={**password("bob", "pb"), **headers},
                    json={"agent_id": "assistant"},
                )
            ).status_code

        assert await post() == 201 and await post(Origin="http://test") == 201
        assert await post(Origin="https://evil.example") == 403
        assert await post(**{"Sec-Fetch-Site": "cross-site"}) == 403


async def test_guessing_passwords_gets_slow(make_settings: Any) -> None:
    basic = {
        "users": {
            "ada": {"password_hash": hash_password("pw")},
            "bob": {"password_hash": hash_password("pb")},
        },
        "attempts": 3,
    }
    async with running(make_settings(auth={"methods": ["basic"], "basic": basic}), worker=False) as api:

        async def status(name: str, text: str) -> int:
            return (await api.http.get("/v1/threads", headers=password(name, text))).status_code

        assert [await status("ada", "x"), await status("ada", "y"), await status("ada", "pw")] == [
            401,
            401,
            200,
        ]
        assert [await status("ada", f"z{i}") for i in range(4)] == [
            401,
            401,
            401,
            429,
        ]  # the right one had started from zero
        assert await status("bob", "pb") == 200  # others go on
        assert await status("ada", "pw") == 200  # and so does whoever is signed in already
        r = await api.http.get("/v1/threads", headers=password("ada", "again"))
        assert r.status_code == 429 and int(r.headers["retry-after"]) > 0


async def test_nobody_signs_in(make_settings: Any) -> None:
    async with running(make_settings(auth={"methods": []}), worker=False) as api:
        assert (await api.http.get("/v1/admin/usage")).status_code == 200
        r = await api.http.post(
            "/v1/threads",
            headers={"Origin": "https://evil.example", "X-User-Id": "u"},
            json={"agent_id": "assistant"},
        )
        assert r.status_code == 403


async def test_several_ways_side_by_side(make_settings: Any) -> None:
    auth = {
        "methods": ["api_key", "jwt", "basic"],
        "jwt": {"secret": SECRET, "issuer": "idp", "audience": "svc"},
        "basic": {"users": {"ada": {"password_hash": hash_password("pw")}}},
    }
    async with running(make_settings(auth=auth), worker=False) as api:
        for good in (
            api.as_("u"),
            bearer(api.admin["X-API-Key"]) | {"X-User-Id": "u"},
            bearer(signed()),
            password("ada", "pw"),
        ):
            assert (await api.http.get("/v1/threads", headers=good)).status_code == 200
        assert (await api.http.get("/v1/admin/usage", headers=bearer(signed()))).status_code == 403
        assert (
            await api.http.get("/v1/threads", headers={**bearer(signed()), "X-User-Id": "other"})
        ).status_code == 403
        bad = [
            signed(exp=int(time.time()) - 60),
            signed(aud="x"),
            signed(iss="x"),
            signed(exp=None),
            signed("x" * 40),
            signed(None, "none"),
            "opaque",
        ]
        for token in bad:
            assert (await api.http.get("/v1/threads", headers=bearer(token))).status_code == 401


@pytest.mark.parametrize("kind", ["RS256", "ES256", "EdDSA"])
async def test_public_keys(kind: str) -> None:
    from cryptography.hazmat.primitives import serialization as s
    from cryptography.hazmat.primitives.asymmetric import ec, ed25519, rsa

    from wallet_assistant.adapters.auth.jwt import JwtAuthenticator
    from wallet_assistant.config.settings import JwtSettings
    from wallet_assistant.domain.errors import Unauthorized

    make: Any = {
        "RS256": lambda: rsa.generate_private_key(65537, 2048),
        "ES256": lambda: ec.generate_private_key(ec.SECP256R1()),
        "EdDSA": ed25519.Ed25519PrivateKey.generate,
    }[kind]
    key, stranger = make(), make()
    pem = key.public_key().public_bytes(s.Encoding.PEM, s.PublicFormat.SubjectPublicKeyInfo).decode()
    one = JwtAuthenticator(JwtSettings(public_key=pem, algorithms=[kind], issuer="idp", audience="svc"))  # type: ignore[arg-type]
    assert (await one.authenticate(signed(key, kind))).user_id == "c-42"
    other = (
        ec.generate_private_key(ec.SECP256R1()) if kind != "ES256" else rsa.generate_private_key(65537, 2048)
    )
    # A public key used as a shared secret is the classic way to forge a token.
    for token in (
        signed(stranger, kind),
        signed(other, "ES256" if kind != "ES256" else "RS256"),
        signed("x" * 64),
    ):
        with pytest.raises(Unauthorized):
            await one.authenticate(token)


def test_only_one_kind_of_key() -> None:
    from wallet_assistant.config.settings import JwtSettings

    for bad in (
        {"secret": SECRET, "public_key": "p"},
        {"secret": SECRET, "algorithms": ["RS256"]},
        {"public_key": "p", "algorithms": ["RS256", "HS256"]},
    ):
        with pytest.raises(ValueError, match=r"auth\.jwt"):
            JwtSettings.model_validate(bad)


async def test_openid_connect_finds_the_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from wallet_assistant.adapters.auth.jwt import OidcAuthenticator
    from wallet_assistant.config.settings import OidcSettings
    from wallet_assistant.domain.errors import Unavailable

    key, issuer = rsa.generate_private_key(65537, 2048), "https://idp.example/realms/main"
    jwk = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": "k1", "use": "sig"}
    document = {"issuer": issuer, "jwks_uri": "https://idp.example/keys"}

    async def get(self: Any, url: str, **_: Any) -> httpx.Response:
        assert url == issuer + "/.well-known/openid-configuration"
        return httpx.Response(200, json=document, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr(
        jwt.PyJWKClient,
        "fetch_data",
        lambda self: {"keys": [jwk]} if self.uri == document["jwks_uri"] else {},
    )
    settings = OidcSettings(issuer=issuer, audience="svc", scope_claim="roles")
    found = await OidcAuthenticator(settings).authenticate(signed(key, "RS256", iss=issuer, roles=["admin"]))
    assert (found.kind, found.user_id) == ("oidc", "c-42") and found.has("admin")
    document["issuer"] = "https://someone.else"
    with pytest.raises(Unavailable):
        await OidcAuthenticator(settings).authenticate(signed(key, "RS256", iss=issuer))


async def test_the_provider_is_asked_about_opaque_tokens() -> None:
    from wallet_assistant.adapters.auth.oauth2 import OAuth2Authenticator
    from wallet_assistant.config.settings import OAuth2Settings
    from wallet_assistant.domain.errors import Unauthorized, Unavailable

    asked, up = list[bytes](), True

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.content)
        assert request.headers["authorization"] == "Basic " + base64.b64encode(b"me:pw").decode()
        if not up:
            return httpx.Response(503)
        good = {"active": True, "sub": "c-1", "scope": "chat", "exp": time.time() + 60, "aud": ["svc"]}
        return httpx.Response(
            200,
            json=good
            if b"token=good" in request.content
            else {"active": False}
            if b"bad" in request.content
            else {**good, "aud": "x"},
        )

    settings = OAuth2Settings(
        introspection_url="https://idp.example/introspect", client_id="me", client_secret="pw", audience="svc"
    )  # type: ignore[arg-type]
    one = OAuth2Authenticator(settings, httpx.MockTransport(answer))
    assert (await one.authenticate("good")).user_id == "c-1" == (await one.authenticate("good")).user_id
    assert len(asked) == 1
    for token in ("bad", "for-somebody-else"):
        with pytest.raises(Unauthorized):
            await one.authenticate(token)
    up = False
    with pytest.raises(Unavailable):
        await one.authenticate("new")
    await one.close()


async def test_a_gateway_names_the_user(make_settings: Any, user: str) -> None:
    gateway = {"addresses": ["10.0.3.0/24"], "groups_header": "X-Groups", "secret": "between-us"}
    async with running(
        make_settings(auth={"methods": ["api_key", "gateway"], "gateway": gateway}), worker=False
    ) as api:

        async def ask(address: str, *headers: tuple[str, str]) -> httpx.Response:
            transport = httpx.ASGITransport(api.app, client=(address, 1234))
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
                return await http.get("/v1/threads", headers=[*headers])

        name, secret = ("X-User-Id", user), ("X-Gateway-Secret", "between-us")
        assert (await ask("10.0.3.7", name, secret, ("X-Groups", "staff, *"))).status_code == 200
        assert (await ask("10.0.4.7", name, secret)).status_code == 401  # comes from elsewhere
        assert (await ask("10.0.4.7", name, secret, ("X-Forwarded-For", "10.0.3.7"))).status_code == 401
        assert (await ask("10.0.3.7", name)).status_code == 401
        assert (await ask("10.0.3.7", name, ("X-User-Id", "root"), secret)).status_code == 400
        assert (await ask("10.0.3.7", secret)).status_code == 401  # names nobody
        transport = httpx.ASGITransport(api.app, client=("10.0.3.7", 1))
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
            assert (await http.get("/v1/admin/audit-logs", headers=[name, secret])).status_code == 403
        assert (
            await api.http.get("/v1/threads", headers=api.as_(user))
        ).status_code == 200  # keys still work


def test_a_gateway_needs_addresses(make_settings: Any) -> None:
    with pytest.raises(ValueError, match="addresses"):
        make_settings(auth={"methods": ["gateway"]})
