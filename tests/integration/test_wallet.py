"""The wallet itself: its server, sending money, the spending report, and what the shipped configuration switches on."""

from __future__ import annotations

import os
import socket
import subprocess
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from tests.conftest import Client, running
from tests.integration.test_api import make_agent
from wallet_assistant.adapters.llm.fake import ScriptedChatModel
from wallet_assistant.adapters.mcp.client import McpClient
from wallet_assistant.agent_runtime.flows.own.spending_report import as_csv, twice
from wallet_assistant.domain.errors import Forbidden, Unavailable
from wallet_assistant.domain.models import Principal

ROOT = Path(__file__).parents[2]
SHIPPED = yaml.safe_load((ROOT / "deploy/config.yaml").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def wallet() -> Any:
    """wallet-mcp in a process of its own, with its own packages."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen(
        ["uv", "run", "-q", "server.py"],
        cwd=ROOT / "wallet-mcp",
        env={k: v for k, v in os.environ.items() if k != "VIRTUAL_ENV"} | {"PORT": str(port)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(300):
            try:
                httpx.get(f"http://127.0.0.1:{port}/health", timeout=1)
                break
            except httpx.TransportError:
                assert server.poll() is None, "wallet-mcp did not start"
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        server.terminate()
        server.wait(10)


@pytest.fixture(scope="module")
async def api(make_settings: Any, wallet: str) -> Any:
    settings = make_settings(
        features={"mcp": True, "graph_flows": True},
        mcp_servers={"wallet": {**SHIPPED["mcp_servers"]["wallet"], "url": wallet}},
        hitl=SHIPPED["hitl"],
        flows=SHIPPED["flows"],
    )
    async with running(settings) as client:
        yield client


@pytest.fixture
def order(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """What the model reads in a request for a transfer."""
    said, reply = {"to": "liam", "amount": "25", "currency": None, "note": "Lunch"}, ScriptedChatModel._reply

    def instead(self: Any, sent: Any, info: Any) -> Any:
        for tool in info.output_tools:
            fields = tool.parameters_json_schema.get("properties", {})
            if "to" in fields:
                return tool.name, said
            if "days" in fields:
                return tool.name, {"days": 30}
        return reply(self, sent, info)

    monkeypatch.setattr(ScriptedChatModel, "_reply", instead)
    return said


def as_(api: Client, name: str) -> dict[str, str]:
    return {**api.as_(name), "X-Wallet-User": name}


async def decide(api: Client, name: str, run: dict[str, Any], kind: str = "approve") -> Any:
    body = {"decisions": [{"approval_id": a["id"], "type": kind} for a in run["approvals"]], "mode": "wait"}
    return (await api.http.post(f"/v1/runs/{run['id']}/resume", headers=as_(api, name), json=body)).json()


async def balance(api: Client, name: str) -> str:
    agent = await make_agent(api, tools=["get_balances"])
    run = await api.ask(as_(api, name), "use get_balances now", agent["slug"])
    assert run["status"] == "succeeded", run
    return str(run["output"])


async def test_money_is_sent_once_after_approval(api: Client, order: dict[str, Any]) -> None:
    agent, h = await make_agent(api, tools=["transfer_money"]), as_(api, "emma.wilson")
    assert "4826.37" in await balance(api, "emma.wilson")
    run = await api.ask(h, "use transfer_money 25 euros to Liam for lunch", agent["slug"])
    assert run["status"] == "interrupted", run
    [asked] = run["approvals"]
    assert asked["tool"] == "send_money"
    shown = {k: asked["args"][k] for k in ("to", "amount", "currency", "note")}
    assert shown == {"to": "Liam Carter", "amount": "25.00", "currency": "EUR", "note": "Lunch"}
    assert "4826.37" in await balance(api, "emma.wilson")  # nothing has moved yet
    done = await decide(api, "emma.wilson", run)
    assert done["status"] == "succeeded" and "Sent 25.00 EUR to Liam Carter" in done["output"], done
    assert "4801.37" in await balance(api, "emma.wilson")
    assert "343.64" in await balance(api, "liam.carter")


async def test_a_refusal_sends_nothing(api: Client, order: dict[str, Any]) -> None:
    agent, before = await make_agent(api, tools=["transfer_money"]), await balance(api, "sofia.rossi")
    run = await api.ask(as_(api, "sofia.rossi"), "use transfer_money 25 to Liam", agent["slug"])
    done = await decide(api, "sofia.rossi", run, "reject")
    assert "Nothing was sent" in done["output"], done
    assert await balance(api, "sofia.rossi") == before


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"amount": "900"}, "not enough money"),
        ({"to": "somebody"}, "no contact"),
        ({"amount": None}, "how much"),
        ({"currency": "USD"}, "only possible in EUR"),
    ],
)
async def test_what_cannot_be_sent_is_not_asked(
    api: Client, order: dict[str, Any], change: Any, reason: str
) -> None:
    order |= {"to": "emma", **change}
    agent = await make_agent(api, tools=["transfer_money"])
    run = await api.ask(as_(api, "liam.carter"), "use transfer_money as I said", agent["slug"])
    assert run["status"] == "succeeded" and reason in run["output"], run


def answers_get_lost(monkeypatch: pytest.MonkeyPatch, *tools: str) -> list[dict[str, Any]]:
    """The wallet does what it is asked, but its answers to these tools do not arrive."""
    call, sent = McpClient.call, []

    async def lossy(
        self: Any, caller: Any, name: str, args: dict[str, Any], *more: Any, **options: Any
    ) -> Any:
        found = await call(self, caller, name, args, *more, **options)
        if name == "send_money":
            sent.append(args)
        if name in tools:
            raise Unavailable("the answer was lost")
        return found

    monkeypatch.setattr(McpClient, "call", lossy)
    return sent


async def test_a_lost_answer_is_looked_up(
    api: Client, order: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    order |= {"to": "sofia", "amount": "1"}
    agent, sent = await make_agent(api, tools=["transfer_money"]), answers_get_lost(monkeypatch, "send_money")
    run = await api.ask(as_(api, "emma.wilson"), "use transfer_money 1 to Sofia", agent["slug"])
    assert "reference" not in run["approvals"][0]["args"]
    done = await decide(api, "emma.wilson", run)
    assert "Sent 1.00 EUR to Sofia Rossi" in done["output"], done
    assert len(sent) == 1 and sent[0]["reference"].startswith("tr-")


async def test_what_nobody_knows_waits_for_two_operators(
    api: Client, order: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    order |= {"to": "noah", "amount": "2"}
    agent, h = await make_agent(api, tools=["transfer_money"]), as_(api, "emma.wilson")
    with monkeypatch.context() as broken:
        sent = answers_get_lost(broken, "send_money", "get_transfer")
        run = await api.ask(h, "use transfer_money 2 to Noah", agent["slug"])
        done = await decide(api, "emma.wilson", run)
        assert done["error"]["code"] == "needs_operator", done
        order["amount"] = "3"  # another amount is still the same person
        again = await api.ask(h, "use transfer_money 3 to Noah", agent["slug"])
        assert again["status"] == "succeeded" and not again["approvals"], again
        assert len(sent) == 1
    ann, bob = (Principal(x, "test", frozenset({"flows:read", "flows:write"})) for x in ("ann", "bob"))
    flows = api.c.flows
    [flow] = await flows.find(ann, 10, status="held")
    [open_] = (await flows.show(ann, flow.id))["unresolved"]
    await flows.settle(
        ann, flow.id, open_["call"], "succeeded", "in the wallet's list", {"reference": sent[0]["reference"]}
    )
    proposal = (await flows.resume(ann, flow.id, "settled"))["proposal"]
    with pytest.raises(Forbidden):
        await flows.decide(ann, proposal["id"], True)
    run_id = (await flows.decide(bob, proposal["id"], True))["run_id"]
    done = await api.until(h, run_id, "succeeded", "failed", "interrupted")
    assert "Sent 2.00 EUR to Noah Bennett" in done["output"], done


async def test_a_report_can_be_downloaded(api: Client, order: dict[str, Any]) -> None:
    agent, h = (
        await make_agent(api, tools=["spending_report"], files="scratch", artifacts=True),
        as_(api, "noah.bennett"),
    )
    run = await api.ask(h, "use spending_report for the last month", agent["slug"])
    assert run["status"] == "succeeded", run
    found = (await api.http.get("/v1/artifacts", headers=h, params={"thread_id": run["thread_id"]})).json()[
        "data"
    ]
    assert sorted(x["path"].rsplit(".")[-1] for x in found) == ["csv", "md"]
    [report] = [x for x in found if x["path"].endswith(".md")]
    text = (await api.http.get(f"/v1/artifacts/{report['id']}/content", headers=h)).text
    assert "## By category" in text and "and again on" in text  # the subscription that was charged twice
    other = as_(api, "emma.wilson")
    assert (await api.http.get(f"/v1/artifacts/{report['id']}/content", headers=other)).status_code == 404


async def test_the_shipped_assistant_starts_with_its_protection(make_settings: Any, wallet: str) -> None:
    settings = make_settings(
        features={"mcp": True, "graph_flows": True, "rag": True, "memory": True},
        mcp_servers={"wallet": {**SHIPPED["mcp_servers"]["wallet"], "url": wallet}},
        hitl=SHIPPED["hitl"],
    )
    seed = SHIPPED["agents"]["seed"]
    assert seed["scan_tool_results"] and set(seed["judge_calls"]) == {"freeze_card", "transfer_money"}
    async with running(settings, worker=False) as api:
        without = {**seed, "approvals": {"send_money": "skip"}}
        for config, status in ((without, 422), (seed, 201)):
            body = {"slug": "shipped", "name": "Shipped", "config": config}
            made = await api.http.post("/v1/agents", headers=api.admin, json=body)
            assert made.status_code == status, made.text
        run = await api.ask(as_(api, "emma.wilson"), "hello", "shipped")
        assert run["status"] == "succeeded", run


def payment(date: str, **more: str) -> dict[str, str]:
    known = {
        "counterparty": "Shop",
        "category": "shopping",
        "amount": "-5.00",
        "currency": "EUR",
        "status": "completed",
    }
    return {"date": date, **known, **more}


def test_what_counts_as_charged_twice() -> None:
    first = payment("2026-01-01")
    assert len(twice([payment("2026-01-03"), first])) == 1
    for other in (
        payment("2026-01-09"),
        payment("2026-01-01", amount="-6.00"),
        payment("2026-01-01", status="declined"),
        payment("2026-01-01", counterparty="Other"),
    ):
        assert not twice([first, other])


def test_a_spreadsheet_does_not_run_a_note() -> None:
    assert "'=HYPERLINK" in as_csv([payment("2026-01-01", note="=HYPERLINK(1)")])
