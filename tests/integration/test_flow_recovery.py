"""Flows written with pydantic-graph after a crash, and once an operator has looked at them."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from pydantic_graph import BaseNode, End, GraphRunContext

from tests.conftest import not_in_workflows, running
from tests.integration.crash import Death, dies_and_recovers
from tests.integration.test_api import make_agent
from tests.integration.test_runs import messenger, resume, sent
from wallet_assistant.agent_runtime.flows import Flow, Steps
from wallet_assistant.agent_runtime.flows import own as own_flows
from wallet_assistant.domain.errors import Conflict, Unavailable
from wallet_assistant.domain.models import Principal

ON = {"features": {"graph_flows": True}}
WORLD: dict[str, Any] = {}


@dataclass
class Mail:
    to: str = ""


@dataclass
class Write(BaseNode[Mail, Steps, str]):
    async def run(self, ctx: GraphRunContext[Mail, Steps]) -> SendIt:
        WORLD["wrote"] += 1
        ctx.state.to = ctx.deps.request
        return SendIt("hi")


@dataclass
class SendIt(BaseNode[Mail, Steps, str]):
    text: str

    async def run(self, ctx: GraphRunContext[Mail, Steps]) -> End[str]:
        got = await ctx.deps.call("send_message", to=ctx.state.to, text=self.text)
        if WORLD["after"]:
            await WORLD["after"]()
        return End(f"Sent: {got.get('reference', got)}")


@pytest.fixture
def pays(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A flow whose second step sends what the first one wrote."""
    WORLD.update(wrote=0, after=None)
    monkeypatch.setattr(
        own_flows,
        "register",
        lambda flows: flows.add(
            Flow("pay", "Sends one", start=Write, steps=[Write, SendIt], state=Mail, uses=("send_message",))
        ),
    )
    return WORLD


@pytest.mark.parametrize("save", ["steps", "restart"])
@not_in_workflows
async def test_a_step_that_dies_sends_once(
    make_settings: Any, user: str, pays: dict[str, Any], save: str
) -> None:
    pays["after"] = death = Death()
    async with running(make_settings(flows={"save": save}, **ON)) as api:
        run = await api.ask(api.as_(user), "ada@example.com", (await make_agent(api, flow="pay"))["slug"])
        before = sent(api, user)
        done = await dies_and_recovers(api, user, run, death)
        assert done["status"] == "succeeded" and "MSG" in done["output"] and sent(api, user) - before == 1, (
            done
        )


async def test_a_flow_is_held_and_goes_on_with_what_the_operator_found(
    make_settings: Any, user: str, pays: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    operator = Principal("op", "test", frozenset({"flows:read", "flows:write"}))
    async with running(make_settings(**ON)) as api:
        run = await api.ask(api.as_(user), "ada@example.com", (await make_agent(api, flow="pay"))["slug"])
        before = sent(api, user)

        async def down(*_: Any) -> Any:
            raise Unavailable("no answer")

        down.__self__ = messenger(api)  # type: ignore[attr-defined]
        with monkeypatch.context() as m:
            m.setattr(messenger(api), "send", down)
            m.setitem(api.c.actions._lookups, "send_message", down)
            done = (await resume(api, user, run)).json()
        assert done["error"]["code"] == "needs_operator", done
        [flow] = await api.c.flows.find(operator, 1, thread_id=run["thread_id"])
        shown = await api.c.flows.show(operator, flow.id)
        assert shown["status"] == "held" and shown["unresolved"], shown
        with pytest.raises(Conflict):
            await api.c.flows.resume(operator, flow.id, "too early")
        await api.c.flows.settle(
            operator,
            flow.id,
            shown["unresolved"][0]["call"],
            "succeeded",
            "it is there",
            {"reference": "THEIRS-1"},
        )
        with pytest.raises(Conflict):
            await api.c.flows.edit(operator, flow.id, {"to": "x"}, "x")
        run_id = (await api.c.flows.resume(operator, flow.id, "checked"))["run_id"]
        after = await api.until(api.as_(user), run_id, "succeeded", "failed", "interrupted")
        assert (
            after["status"] == "succeeded" and "THEIRS-1" in after["output"] and sent(api, user) == before
        ), after
        assert pays["wrote"] == 1
