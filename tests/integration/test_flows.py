"""Graph flows: called like an agent and like a tool, with approvals, and across processes."""

from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from typing import Any

import pytest
from pydantic_ai.exceptions import ApprovalRequired
from pydantic_graph import BaseNode, End, GraphRunContext

from tests.conftest import Client, running
from tests.integration.test_api import make_agent
from tests.integration.test_runs import resume
from wallet_assistant.adapters.llm.fake import ScriptedChatModel
from wallet_assistant.agent_runtime.flows import Flow, Flows, Steps
from wallet_assistant.agent_runtime.flows import own as own_flows
from wallet_assistant.agent_runtime.tools import own as own_tools
from wallet_assistant.agent_runtime.tools.base import schema_tool

MODES = ["restart"] if os.environ.get("TEST_WORKFLOWS") else ["steps", "restart"]


ON = {"features": {"graph_flows": True}}


@pytest.fixture(scope="module")
async def api(make_settings: Any) -> Any:
    async with running(make_settings(**ON)) as client:
        yield client


async def calls(api: Client, run_id: str) -> list[Any]:
    async with api.c.uow() as uow:
        return await uow.tool_executions.find(run_id=run_id)


async def test_a_flow_answers_in_place_of_a_model(api: Client, user: str) -> None:
    agent = await make_agent(api, flow="announce")
    run = await api.ask(api.as_(user), "Tell Ada about the picnic", agent["slug"])
    assert run["status"] == "interrupted" and run["approvals"][0]["tool"] == "send_message", run
    assert not await calls(api, run["id"])
    done = (await resume(api, user, run)).json()
    assert done["status"] == "succeeded" and "Sent to" in done["output"], done
    assert len(await calls(api, run["id"])) == 1
    assert done["usage"]["input_tokens"] > 0
    follow = await api.ask(api.as_(user), "Tell Bob about it too", agent["slug"], thread_id=run["thread_id"])
    assert follow["status"] == "interrupted"


async def test_a_rejected_call_takes_the_other_way(api: Client, user: str) -> None:
    agent = await make_agent(api, flow="announce")
    run = await api.ask(api.as_(user), "Tell Ada about the picnic", agent["slug"])
    done = (await resume(api, user, run, "reject")).json()
    assert done["status"] == "succeeded" and "You did not approve it" in done["output"], done
    assert not await calls(api, run["id"])


async def test_an_agent_calls_a_flow_as_a_tool(api: Client, user: str) -> None:
    agent = await make_agent(api, tools=["announce"])
    run = await api.ask(api.as_(user), 'use announce {"request": "tell Ada"}', agent["slug"])
    assert run["status"] == "interrupted" and run["approvals"][0]["tool"] == "send_message", run
    done = (await resume(api, user, run)).json()
    assert done["status"] == "succeeded" and "Sent to" in done["output"], done
    assert len(await calls(api, run["id"])) == 1


@pytest.mark.parametrize("save", MODES)
async def test_another_process_goes_on_after_the_approval(make_settings: Any, user: str, save: str) -> None:
    settings = make_settings(flows={"save": save}, **ON)
    async with running(settings, worker=False) as api:
        agent = await make_agent(api, flow="announce")
        run = await api.ask(api.as_(user), "Tell Ada about the picnic", agent["slug"])
        assert run["status"] == "interrupted", run
        ScriptedChatModel.seen.clear()
    async with running(settings, worker=False) as api:
        done = (await resume(api, user, run)).json()
        assert done["status"] == "succeeded" and "Sent to" in done["output"], done
        assert len(await calls(api, run["id"])) == 1
        assert not ScriptedChatModel.seen  # what the user approved is not written a second time


async def test_a_flow_is_drawn_and_checked(api: Client) -> None:
    drawn = api.c.runtime.flows()["announce"]
    assert "send" in drawn.lower() and "-->" in drawn
    body = {
        "slug": "x-flow",
        "name": "x",
        "config": {"system_prompt": "x", "flow": "announce", "tools": ["hello_world"]},
    }
    r = await api.http.post("/v1/agents", headers=api.admin, json=body)
    assert r.status_code == 422 and "tools" in r.text
    body["config"] = {"system_prompt": "x", "flow": "no_such"}
    r = await api.http.post("/v1/agents", headers=api.admin, json=body)
    assert r.status_code == 422 and "announce" in r.text


async def test_a_cancelled_flow_sends_nothing(api: Client, user: str) -> None:
    agent = await make_agent(api, flow="announce")
    run = await api.ask(api.as_(user), "Tell Ada about the picnic", agent["slug"])
    r = await api.http.post(f"/v1/runs/{run['id']}/cancel", headers=api.as_(user))
    assert r.status_code in (200, 202), r.text
    await asyncio.sleep(0)
    assert not await calls(api, run["id"])


@dataclass
class Nothing:
    """A flow without a state."""


@pytest.fixture
def research(monkeypatch: pytest.MonkeyPatch) -> None:
    """A flow with a step that works as an agent."""

    @dataclass
    class Look(BaseNode[Nothing, Steps, str]):
        async def run(self, ctx: GraphRunContext[Nothing, Steps]) -> End[str]:
            return End(await ctx.deps.ask(ctx.deps.request, tools=["hello_world"]))

    @dataclass
    class Send(BaseNode[Nothing, Steps, str]):
        async def run(self, ctx: GraphRunContext[Nothing, Steps]) -> End[str]:
            return End(await ctx.deps.ask(ctx.deps.request, tools=["send_message"]))

    def register(flows: Flows) -> None:
        flows.add(
            Flow(
                "research",
                "Looks something up",
                start=Look,
                steps=[Look],
                state=Nothing,
                uses=("hello_world",),
            )
        )
        flows.add(Flow("careless", "Sends", start=Send, steps=[Send], state=Nothing, uses=("send_message",)))

    monkeypatch.setattr(own_flows, "register", register)


async def test_a_step_works_as_an_agent(make_settings: Any, user: str, research: None) -> None:
    async with running(make_settings(**ON), worker=False) as api:
        agent = await make_agent(api, flow="research")
        run = await api.ask(api.as_(user), 'use hello_world {"name": "Ada"}', agent["slug"])
        assert run["status"] == "succeeded" and "Hello, Ada!" in run["output"], run
        assert run["usage"]["model_calls"] == 2  # one to call the tool, one to answer
        refused = await api.ask(
            api.as_(user), "use send_message now", (await make_agent(api, flow="careless"))["slug"]
        )
        assert refused["status"] == "failed", refused  # a tool that may need an approval is not lent


async def test_a_tool_that_asks_after_its_approval_still_runs(
    make_settings: Any, user: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    @dataclass
    class Pay(BaseNode[Nothing, Steps, str]):
        async def run(self, ctx: GraphRunContext[Nothing, Steps]) -> End[str]:
            return End(str(await ctx.deps.call("pay_shop", amount=5)))

    @dataclass
    class Waste(BaseNode[Nothing, Steps, str]):
        async def run(self, ctx: GraphRunContext[Nothing, Steps]) -> End[str]:
            await ctx.deps.ask("hello")
            return End(await ctx.deps.ask(ctx.deps.request, tools=["hello_world"]))

    def register(flows: Flows) -> None:
        flows.add(Flow("pay", "Pays", start=Pay, steps=[Pay], state=Nothing, uses=("pay_shop",)))
        flows.add(
            Flow("waste", "Asks too often", start=Waste, steps=[Waste], state=Nothing, uses=("hello_world",))
        )

    given = own_tools.register

    def tools(registry: Any, box: Any) -> None:
        given(registry, box)

        async def pay_shop(ctx: Any, amount: int) -> str:
            if "said" not in (
                ctx.tool_call_metadata or {}
            ):  # as tools/mcp.py does it for a question of the server
                raise ApprovalRequired(
                    metadata={"pause": {"round": 0, "shown": [{"question": "Which colour?"}]}}
                )
            return f"paid {amount}"

        schema = {"type": "object", "properties": {"amount": {"type": "integer"}}}
        registry.add(writes=True, source="mcp:shop")(
            schema_tool(pay_shop, "pay_shop", "Pays", schema, takes_ctx=True)
        )

    monkeypatch.setattr(own_flows, "register", register)
    monkeypatch.setattr(own_tools, "register", tools)
    async with running(make_settings(**ON), worker=False) as api:
        run = await api.ask(api.as_(user), "go", (await make_agent(api, flow="pay"))["slug"])
        assert run["approvals"][0]["tool"] == "pay_shop", run
        run = (await resume(api, user, run)).json()
        assert run["approvals"][0]["tool"] == "ask_user", run
        answer = {
            "decisions": [{"approval_id": run["approvals"][0]["id"], "type": "answer", "message": "blue"}],
            "mode": "wait",
        }
        run = (await api.http.post(f"/v1/runs/{run['id']}/resume", headers=api.as_(user), json=answer)).json()
        assert run["status"] == "succeeded" and run["output"] == "paid 5", run
        agent = await make_agent(api, flow="waste", max_model_calls=2)
        ScriptedChatModel.seen.clear()
        run = await api.ask(api.as_(user), 'use hello_world {"name": "Ada"}', agent["slug"])
        assert run["usage"]["model_calls"] == len(ScriptedChatModel.seen) == 2, (
            run
        )  # also those without a result
