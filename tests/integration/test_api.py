"""HTTP behaviour: access, agents, threads, idempotency, OpenAI compatibility, documents, administration."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import pytest

from tests.conftest import Client, running, sse, steps_engine
from tests.integration.test_runs import SEND
from wallet_assistant.domain.models import new_id

CONFIG = {"system_prompt": "You help."}


async def make_agent(api: Client, *, allowed_groups: Sequence[str] = (), **config: Any) -> dict[str, Any]:
    r = await api.http.post(
        "/v1/agents",
        headers=api.admin,
        json={
            "slug": f"a-{new_id()}",
            "name": "A",
            "config": {**CONFIG, **config},
            "allowed_groups": list(allowed_groups),
        },
    )
    assert r.status_code == 201, r.text
    return r.json()


# --- access ---


async def test_credentials_are_required_and_checked(api: Client) -> None:
    for headers in ({}, {"X-API-Key": "abk_no_such"}, {"Authorization": "Bearer nonsense"}):
        r = await api.http.get("/v1/agents", headers=headers)
        assert r.status_code == 401 and r.headers["content-type"] == "application/problem+json"


async def test_scopes_limit_what_a_key_can_do(api: Client) -> None:
    async def key(*scopes: str) -> dict[str, str]:
        r = await api.http.post(
            "/v1/admin/api-keys", headers=api.admin, json={"name": "k", "scopes": list(scopes)}
        )
        return {"X-API-Key": r.json()["key"]}

    chat = await key("chat")
    assert (await api.http.get("/v1/admin/api-keys", headers=chat)).status_code == 403
    assert (
        await api.http.post("/v1/agents", headers=chat, json={"slug": "xx", "name": "x", "config": CONFIG})
    ).status_code == 403
    assert (await api.http.get("/v1/threads", headers={**chat, "X-User-Id": "c1"})).status_code == 403
    assert (await api.http.get("/v1/threads", headers=chat)).status_code == 400  # no user to act for


async def test_every_v1_route_refuses_anonymous_callers(api: Client) -> None:
    checked = 0
    for path, methods in (await api.http.get("/openapi.json")).json()["paths"].items():
        for method in methods if path.startswith("/v1") else ():
            r = await api.http.request(method, path.replace("{", "").replace("}", ""))
            assert r.status_code == 401, f"{method} {path} answered {r.status_code}"
            checked += 1
    assert checked > 30


async def test_users_cannot_reach_each_other(api: Client, user: str) -> None:
    mine, other = api.as_(user), api.as_("someone-else")
    run = await api.ask(mine, SEND)
    t, r, a = run["thread_id"], run["id"], run["approvals"][0]["id"]
    decision = {"decisions": [{"approval_id": a, "type": "approve"}]}
    attempts: list[tuple[str, str, Any]] = [
        ("GET", f"/v1/runs/{r}", None), ("GET", f"/v1/runs/{r}/events", None), ("POST", f"/v1/runs/{r}/cancel", None),
        ("POST", f"/v1/runs/{r}/resume", decision), ("POST", f"/v1/runs/{r}/feedback", {"score": 1}), ("GET", f"/v1/approvals/{a}", None),
        ("GET", f"/v1/threads/{t}", None), ("GET", f"/v1/threads/{t}/state", None), ("GET", f"/v1/threads/{t}/history", None),
        ("GET", f"/v1/threads/{t}/messages", None), ("PATCH", f"/v1/threads/{t}", {"title": "x"}), ("DELETE", f"/v1/threads/{t}", None),
        ("POST", "/v1/agents/assistant/invoke", {"input": "x", "thread_id": t}),
    ]  # fmt: skip
    for method, path, body in attempts:
        assert (await api.http.request(method, path, headers=other, json=body)).status_code == 404, (
            f"{method} {path}"
        )
    for path in ("/v1/runs", "/v1/threads", "/v1/approvals"):
        assert (await api.http.get(path, headers=other)).json()["data"] == []
        assert len((await api.http.get(path, headers=mine)).json()["data"]) == 1


async def test_rate_limit(make_settings: Any, redis_url: str, user: str) -> None:
    settings = make_settings(
        features={"rate_limit": True},
        rate_limit={"backend": "redis", "requests_per_minute": 3},
        eventbus={"backend": "redis"},
        redis={"url": redis_url},
    )
    async with running(settings, worker=False) as api:
        codes = [(await api.http.get("/v1/threads", headers=api.as_(user))) for _ in range(8)]
        refused = [r for r in codes if r.status_code == 429]
        assert refused and "retry-after" in refused[0].headers
        assert (await api.http.get("/v1/threads", headers=api.as_("another"))).status_code == 200


async def test_jwks_outage_key_withdrawal_and_staff_tokens() -> None:
    import json
    import time

    import jwt
    from cryptography.hazmat.primitives.asymmetric import rsa

    from wallet_assistant.adapters.auth.jwt import JwtAuthenticator
    from wallet_assistant.config.settings import JwtSettings
    from wallet_assistant.domain.errors import Unauthorized, Unavailable

    key = rsa.generate_private_key(65537, 2048)
    jwk = {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": "k1", "use": "sig"}
    auth = JwtAuthenticator(
        JwtSettings(jwks_url="http://127.0.0.1:9/jwks", issuer="i", audience="a", user_claim="user_id")
    )

    def token(**claims: Any) -> str:
        body = {"sub": "u", "iss": "i", "aud": "a", "exp": int(time.time()) + 60, **claims}
        return jwt.encode(body, key, "RS256", {"kid": "k1"})

    with pytest.raises(Unavailable):
        await auth.authenticate(token(user_id="c1"))
    published: dict[str, Any] = {"keys": [jwk]}
    assert auth._keys
    with pytest.MonkeyPatch.context() as m:
        m.setattr(auth._keys, "fetch_data", lambda: published)
        assert (await auth.authenticate(token(user_id="c1"))).user_id == "c1"
        staff = await auth.authenticate(token(scope="admin"))
        assert staff.user_id is None and staff.has("admin")
        with pytest.raises(Unauthorized):
            await auth.authenticate(token(user_id=7))
        published["keys"] = [{**jwk, "kid": "other"}]
        auth._keys.jwk_set_cache.jwk_set_with_timestamp = None  # type: ignore[union-attr]  # five minutes later
        with pytest.raises(Unauthorized):
            await auth.authenticate(token(user_id="c1"))


# --- agents ---


async def test_agent_versions_etag_and_rollback(api: Client) -> None:
    agent = await make_agent(api, tools=["hello_world"])
    url = f"/v1/agents/{agent['id']}"
    r = await api.http.patch(
        url, headers={**api.admin, "If-Match": '"1"'}, json={"config": {"system_prompt": "New."}}
    )
    assert r.headers["etag"] == '"2"' and r.json()["config"]["tools"] == ["hello_world"]
    assert (
        await api.http.patch(url, headers={**api.admin, "If-Match": '"1"'}, json={"name": "B"})
    ).status_code == 412
    back = (await api.http.post(f"{url}/rollback", headers=api.admin, json={"version": 1})).json()
    assert (back["version"], back["config"]["system_prompt"]) == (3, "You help.")
    versions = (await api.http.get(f"{url}/versions", headers=api.admin)).json()["data"]
    assert [v["version"] for v in versions] == [3, 2, 1]
    assert (await api.http.delete(url, headers=api.admin)).status_code == 204
    assert (await api.http.get(url, headers=api.admin)).status_code == 404


@pytest.mark.parametrize(
    "bad",
    [
        {"tools": ["execute"]},
        {"tools": ["write_file"]},
        {"model": "nope"},
        {"unknown": 1},
        {"system_prompt": ""},
    ],
)
async def test_bad_agent_definitions_are_refused(api: Client, bad: dict[str, Any]) -> None:
    r = await api.http.post(
        "/v1/agents", headers=api.admin, json={"slug": "bad", "name": "A", "config": {**CONFIG, **bad}}
    )
    assert r.status_code == 422


async def test_pagination_walks_everything_once(api: Client, user: str) -> None:
    h = api.as_(user)
    made = [
        (await api.http.post("/v1/threads", headers=h, json={"agent_id": "assistant"})).json()["id"]
        for _ in range(5)
    ]
    seen, cursor = [], None
    while True:
        page = (
            await api.http.get(
                "/v1/threads", headers=h, params={"limit": 2, **({"cursor": cursor} if cursor else {})}
            )
        ).json()
        seen += [t["id"] for t in page["data"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == made[::-1]
    assert (await api.http.get("/v1/threads?cursor=garbage", headers=h)).status_code == 400


# --- idempotency ---


async def test_idempotency_key(api: Client, user: str) -> None:
    h = {**api.as_(user), "Idempotency-Key": "k1"}
    url = "/v1/agents/assistant/runs"
    first = await api.http.post(url, headers=h, json={"input": "one"})
    again = await api.http.post(url, headers=h, json={"input": "one"})
    assert again.json()["id"] == first.json()["id"] and again.headers["idempotent-replayed"] == "true"
    assert (await api.http.post(url, headers=h, json={"input": "iki"})).status_code == 422
    other = await api.http.post(
        url, headers={**api.as_("x" + user), "Idempotency-Key": "k1"}, json={"input": "one"}
    )
    assert other.json()["id"] != first.json()["id"]
    h["Idempotency-Key"] = "k2"
    racing = await asyncio.gather(*(api.http.post(url, headers=h, json={"input": "x"}) for _ in range(5)))
    assert len({r.json()["id"] for r in racing if r.status_code == 202}) == 1
    h["Idempotency-Key"] = "k3"
    stream = await api.http.post("/v1/agents/assistant/stream", headers=h, json={"input": "x"})
    repeat = await api.http.post("/v1/agents/assistant/stream", headers=h, json={"input": "x"})
    assert repeat.status_code == 409 and repeat.json()["run_id"] == stream.headers["x-run-id"]


# --- memory, feedback, data rights ---


async def test_memory_is_kept_per_user_and_can_be_deleted(api: Client, user: str) -> None:
    h = api.as_(user)
    await api.ask(h, "remember: I like short answers")
    saved = (await api.http.get("/v1/memories", headers=h)).json()["data"]
    assert [m["text"] for m in saved] == ["remember: I like short answers"]
    assert (await api.http.get("/v1/memories", headers=api.as_("other"))).json()["data"] == []
    from wallet_assistant.adapters.llm.fake import ScriptedChatModel

    await api.ask(h, "hello")
    # Runs that other tests left to the worker may ask the model at the same time.
    assert any("I like short answers" in str(m[0].text) for m in ScriptedChatModel.seen)
    assert (await api.http.delete(f"/v1/memories/{saved[0]['id']}", headers=h)).status_code == 204
    assert (await api.http.get("/v1/memories", headers=h)).json()["data"] == []


async def test_export_and_erase(api: Client, user: str) -> None:
    h = api.as_(user)
    run = await api.ask(h, "remember: me")
    await api.http.post(f"/v1/runs/{run['id']}/feedback", headers=h, json={"score": 1, "comment": "good"})
    f = (await api.http.post("/v1/files", headers=h, files={"file": ("a.txt", b"x")})).json()
    data = (await api.http.post("/v1/privacy/export", headers=h)).json()
    assert data["threads"][0]["messages"] and data["memories"] and data["feedback"][0]["comment"] == "good"
    waiting = await api.ask(h, SEND)
    assert (await api.http.post("/v1/privacy/erase", headers=h)).status_code == 409
    await api.http.post(f"/v1/runs/{waiting['id']}/cancel", headers=h)
    assert (await api.http.post("/v1/privacy/erase", headers=h)).json()["erased"] == {
        "threads": 2,
        "memories": 1,
        "files": 1,
        "agent_files": 0,
    }
    empty = (await api.http.post("/v1/privacy/export", headers=h)).json()
    assert not any(empty[k] for k in ("threads", "runs", "memories", "feedback", "approvals", "files"))
    assert data["files"]
    assert (await api.http.get(f"/v1/files/{f['id']}/content", headers=h)).status_code == 404
    async with steps_engine(api.c) as engine, engine.connect() as c:
        from sqlalchemy import text

        for table in ("checkpoints", "subagent_states")[: 1 if engine.dialect.name == "sqlite" else None]:
            assert (
                await c.execute(
                    text(f"SELECT count(*) FROM {table} WHERE thread_id = :t"), {"t": run["thread_id"]}
                )
            ).scalar() == 0
    assert (await api.c.audit.verify(api.c.uow))[0]


# --- administration ---


async def test_key_rotation_and_revocation(api: Client) -> None:
    made = (
        await api.http.post(
            "/v1/admin/api-keys", headers=api.admin, json={"name": "k", "scopes": ["agents:read"]}
        )
    ).json()
    old = {"Authorization": f"Bearer {made['key']}"}
    assert (await api.http.get("/v1/agents", headers=old)).status_code == 200
    new = (
        await api.http.post(
            f"/v1/admin/api-keys/{made['id']}/rotate", headers=api.admin, json={"grace_seconds": 0}
        )
    ).json()
    assert (await api.http.get("/v1/agents", headers=old)).status_code == 401
    assert (await api.http.get("/v1/agents", headers={"X-API-Key": new["key"]})).status_code == 200
    await api.http.delete(f"/v1/admin/api-keys/{new['id']}", headers=api.admin)
    assert (await api.http.get("/v1/agents", headers={"X-API-Key": new["key"]})).status_code == 401
    listed = (await api.http.get("/v1/admin/api-keys?limit=100", headers=api.admin)).text
    assert made["key"] not in listed and "key_hash" not in listed


async def test_audit_log_cannot_be_changed(api: Client) -> None:
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    await make_agent(api)
    for statement in ("UPDATE audit_logs SET actor = 'x'", "DELETE FROM audit_logs", "TRUNCATE audit_logs")[
        : 2 if api.c.engine.dialect.name == "sqlite" else 3
    ]:
        with pytest.raises(DBAPIError, match="append-only"):
            async with api.c.engine.begin() as c:
                await c.execute(text(statement))


async def test_every_table_is_described(api: Client) -> None:
    from sqlalchemy import text

    from tests.unit.test_database_docs import PAGE, described

    if api.c.engine.dialect.name == "sqlite":
        pytest.skip("the page describes PostgreSQL")
    query = "SELECT table_name, column_name FROM information_schema.columns WHERE table_schema = current_schema() ORDER BY ordinal_position"
    found: dict[str, list[str]] = {}
    async with api.c.engine.connect() as c:
        for table, column in (await c.execute(text(query))).all():
            found.setdefault(table, []).append(column)
    page = described(PAGE.split("\n## Vector store")[0].split("\n## Files of SQLite")[0])
    found = {k: v for k, v in found.items() if v != ["id", "kb", "doc", "text", "source", "vector"]}
    assert {k: sorted(v) for k, v in found.items()} == {k: sorted(v) for k, v in page.items()}


async def test_usage_features_and_tools(api: Client, user: str) -> None:
    await api.ask(api.as_(user), "hello")
    usage = (await api.http.get("/v1/admin/usage", headers=api.admin)).json()["data"]
    assert sum(r["runs"] for r in usage) > 0 and sum(r["input_tokens"] for r in usage) > 0
    assert (await api.http.get("/v1/admin/features", headers=api.admin)).json()["features"]["hitl"] is True
    tools = {t["name"]: t for t in (await api.http.get("/v1/admin/tools", headers=api.admin)).json()["data"]}
    assert tools["send_message"]["requires_approval"] and not tools["hello_world"]["requires_approval"]


async def test_disabled_features_do_not_exist(make_settings: Any) -> None:
    settings = make_settings()
    keep = ("hitl", "pii_masking")
    settings.features = type(settings.features)(
        **{k: k in keep for k in type(settings.features).model_fields}
    )
    async with running(settings, worker=False) as api:
        for path in (
            "/v1/models",
            "/v1/knowledge-bases",
            "/v1/memories",
            "/v1/webhooks",
            "/v1/files/x",
            "/v1/schedules",
        ):
            assert (await api.http.get(path, headers=api.admin)).status_code == 404, path
        tools = {t["name"] for t in (await api.http.get("/v1/admin/tools", headers=api.admin)).json()["data"]}
        assert tools == {"hello_world", "send_message", "save_result", "ask_user"}


async def test_health(api: Client) -> None:
    assert (await api.http.get("/health/live")).status_code == 200
    ready = await api.http.get("/health/ready")
    assert ready.status_code == 200 and set(ready.json()["checks"].values()) == {"ok"}


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/x",
        "https://169.254.169.254/latest",
        "https://[::1]/",
        "http://example.com/",
        "https://10.0.0.1/",
        "ftp://example.com",
    ],
)
async def test_webhooks_cannot_target_internal_addresses(api: Client, url: str) -> None:
    r = await api.http.post("/v1/webhooks", headers=api.admin, json={"url": url, "events": ["run.failed"]})
    assert r.status_code == 422


async def test_sse_format(api: Client, user: str) -> None:
    r = await api.http.post("/v1/agents/assistant/stream", headers=api.as_(user), json={"input": "x"})
    assert r.headers["content-type"].startswith("text/event-stream")
    assert all(d["run_id"] == r.headers["x-run-id"] and i for _, d, i in sse(r.text))


def test_a_process_may_serve_a_part_of_the_api(make_settings: Any) -> None:
    from wallet_assistant.api.main import create_app

    def paths(**settings: Any) -> set[str]:
        return set(create_app(make_settings(**settings)).openapi()["paths"])

    everything, chat = paths(), paths(api={"serve": ["conversations"]})
    assert "/v1/admin/api-keys" in everything and "/v1/agents" in everything
    assert "/v1/runs/{run_id}" in chat and "/health/live" in chat
    assert (
        not {x for x in chat if x.startswith(("/v1/admin", "/v1/webhooks", "/v1/memories"))}
        and "/v1/agents" not in chat
    )
    with pytest.raises(ValueError, match="webhooks"):
        paths(api={"serve": ["webhooks"]}, features={"webhooks": False})
