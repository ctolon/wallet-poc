"""The MCP server, with the messages that clients send."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.conftest import EMAIL, Client, running
from tests.integration.test_api import make_agent
from tests.integration.test_runs import SEND, sent


async def rpc(api: Client, user: str, method: str, params: Any = None, **headers: str) -> dict[str, Any]:
    body = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params or {}}
    r = await api.http.post(
        "/mcp",
        headers={**api.as_(user), "Accept": "application/json, text/event-stream", **headers},
        json=body,
    )
    assert r.status_code == 200, r.text
    if r.headers["content-type"].startswith("text/event-stream"):
        return [json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")][-1]
    return r.json()


async def call(api: Client, user: str, name: str, **args: Any) -> tuple[str, bool]:
    result = (await rpc(api, user, "tools/call", {"name": name, "arguments": args}))["result"]
    return result["content"][0]["text"], result["isError"]


def value(text: str, name: str) -> str:
    return next(line.split(": ", 1)[1] for line in text.splitlines() if line.startswith(f"{name}: "))


async def test_the_handshake(api: Client, user: str) -> None:
    hello = (
        await rpc(
            api, user, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}}
        )
    )["result"]
    assert hello["protocolVersion"] == "2025-06-18" and "tools" in hello["capabilities"]
    assert (await rpc(api, user, "initialize", {"protocolVersion": "1999-01-01"}))["result"][
        "protocolVersion"
    ] == "2025-11-25"
    assert (await rpc(api, user, "ping"))["result"] == {}
    assert (await rpc(api, user, "resources/list"))["error"]["code"] == -32601
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert (await api.http.post("/mcp", headers=api.as_(user), json=note)).status_code == 202
    assert (await api.http.get("/mcp", headers=api.as_(user))).status_code == 405
    assert (await api.http.post("/mcp", json=note)).status_code == 401
    foreign = {**api.as_(user), "Origin": "https://evil.example"}
    assert (await api.http.post("/mcp", headers=foreign, json=note)).status_code == 403
    for bad in (b"{", b"[]", b'{"id": 1}'):
        assert (await api.http.post("/mcp", headers=api.as_(user), content=bad)).status_code == 400


async def test_an_agent_is_a_tool(api: Client, user: str) -> None:
    tools = {t["name"]: t for t in (await rpc(api, user, "tools/list"))["result"]["tools"]}
    assert (
        tools["ask_assistant"]["inputSchema"]["required"] == ["message"] and "decide_operation" not in tools
    )
    text, failed = await call(api, user, "ask_assistant", message="hello")
    assert text.startswith("Echo: hello") and not failed
    thread = value(text, "conversation_id")
    again, _ = await call(api, user, "ask_assistant", message="more", conversation_id=thread)
    assert value(again, "conversation_id") == thread
    assert (await call(api, "someone-else", "ask_assistant", message="x", conversation_id=thread))[1]
    for name, args in (
        ("ask_nobody", {"message": "x"}),
        ("ask_assistant", {}),
        ("ask_assistant", {"message": "x", "conversation_id": "1"}),
    ):
        assert (await call(api, user, name, **args))[1]


async def test_a_question_is_passed_on(api: Client, user: str) -> None:
    agent = await make_agent(api, tools=["ask_user"])
    text, failed = await call(api, user, "ask_" + agent["slug"].replace("-", "_"), message="ask me something")
    assert "Which colour?" in text and '"red"' in text and not failed
    answered, _ = await call(api, user, "answer_question", run_id=value(text, "run_id"), answer="green")
    assert answered.startswith("green")


async def test_the_other_program_cannot_approve(api: Client, user: str) -> None:
    before = sent(api, user)
    text, _ = await call(api, user, "ask_assistant", message=SEND)
    assert "in the application itself" in text and EMAIL in text
    for name, args in (
        ("decide_operation", {"decision": "approve"}),
        ("answer_question", {"answer": "approve"}),
    ):
        assert (await call(api, user, name, run_id=value(text, "run_id"), **args))[1]
    assert sent(api, user) == before


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_unless_that_is_allowed(make_settings: Any, user: str, decision: str) -> None:
    async with running(make_settings(mcp_server={"approvals": True})) as api:
        text, _ = await call(api, user, "ask_assistant", message=SEND)
        run = value(text, "run_id")
        assert (await call(api, user, "decide_operation", run_id=run, decision="yes"))[1]
        _, failed = await call(api, user, "decide_operation", run_id=run, decision=decision)
        assert not failed and sent(api, user) == (decision == "approve")


# --- the protocol from 2026-07-28 on: no handshake, every request says who speaks what ---

META = "io.modelcontextprotocol/"


async def modern(
    api: Client, user: str, method: str, params: Any = None, asks: bool = True, **headers: str
) -> Any:
    capabilities = {"elicitation": {"form": {}}} if asks else {}
    meta = {f"{META}protocolVersion": "2026-07-28", f"{META}clientCapabilities": capabilities}
    params = {**(params or {}), "_meta": meta}
    said = {
        "MCP-Protocol-Version": "2026-07-28",
        "Mcp-Method": method,
        **({"Mcp-Name": params["name"]} if "name" in params else {}),
    }
    sent_headers = {**api.as_(user), "Accept": "application/json, text/event-stream", **said, **headers}
    r = await api.http.post(
        "/mcp", headers=sent_headers, json={"jsonrpc": "2.0", "id": 7, "method": method, "params": params}
    )
    if r.headers["content-type"].startswith("text/event-stream"):
        return r.status_code, [
            json.loads(line[6:]) for line in r.text.splitlines() if line.startswith("data: ")
        ][-1]
    return r.status_code, r.json()


async def test_requests_without_a_handshake(api: Client, user: str) -> None:
    status, found = await modern(api, user, "server/discover")
    assert (
        status == 200
        and found["result"]["supportedVersions"] == ["2026-07-28"]
        and found["result"]["resultType"] == "complete"
    )
    _, listed = await modern(api, user, "tools/list")
    assert listed["result"]["cacheScope"] == "private" and "ask_assistant" in {
        t["name"] for t in listed["result"]["tools"]
    }
    status, unknown = await modern(api, user, "resources/list")
    assert (status, unknown["error"]["code"]) == (404, -32601)
    status, wrong = await modern(api, user, "tools/list", **{"Mcp-Method": "tools/call"})
    assert (status, wrong["error"]["code"]) == (400, -32020)
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {"_meta": {f"{META}protocolVersion": "2027-01-01", f"{META}clientCapabilities": {}}},
    }
    r = await api.http.post(
        "/mcp",
        headers={**api.as_(user), "MCP-Protocol-Version": "2027-01-01", "Mcp-Method": "tools/list"},
        json=body,
    )
    assert (
        r.status_code == 400
        and r.json()["error"]["code"] == -32022
        and r.json()["error"]["data"]["supported"] == ["2026-07-28"]
    )


async def test_the_client_asks_its_user(api: Client, user: str) -> None:
    agent = await make_agent(api, tools=["ask_user"])
    first = {"name": "ask_" + agent["slug"].replace("-", "_"), "arguments": {"message": "ask me something"}}
    _, answer = await modern(api, user, "tools/call", first)
    result = answer["result"]
    assert result["resultType"] == "input_required", result
    [(key, question)] = result["inputRequests"].items()
    assert "Which colour?" in question["params"]["message"] and question["method"] == "elicitation/create"
    again = {
        **first,
        "requestState": result["requestState"],
        "inputResponses": {key: {"action": "accept", "content": {"answer": "green"}}},
    }
    _, stranger = await modern(api, f"{user}-2", "tools/call", again)
    assert stranger["result"]["isError"]  # the state is only good for the user it was given to
    _, done = await modern(api, user, "tools/call", again)
    assert done["result"]["resultType"] == "complete" and done["result"]["content"][0]["text"].startswith(
        "green"
    ), done
    _, told = await modern(api, user, "tools/call", first, asks=False)
    assert "Which colour?" in told["result"]["content"][0]["text"]  # a client that cannot ask gets the text


async def test_the_client_cannot_approve_unless_allowed(api: Client, user: str) -> None:
    _, answer = await modern(
        api, user, "tools/call", {"name": "ask_assistant", "arguments": {"message": SEND}}
    )
    assert "in the application itself" in answer["result"]["content"][0]["text"]
    before, run = sent(api, user), value(answer["result"]["content"][0]["text"], "run_id")
    forged = {"name": "ask_assistant", "arguments": {}, "requestState": run, "inputResponses": {}}
    approvals = (await api.http.get(f"/v1/runs/{run}", headers=api.as_(user))).json()["approvals"]
    forged["inputResponses"] = {
        a["id"]: {"action": "accept", "content": {"decision": "approve"}} for a in approvals
    }
    await modern(api, user, "tools/call", forged)
    assert sent(api, user) == before


@pytest.mark.parametrize("decision", ["approve", "reject", None])
async def test_approval_in_the_client(make_settings: Any, user: str, decision: str | None) -> None:
    async with running(make_settings(mcp_server={"approvals": True})) as api:
        first = {"name": "ask_assistant", "arguments": {"message": SEND}}
        result = (await modern(api, user, "tools/call", first))[1]["result"]
        reply = {"action": "accept", "content": {"decision": decision}} if decision else {"action": "cancel"}
        again = {
            **first,
            "requestState": result["requestState"],
            "inputResponses": dict.fromkeys(result["inputRequests"], reply),
        }
        await modern(api, user, "tools/call", again)
        assert sent(api, user) == (decision == "approve")
