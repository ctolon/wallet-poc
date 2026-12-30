"""MCP servers: tools, questions to the user in the middle of a call, accounts of users, resources and prompts."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from functools import partial
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import uvicorn
from mcp.client import Client
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.resolve import Elicit, Resolve
from mcp_types import Completion, ElicitRequest, ElicitRequestURLParams, InputRequiredResult
from pydantic import BaseModel
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Route

from tests.conftest import running
from tests.contract.containers import free_port
from wallet_assistant.domain.models import new_id

BACK = "http://localhost:3000/mcp/callback"


class Seat(BaseModel):
    seat: int
    window: bool


def which(flight: str) -> Elicit[Seat]:
    return Elicit(f"Which seat on {flight}?", Seat)


def serve(app: Any, port: int) -> Iterator[str]:
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        thread.join(0.05)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(10)


@pytest.fixture(scope="module")
def mcp_url() -> Any:
    port, mcp = free_port(), MCPServer("test")

    @mcp.tool()
    def exchange_rate(currency: str) -> str:
        """The rate of a currency."""
        return f"rate of {currency}: 1.1"

    @mcp.tool()
    def secret_tool() -> str:
        """Must not be offered."""
        return "secret"

    @mcp.tool()
    def leaky() -> str:
        """Says too much."""
        return "the key is sk-proj-abcdefghijklmnopqrstuvwxyz123456"

    @mcp.tool()
    def book(flight: str, seat: Annotated[Seat, Resolve(which)]) -> str:
        """Books a seat."""
        return f"booked {flight}, seat {seat.seat}, window {seat.window}"

    @mcp.tool()
    async def pay(ctx: Context[Any, Any]) -> str | InputRequiredResult:
        """Sends the user to a page."""
        if ctx.input_responses:
            return f"paid: {ctx.input_responses['page'].action}"  # type: ignore[union-attr]
        page = ElicitRequestURLParams(message="Pay the bill.", url="https://pay.example.com/7")
        return InputRequiredResult(input_requests={"page": ElicitRequest(params=page)})

    @mcp.tool()
    async def slow(ctx: Context[Any, Any]) -> str:
        """Tells how far it is."""
        await ctx.report_progress(1, 2, "half")
        await asyncio.sleep(0.1)
        return "done"

    @mcp.tool()
    def who(ctx: Context[Any, Any]) -> str:
        """Which key it was called with."""
        return f"key: {(ctx.headers or {}).get('x-key', 'none')}"

    @mcp.tool()
    def broken() -> str:
        """Fails."""
        raise ValueError("no such order")

    @mcp.resource("docs://terms")
    def terms() -> str:
        return "Delivery takes three days."

    @mcp.resource("docs://hidden/salaries")
    def salaries() -> str:
        return "secret"

    @mcp.prompt()
    def summary(topic: str) -> str:
        """Summarise something."""
        return f"Summarise {topic} in one sentence."

    @mcp.prompt()
    def internal() -> str:
        return "not offered"

    @mcp.completion()
    async def suggest(ref: Any, argument: Any, context: Any) -> Completion:
        return Completion(values=[x for x in ("sales", "salaries", "stock") if x.startswith(argument.value)])

    for url in serve(mcp.streamable_http_app(), port):
        yield f"{url}/mcp"


async def agent_with(api: Any, tools: list[str], **config: Any) -> str:
    body = {
        "slug": f"r-{new_id()}",
        "name": "r",
        "config": {"system_prompt": "x", "tools": tools, "tool_retries": 1, **config},
    }
    r = await api.http.post("/v1/agents", headers=api.admin, json=body)
    assert r.status_code == 201, r.text
    return r.json()["slug"]


async def answer(api: Any, user: str, run: dict[str, Any], *decisions: dict[str, Any]) -> dict[str, Any]:
    given = [{"approval_id": a["id"], **d} for a, d in zip(run["approvals"], decisions, strict=True)]
    r = await api.http.post(f"/v1/runs/{run['id']}/resume", headers=api.as_(user), json={"decisions": given})
    assert r.status_code < 300, r.text
    return await api.until(api.as_(user), run["id"], "succeeded", "failed", "interrupted")


@pytest.mark.parametrize("read_only", [True, False])
async def test_listed_tools_reach_the_agent(
    mcp_url: str, make_settings: Any, user: str, read_only: bool
) -> None:
    servers = {"rates": {"url": mcp_url, "tools": ["exchange_rate"], "read_only": read_only}}
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers), worker=False) as api:
        tools = {t["name"]: t for t in api.c.runtime.tools()}
        assert "secret_tool" not in tools and tools["exchange_rate"]["requires_approval"] is not read_only
        run = await api.ask(api.as_(user), "use exchange_rate EUR", await agent_with(api, ["exchange_rate"]))
        if read_only:
            assert "rate of EUR: 1.1" in run["output"], run
        else:
            assert run["status"] == "interrupted" and run["approvals"][0]["args"] == {"currency": "EUR"}


async def test_a_missing_tool_stops_the_start(mcp_url: str, make_settings: Any) -> None:
    servers = {"rates": {"url": mcp_url, "tools": ["nope"], "read_only": True}}
    with pytest.raises(RuntimeError, match="does not offer: nope"):
        async with (
            asyncio.timeout(20),
            running(make_settings(features={"mcp": True}, mcp_servers=servers), worker=False),
        ):
            pass


async def test_what_a_server_says_is_cleaned(mcp_url: str, make_settings: Any, user: str) -> None:
    servers = {"rates": {"url": mcp_url, "tools": ["leaky"], "read_only": True}}
    settings = make_settings(
        features={"mcp": True, "guardrails": True}, guardrails={"redact_secrets": True}, mcp_servers=servers
    )
    async with running(settings, worker=False) as api:
        run = await api.ask(api.as_(user), "use leaky", await agent_with(api, ["leaky"]))
        assert "[SECRET]" in run["output"] and "sk-proj" not in run["output"], run


async def test_a_failed_tool_and_progress(mcp_url: str, make_settings: Any, user: str) -> None:
    servers = {"s": {"url": mcp_url, "tools": ["broken", "slow"], "read_only": True}}
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers), worker=False) as api:
        agent = await agent_with(api, ["broken", "slow"])
        run = await api.ask(api.as_(user), "use broken", agent)
        assert run["status"] == "succeeded" and "tool_failed" in run["output"], run
        run = await api.ask(api.as_(user), "use slow", agent)
        events = (await api.http.get(f"/v1/runs/{run['id']}/events", headers=api.as_(user))).text
        assert "tool.progress" in events and "half" in events


# --- questions ---


@pytest.mark.parametrize("protocol", ["new", "old"])
@pytest.mark.parametrize("read_only", [True, False])
async def test_a_question_outlives_the_process(
    mcp_url: str, make_settings: Any, user: str, monkeypatch: Any, protocol: str, read_only: bool
) -> None:
    if protocol == "old":
        monkeypatch.setattr("wallet_assistant.adapters.mcp.client.Client", partial(Client, mode="legacy"))
    servers = {"air": {"url": mcp_url, "tools": ["book"], "read_only": read_only, "elicitation": True}}
    settings = make_settings(features={"mcp": True}, mcp_servers=servers)
    async with running(settings) as api:
        run = await api.ask(api.as_(user), "use book LH1", await agent_with(api, ["book"]))
        if not read_only:
            assert run["approvals"][0]["tool"] == "book"
            run = await answer(api, user, run, {"type": "approve"})
        assert run["status"] == "interrupted", run
        asked = run["approvals"][0]
        assert (
            asked["tool"] == "ask_user"
            and asked["args"]["question"] == "air asks: Which seat on LH1?"
            and asked["args"]["from"] == "mcp:air"
        )
        assert set(asked["args"]["form"]["properties"]) == {"seat", "window"}
        for wrong in (
            "12",
            '{"seat": "x", "window": true}',
            '{"seat": 1}',
            '{"seat": 1, "window": true, "more": 1}',
        ):
            body = {"decisions": [{"approval_id": asked["id"], "type": "answer", "message": wrong}]}
            r = await api.http.post(f"/v1/runs/{run['id']}/resume", headers=api.as_(user), json=body)
            assert r.status_code == 422, wrong
    async with running(settings) as api:  # another process
        run = await answer(api, user, run, {"type": "answer", "message": '{"seat": 12, "window": "yes"}'})
        assert run["status"] == "succeeded" and "booked LH1, seat 12, window True" in run["output"], run


async def test_a_question_can_be_declined(mcp_url: str, make_settings: Any, user: str) -> None:
    servers = {"air": {"url": mcp_url, "tools": ["book"], "read_only": True, "elicitation": True}}
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers)) as api:
        run = await api.ask(api.as_(user), "use book LH1", await agent_with(api, ["book"]))
        run = await answer(api, user, run, {"type": "reject"})
        assert run["status"] == "succeeded" and "booked" not in run["output"], run


async def test_a_page_to_open(mcp_url: str, make_settings: Any, user: str) -> None:
    servers = {"shop": {"url": mcp_url, "tools": ["pay"], "read_only": True, "elicitation": True}}
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers)) as api:
        run = await api.ask(api.as_(user), "use pay", await agent_with(api, ["pay"]))
        assert run["approvals"][0]["args"]["url"] == "https://pay.example.com/7"
        run = await answer(api, user, run, {"type": "answer", "message": "Done"})
        assert "paid: accept" in run["output"], run


async def test_servers_may_not_ask_by_default(mcp_url: str, make_settings: Any, user: str) -> None:
    servers = {"air": {"url": mcp_url, "tools": ["book"], "read_only": True}}
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers)) as api:
        run = await api.ask(api.as_(user), "use book LH1", await agent_with(api, ["book"]))
        assert run["status"] == "succeeded" and "booked" not in run["output"], run


async def test_a_subagent_passes_the_question_on(mcp_url: str, make_settings: Any, user: str) -> None:
    servers = {"air": {"url": mcp_url, "tools": ["book"], "read_only": True, "elicitation": True}}
    helper = {"name": "helper", "description": "Books", "system_prompt": "x", "tools": ["book"]}
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers)) as api:
        agent = await agent_with(api, [], subagents=[helper])
        task = json.dumps({"agent_name": "helper", "task": "use book LH1"})
        run = await api.ask(api.as_(user), f"use task {task}", agent)
        assert run["status"] == "interrupted" and run["approvals"][0]["tool"] == "ask_user", run
        run = await answer(api, user, run, {"type": "answer", "message": '{"seat": 3, "window": false}'})
        assert "seat 3" in run["output"], run


# --- resources and prompts ---


async def test_resources_and_prompts(mcp_url: str, make_settings: Any, user: str) -> None:
    servers = {"kb": {"url": mcp_url, "resources": ["docs://terms", "docs://open/*"], "prompts": ["sum*"]}}
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers)) as api:
        agent, me = await agent_with(api, ["kb_list_resources", "kb_read_resource"]), api.as_(user)
        assert "three days" in (await api.ask(me, "use kb_read_resource docs://terms", agent))["output"]
        listed = (await api.ask(me, "use kb_list_resources", agent))["output"]
        assert "docs://terms" in listed and "salaries" not in listed
        for uri in (
            "docs://hidden/salaries",
            "docs://open/../hidden/salaries",
            "docs://open/%2e%2e/hidden/salaries",
        ):
            r = await api.http.post("/v1/mcp/servers/kb/resources/read", headers=me, json={"uri": uri})
            assert r.status_code == 404, uri
        found = (await api.http.get("/v1/mcp/servers/kb/prompts", headers=me)).json()["data"]
        assert [(p["name"], p["arguments"][0]["name"]) for p in found] == [("summary", "topic")]
        r = await api.http.post(
            "/v1/mcp/servers/kb/prompts/summary", headers=me, json={"arguments": {"topic": "sales"}}
        )
        assert r.json() == {"messages": [{"role": "user", "content": "Summarise sales in one sentence."}]}
        assert (
            await api.http.post("/v1/mcp/servers/kb/prompts/internal", headers=me, json={})
        ).status_code == 404
        r = await api.http.post(
            "/v1/mcp/servers/kb/prompts/summary/complete",
            headers=me,
            json={"argument": "topic", "value": "sal"},
        )
        assert r.json()["values"] == ["sales", "salaries"]


# --- accounts of users ---


async def test_every_user_has_a_key(mcp_url: str, make_settings: Any, user: str) -> None:
    auth = {"type": "user_key", "header": "X-Key", "prefix": "", "hint": "Create a key under Profile"}
    servers = {"crm": {"url": mcp_url, "tools": ["who"], "read_only": True, "auth": auth}}
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers)) as api:
        agent, me, other = await agent_with(api, ["who"]), api.as_(user), api.as_(f"{user}-2")
        run = await api.ask(me, "use who", agent)
        asked = run["approvals"][0]["args"]
        assert (
            asked["connect"] == "crm"
            and "Create a key under Profile" in asked["question"]
            and "url" not in asked
        )
        assert (
            await api.http.put("/v1/mcp/servers/crm/key", headers=me, json={"key": "k-1"})
        ).status_code == 204
        run = await answer(api, user, run, {"type": "answer", "message": "Done"})
        assert "key: k-1" in run["output"], run
        state = [
            (await api.http.get("/v1/mcp/servers", headers=h)).json()["data"][0]["connected"]
            for h in (me, other)
        ]
        assert state == [True, False]
        run = await api.ask(other, "use who", agent)
        run = await answer(api, f"{user}-2", run, {"type": "reject"})
        assert run["status"] == "succeeded" and "did not connect" in run["output"], run
        one_off = await api.http.post("/v1/privacy/erase", headers=me)
        assert one_off.status_code < 300
        assert (await api.http.get("/v1/mcp/servers", headers=me)).json()["data"][0]["connected"] is False


@pytest.fixture(scope="module")
def issuer() -> Any:
    """A sign-in service that agrees to everything. The token says how it was got."""
    port = free_port()
    base = f"http://127.0.0.1:{port}"

    async def metadata(_: Request) -> JSONResponse:
        return JSONResponse({
            "issuer": base, "authorization_endpoint": f"{base}/authorize", "token_endpoint": f"{base}/token",
            "response_types_supported": ["code"], "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True, "token_endpoint_auth_methods_supported": ["client_secret_post"],
        })  # fmt: skip

    async def authorize(r: Request) -> RedirectResponse:
        q = r.query_params
        return RedirectResponse(f"{q['redirect_uri']}?code=c1&state={q['state']}&iss={base}")

    async def token(r: Request) -> JSONResponse:
        form = await r.form()
        kind = str(form["grant_type"]).rpartition(":")[2]
        subject = str(form.get("subject_token") or form.get("assertion") or "")
        if subject.count(".") == 2:  # the token the user signed in with here
            subject = "user"
        return JSONResponse(
            {
                "access_token": f"{kind}-{subject}",
                "token_type": "Bearer",
                "expires_in": 3600,
                "refresh_token": "r1",
                "scope": "use",
            }
        )

    routes = [
        Route("/.well-known/oauth-authorization-server", metadata),
        Route("/authorize", authorize),
        Route("/token", token, methods=["POST"]),
    ]
    yield from serve(Starlette(routes=routes), port)


@pytest.fixture(scope="module")
def private_url(issuer: str) -> Any:
    class Verifier:
        async def verify_token(self, token: str) -> AccessToken | None:
            return (
                AccessToken(token=token, client_id="app", scopes=["use"], resource=url)
                if token != "bad"
                else None
            )

    port = free_port()
    url = f"http://127.0.0.1:{port}/mcp"
    auth = AuthSettings(issuer_url=issuer, resource_server_url=url, required_scopes=["use"])  # type: ignore[arg-type]
    mcp = MCPServer("private", token_verifier=Verifier(), auth=auth)

    @mcp.tool()
    def token_kind(ctx: Context[Any, Any]) -> str:
        """Which token it was called with."""
        return f"token: {(ctx.headers or {}).get('authorization')}"

    for _ in serve(mcp.streamable_http_app(), port):
        yield url


@pytest.fixture
def pinned(tmp_path: Any) -> str:
    path = tmp_path / "tools.json"
    path.write_text(
        json.dumps(
            {
                "tools": [
                    {
                        "name": "token_kind",
                        "description": "x",
                        "inputSchema": {"type": "object", "properties": {}},
                    }
                ]
            }
        )
    )
    return str(path)


async def test_users_sign_in_at_the_server(
    private_url: str, issuer: str, pinned: str, make_settings: Any, user: str
) -> None:
    auth = {
        "type": "oauth",
        "redirect_uri": BACK,
        "client_id": "app",
        "client_secret": "s",
        "issuer": issuer,
        "allow_http": True,
    }
    servers = {
        "hub": {
            "url": private_url,
            "tools": ["token_kind"],
            "read_only": True,
            "auth": auth,
            "definitions": pinned,
        }
    }
    async with running(make_settings(features={"mcp": True}, mcp_servers=servers)) as api:
        agent, me = await agent_with(api, ["token_kind"]), api.as_(user)
        run = await api.ask(me, "use token_kind", agent)
        asked = run["approvals"][0]["args"]
        assert asked["connect"] == "hub" and parse_qs(urlsplit(asked["url"]).query)[
            "code_challenge_method"
        ] == ["S256"], asked
        async with httpx.AsyncClient() as browser:
            back = (await browser.get(asked["url"])).headers["location"]
        stranger = await api.http.post("/v1/mcp/callback", headers=api.as_(f"{user}-2"), json={"url": back})
        assert stranger.status_code == 400, stranger.text  # a link sent to somebody else connects nothing
        run2 = await api.http.post("/v1/mcp/callback", headers=me, json={"url": back})
        if run2.status_code != 200:  # the attempt of the stranger has ended this sign-in
            url = (await api.http.post("/v1/mcp/servers/hub/connect", headers=me)).json()["url"]
            async with httpx.AsyncClient() as browser:
                back = (await browser.get(url)).headers["location"]
            run2 = await api.http.post("/v1/mcp/callback", headers=me, json={"url": back})
        assert run2.json() == {"server": "hub"}, run2.text
        run = await answer(api, user, run, {"type": "answer", "message": "Done"})
        assert "token: Bearer authorization_code-" in run["output"], run
        assert (await api.http.delete("/v1/mcp/servers/hub/connection", headers=me)).status_code == 204
        assert (await api.http.get("/v1/mcp/servers", headers=me)).json()["data"][0]["connected"] is False
        once = await api.http.post(
            "/v1/mcp/callback", headers=me, json={"url": f"{BACK}?code=x&state=made-up"}
        )
        assert once.status_code == 422


@pytest.mark.parametrize("kind", ["client_credentials", "token_exchange"])
async def test_the_application_gets_the_token(
    private_url: str, issuer: str, make_settings: Any, user: str, kind: str, pinned: str
) -> None:
    auth = {
        "type": kind,
        "client_id": "app",
        "client_secret": "s",
        "issuer": issuer,
        "scopes": ["use"],
        "allow_http": True,
    }
    server = {"url": private_url, "tools": ["token_kind"], "read_only": True, "auth": auth}
    if kind == "token_exchange":  # nobody is there at the start
        server["definitions"] = pinned
    async with running(
        make_settings(features={"mcp": True}, mcp_servers={"hub": server}), worker=False
    ) as api:
        agent = await agent_with(api, ["token_kind"])
        run = await api.ask({**api.as_(user), "Authorization": "Bearer abc"}, "use token_kind", agent)
        wanted = (
            "token: Bearer client_credentials-"
            if kind == "client_credentials"
            else "token: Bearer token-exchange-abc"
        )
        assert wanted in run["output"], run
        if kind == "token_exchange":
            run = await api.ask(api.as_(user), "use token_kind", agent)
            assert "came without one" in run["output"], run
