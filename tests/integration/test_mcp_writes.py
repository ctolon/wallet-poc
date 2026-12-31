"""Tools of MCP servers that change something: on the ledger, with a key, and never sent twice."""

from __future__ import annotations

import asyncio
import json
import threading
from typing import Any

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from tests.conftest import Client, not_in_workflows, running
from tests.contract.containers import free_port
from tests.integration.crash import dies_and_recovers
from tests.integration.test_mcp import agent_with, answer, serve
from wallet_assistant.agent_runtime.tools.mcp import _says_nothing

KEYED = {
    "target": ["to"],
    "key": "reference",
    "key_prefix": "tr-",
    "lookup": "get_transfer",
    "operation": "pay",
}


def asks(tool: str, to: str, amount: int) -> str:
    return f"use {tool} " + json.dumps({"to": to, "amount": amount})


class Bank:
    """The other system. `lose` applies a payment without a usable answer."""

    def __init__(self) -> None:
        self.paid: list[tuple[str, int, str]] = []
        self.lose = self.knows = False
        self.stall = threading.Event()
        self.stall.set()
        self.arrived = threading.Event()


bank = Bank()


@pytest.fixture(scope="module")
def bank_url() -> Any:
    port, mcp = free_port(), MCPServer("bank")

    def pay(to: str, amount: int, reference: str) -> str:
        if amount < 0:
            raise ToolError("no such amount")
        bank.paid.append((to, amount, reference))
        bank.arrived.set()
        if bank.lose:
            raise ValueError("internal error")
        return f"paid {amount} to {to}"

    @mcp.tool()
    async def send_money(to: str, amount: int, reference: str) -> str:
        """Pays somebody."""
        done = pay(to, amount, reference)
        await asyncio.to_thread(bank.stall.wait)
        return done

    @mcp.tool()
    def wire(to: str, amount: int) -> str:
        """Pays somebody, without a reference."""
        return pay(to, amount, "")

    @mcp.tool()
    def get_transfer(reference: str) -> str:
        """Finds a payment."""
        found = [p for p in bank.paid if p[2] == reference]
        return f"paid {found[0][1]} to {found[0][0]}" if found and bank.knows else ""

    @mcp.tool()
    def balance() -> str:
        """Reads."""
        return "7"

    for url in serve(mcp.streamable_http_app(), port):
        yield f"{url}/mcp"


@pytest.fixture(autouse=True)
def new_bank() -> None:
    bank.__init__()  # type: ignore[misc]


def settings(make_settings: Any, url: str, described: dict[str, Any] | None = None, **more: Any) -> Any:
    server = {
        "url": url,
        "tools": ["send_money", "wire", "get_transfer", "balance"],
        "reads": ["get_transfer", "balance"],
        "actions": {"send_money": KEYED} if described is None else described,
    }
    return make_settings(features={"mcp": True}, mcp_servers={"bank": server}, **more)


async def ledger(api: Client, run: dict[str, Any]) -> list[Any]:
    async with api.c.uow() as uow:
        return await uow.tool_executions.find(run_id=run["id"])


async def pays(
    api: Client, user: str, slug: str, to: str = "ada", amount: int = 5, tool: str = "send_money"
) -> dict[str, Any]:
    run = await api.ask(api.as_(user), asks(tool, to, amount), slug)
    return await answer(api, user, run, {"type": "approve"}) if run["status"] == "interrupted" else run


async def test_a_payment_has_an_entry_and_a_key(bank_url: str, make_settings: Any, user: str) -> None:
    async with running(settings(make_settings, bank_url)) as api:
        slug = await agent_with(api, ["send_money", "balance"])
        run = await api.ask(api.as_(user), asks("send_money", "ada", 5), slug)
        assert run["status"] == "interrupted" and set(run["approvals"][0]["args"]) == {"to", "amount"}, (
            run
        )  # the model does not see the key
        done = await answer(api, user, run, {"type": "approve"})
        assert "paid 5 to ada" in done["output"], done
        [entry] = await ledger(api, run)
        assert entry.status == "succeeded" and entry.operation == "pay"
        assert bank.paid[0][2].startswith("tr-") and len(bank.paid[0][2]) == 43
        read = await api.ask(api.as_(user), "use balance now", slug)
        assert read["status"] == "succeeded" and "7" in read["output"] and not await ledger(api, read), read


async def test_an_error_may_hide_a_payment(bank_url: str, make_settings: Any, user: str) -> None:
    async with running(settings(make_settings, bank_url)) as api:
        slug, bank.lose = await agent_with(api, ["send_money"]), True
        done = await pays(api, user, slug)
        assert "did not confirm" in done["output"] and (await ledger(api, done))[0].status == "unknown", done
        bank.lose = False
        assert (
            "no confirmed result" in (await pays(api, user, slug, amount=7))["output"] and len(bank.paid) == 1
        )
        assert "paid 5 to bob" in (await pays(api, user, slug, to="bob"))["output"]
        bank.knows = True  # now they can say what became of it
        assert "has just been confirmed" in (await pays(api, user, slug))["output"] and len(bank.paid) == 2
        assert "paid 5 to ada" in (await pays(api, user, slug))["output"] and len(bank.paid) == 3


async def test_an_error_that_is_final_locks_nothing(bank_url: str, make_settings: Any, user: str) -> None:
    async with running(
        settings(make_settings, bank_url, {"send_money": {**KEYED, "errors_are_final": True}})
    ) as api:
        slug = await agent_with(api, ["send_money"])
        done = await pays(api, user, slug, amount=-1)
        assert "no such amount" in done["output"] and (await ledger(api, done))[0].status == "failed", done
        assert "paid 5" in (await pays(api, user, slug))["output"]


async def test_a_tool_that_nobody_described_is_locked_as_a_whole(
    bank_url: str, make_settings: Any, user: str
) -> None:
    async with running(settings(make_settings, bank_url, {})) as api:
        slug, bank.lose = await agent_with(api, ["wire"]), True
        await pays(api, user, slug, tool="wire")
        bank.lose = False
        assert (
            "no confirmed result" in (await pays(api, user, slug, to="bob", tool="wire"))["output"]
            and len(bank.paid) == 1
        )


@pytest.mark.parametrize(
    ("actions", "more", "says"),
    [
        ({"send_money": {**KEYED, "target": ["whom"]}}, {}, "whom"),
        ({"send_money": {"target": ["to"], "lookup": "get_transfer"}}, {}, "lookup"),
        ({}, {"actions": {"require_for_mcp_writes": True}}, "describe it"),
        (
            {"send_money": KEYED, "wire": {"target": ["to"]}},
            {"actions": {"require_key": True}},
            "require_key",
        ),
    ],
)
async def test_wrong_descriptions_are_refused_at_the_start(
    bank_url: str, make_settings: Any, actions: dict[str, Any], more: dict[str, Any], says: str
) -> None:
    with pytest.raises(RuntimeError, match=says):
        async with running(settings(make_settings, bank_url, actions, **more), worker=False):
            pass


@pytest.mark.parametrize(
    ("text", "nothing"),
    [
        ("", True),
        ("null", True),
        ('{"result": ""}', True),
        ('{"found": false, "items": []}', True),
        ("0", False),
        ('{"id": 7, "note": null}', False),
        ("paid", False),
    ],
)
def test_an_empty_answer_is_not_a_find(text: str, nothing: bool) -> None:
    assert _says_nothing(text) is nothing


class Arrives:
    """The worker dies once the payment has arrived."""

    class came:
        @staticmethod
        async def wait() -> None:
            await asyncio.to_thread(bank.arrived.wait, 10)


@not_in_workflows
@pytest.mark.parametrize("knows", [True, False])
async def test_a_worker_that_dies_while_it_pays(
    bank_url: str, make_settings: Any, user: str, knows: bool
) -> None:
    async with running(settings(make_settings, bank_url)) as api:
        run = await api.ask(
            api.as_(user), asks("send_money", "ada", 5), await agent_with(api, ["send_money"])
        )
        bank.knows = knows
        bank.stall.clear()
        try:
            done = await dies_and_recovers(api, user, run, Arrives)
        finally:
            bank.stall.set()
        assert len(bank.paid) == 1, bank.paid
        assert ("paid 5 to ada" if knows else "did not confirm") in done["output"], done
        [entry] = await ledger(api, run)
        assert entry.status == ("succeeded" if knows else "unknown")
