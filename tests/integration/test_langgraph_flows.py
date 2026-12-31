"""Flows written with LangGraph: crashes, results that are not known, operators, steps at the same time."""

from __future__ import annotations

import operator
from collections.abc import Callable
from typing import Annotated, Any, TypedDict

import pytest
from langgraph.graph import START, StateGraph

from tests.conftest import KEY, Client, not_in_workflows, running
from tests.integration.crash import Death, dies_and_recovers
from tests.integration.test_api import make_agent
from tests.integration.test_parts import second  # noqa: F401
from tests.integration.test_runs import messenger, resume, sent
from wallet_assistant.agent_runtime.flows import own as own_flows
from wallet_assistant.agent_runtime.flows.base import Flows, Rejected
from wallet_assistant.agent_runtime.flows.langgraph import Flow, steps
from wallet_assistant.domain.errors import (
    ActionFailed,
    Conflict,
    Forbidden,
    NotFound,
    Unavailable,
    ValidationFailed,
)
from wallet_assistant.domain.models import FlowRun, Principal, new_id, now

ON = {"features": {"graph_flows": True}}
OPERATOR = Principal("op-1", "test", frozenset({"flows:read", "flows:write"}))
SECOND = Principal("op-2", "test", frozenset({"flows:read", "flows:write"}))


class State(TypedDict, total=False):
    request: str
    answer: str
    to: str
    text: str
    done: Annotated[list[str], operator.add]


class World:
    """What the steps do, as the test wants it."""

    def __init__(self) -> None:
        self.texts = iter(())
        self.text, self.before, self.after = "hi", self.nothing, self.nothing
        self.wrote = 0

    @staticmethod
    async def nothing() -> None:
        return None


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    w = World()

    async def write(state: State) -> dict[str, Any]:
        w.wrote += 1
        return {"to": state.get("request", ""), "text": w.text}

    async def send(state: State) -> dict[str, Any]:
        await w.before()
        got = await steps().call(
            "send_message", to=state.get("to", ""), text=next(w.texts, state.get("text", ""))
        )
        await w.after()
        return {"done": [str(got.get("reference", got))]}

    async def twice(state: State) -> dict[str, Any]:
        one = await steps().call("send_message", to=state.get("request", ""), text="same")
        two = await steps().call("send_message", to=state.get("request", ""), text="same")
        await w.after()
        return {"answer": f"{one['reference']} {two['reference']}"}

    async def tell(state: State) -> dict[str, Any]:
        return {"answer": f"Sent: {', '.join(state.get('done', []))}"}

    def branch(name: str) -> Callable[[State], Any]:
        async def step(state: State) -> dict[str, Any]:
            try:
                got = await steps().call("send_message", to=f"{name}@example.com", text=name)
            except Rejected:
                return {"done": [f"{name}: no"]}
            return {"done": [f"{name}: {got['to']}"]}

        return step

    async def join(state: State) -> dict[str, Any]:
        return {"answer": "; ".join(sorted(state.get("done", [])))}

    async def count(state: State) -> dict[str, Any]:
        return {"done": ["x"], "answer": f"round {len(state.get('done', [])) + 1}"}

    def register(flows: Flows) -> None:
        pay = StateGraph(State)
        for name, step in (("write", write), ("send", send), ("tell", tell)):
            pay.add_node(name, step)
        pay.add_edge(START, "write").add_edge("write", "send").add_edge("send", "tell").set_finish_point(
            "tell"
        )
        flows.add(Flow("pay", "Sends one", pay, uses=("send_message",), editable=("text",)))
        double = StateGraph(State)
        double.add_node("twice", twice)
        double.add_edge(START, "twice").set_finish_point("twice")
        flows.add(Flow("double", "Sends two", double, uses=("send_message",)))
        both = StateGraph(State)
        for name, step in (("ada", branch("ada")), ("bob", branch("bob")), ("join", join)):
            both.add_node(name, step)
        both.add_edge(START, "ada").add_edge(START, "bob").add_edge(["ada", "bob"], "join").set_finish_point(
            "join"
        )
        flows.add(Flow("beside", "Sends two at once", both, uses=("send_message",)))
        kept = StateGraph(State)
        kept.add_node("count", count)
        kept.add_edge(START, "count").set_finish_point("count")
        flows.add(Flow("counts", "Counts", kept, keeps="conversation"))

    monkeypatch.setattr(own_flows, "register", register)
    return w


async def asked(
    api: Client, user: str, flow: str = "pay", text: str = "ada@example.com", **body: Any
) -> dict[str, Any]:
    agent = await make_agent(api, flow=flow)
    return await api.ask(api.as_(user), text, agent["slug"], **body)


async def same_agent(api: Client, user: str, run: dict[str, Any], text: str) -> dict[str, Any]:
    r = await api.http.post(
        f"/v1/agents/{run['agent_id']}/invoke",
        headers=api.as_(user),
        json={"input": text, "thread_id": run["thread_id"]},
    )
    assert r.status_code == 200, r.text
    return r.json()


async def flow_of(api: Client, run: dict[str, Any]) -> FlowRun:
    async with api.c.uow() as uow:
        return (await uow.flows.find(run_id=run["id"]))[0]


async def entries(api: Client, flow: FlowRun) -> list[Any]:
    async with api.c.uow() as uow:
        return await uow.tool_executions.find(flow_id=flow.id, ascending=True)


def lost(monkeypatch: pytest.MonkeyPatch, api: Client, arrives: bool = False) -> Callable[[], None]:
    """The other system does not answer, and cannot be asked. The result brings it back."""
    app, original, find = messenger(api), messenger(api).send, api.c.actions._lookups["send_message"]

    async def send(*args: Any) -> Any:
        if arrives:
            await original(*args)
        raise Unavailable("no answer")

    async def down(*_: Any) -> Any:
        raise Unavailable("no answer")

    down.__self__ = app  # type: ignore[attr-defined]  # where the tests look for what was sent
    monkeypatch.setattr(app, "send", send)
    monkeypatch.setitem(api.c.actions._lookups, "send_message", down)

    def back() -> None:
        monkeypatch.setattr(app, "send", original)
        monkeypatch.setitem(api.c.actions._lookups, "send_message", find)

    return back


async def go_on(api: Client, user: str, flow: FlowRun, who: Principal = OPERATOR) -> dict[str, Any]:
    run_id = (await api.c.flows.resume(who, flow.id, "checked"))["run_id"]
    return await api.until(api.as_(user), run_id, "interrupted", "succeeded", "failed")


# --- crashes ---


@not_in_workflows
@pytest.mark.parametrize("where", ["before", "during", "after"])
async def test_a_step_that_dies_sends_once(
    make_settings: Any, user: str, world: World, where: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(**ON)) as api:
        run = await asked(api, user)
        before, death, app, original = sent(api, user), Death(), messenger(api), messenger(api).send

        async def during(*args: Any) -> Any:
            found = await original(*args)
            await death()
            return found

        if where == "during":
            monkeypatch.setattr(app, "send", during)
        else:
            setattr(world, where, death)
        done = await dies_and_recovers(api, user, run, death)
        assert done["status"] == "succeeded" and "MSG" in done["output"], done
        assert sent(api, user) - before == 1 and len(await entries(api, await flow_of(api, run))) == 1
        assert world.wrote == 1  # steps that are done are not repeated


@not_in_workflows
async def test_two_equal_calls_of_a_step_stay_two(make_settings: Any, user: str, world: World) -> None:
    world.after = death = Death()
    async with running(make_settings(**ON)) as api:
        run, before = await asked(api, user, "double"), sent(api, user)
        run = (await resume(api, user, run)).json()
        assert run["status"] == "interrupted", run  # the second one is asked about as well
        done = await dies_and_recovers(api, user, run, death)
        assert done["status"] == "succeeded" and sent(api, user) - before == 2, done


# --- a result nobody knows ---


async def test_a_flow_is_held_and_goes_on_with_what_the_operator_found(
    make_settings: Any, user: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(**ON)) as api:
        run, before = await asked(api, user), sent(api, user)
        back = lost(monkeypatch, api)
        done = (await resume(api, user, run)).json()
        assert done["status"] == "failed" and done["error"]["code"] == "needs_operator", done
        flow = await flow_of(api, run)
        assert (flow.status, flow.reason) == ("held", "outcome_unknown")
        assert await api.c.flows.count_held() >= 1
        again = await same_agent(
            api, user, run, "ada@example.com"
        )  # the conversation is not locked, only the target
        assert (
            again["status"] == "succeeded" and "no confirmed result" in again["output"] and world.wrote == 2
        ), again
        with pytest.raises(Conflict):
            await api.c.flows.resume(OPERATOR, flow.id, "too early")
        call = (await entries(api, flow))[0].id.removeprefix("flow:")
        await api.c.flows.settle(
            OPERATOR, flow.id, call, "succeeded", "it is in their list", {"reference": "THEIRS-1"}
        )
        back()
        shown = await api.c.flows.show(OPERATOR, flow.id)
        assert not shown["unresolved"] and "not sent again" in shown["warnings"][0], shown
        after = await go_on(api, user, flow)
        assert after["status"] == "succeeded" and "THEIRS-1" in after["output"], after
        assert after["thread_id"] == run["thread_id"] and after["id"] != run["id"]
        assert sent(api, user) == before and world.wrote == 2
        assert (await flow_of(api, after)).status == "completed"
        assert (await same_agent(api, user, run, "bob@example.com"))["status"] == "interrupted"


async def test_a_failed_call_that_goes_on_is_a_failure_for_the_step(
    make_settings: Any, user: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(**ON)) as api:
        run = await asked(api, user)
        back = lost(monkeypatch, api)
        await resume(api, user, run)
        flow = await flow_of(api, run)
        back()
        before, call = sent(api, user), (await entries(api, flow))[0].id.removeprefix("flow:")
        await api.c.flows.settle(OPERATOR, flow.id, call, "failed", "they never got it")
        after = await go_on(api, user, flow)
        assert after["status"] == "succeeded" and sent(api, user) == before, (
            after
        )  # the text of the failure is its result
        assert (await flow_of(api, after)).status == "failed"
        again = await asked(api, user, thread_id=None)
        assert again["status"] == "interrupted", again  # with a new approval it may be sent


async def test_nothing_else_goes_to_the_same_target(
    make_settings: Any, user: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(**ON)) as api:
        run = await asked(api, user)
        waits = await asked(api, user)  # asked before the first one is lost
        back = lost(monkeypatch, api)
        await resume(api, user, run)
        back()
        before = sent(api, user)
        late = (await resume(api, user, waits)).json()
        assert "no confirmed result" in late["output"] and sent(api, user) == before, late
        assert (
            await flow_of(api, waits)
        ).status == "failed"  # it has done nothing, so nobody has to look at it
        world.text = "another text"
        new = await asked(api, user, text="Ada@Example.com ")
        assert "no confirmed result" in new["output"], new  # not even asked about
        plain = await make_agent(api, tools=["send_message"])
        said = await api.ask(
            api.as_(user), 'use send_message {"to": "ada@example.com", "text": "x"}', plain["slug"]
        )
        assert said["status"] == "succeeded" and not said["approvals"] and sent(api, user) == before, said
        await api.http.delete(f"/v1/threads/{run['thread_id']}", headers=api.as_(user))
        assert "no confirmed result" in (await asked(api, user))["output"]
        other = await asked(api, user, text="bob@example.com")
        assert (await resume(api, user, other)).json()["status"] == "succeeded" and sent(
            api, user
        ) == before + 1
        assert (await asked(api, user + "x"))["status"] == "interrupted"


async def test_a_lookup_that_finds_the_first_one_opens_the_lock(
    make_settings: Any, user: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(**ON)) as api:
        run = await asked(api, user)
        back = lost(monkeypatch, api, arrives=True)
        await resume(api, user, run)
        back()
        before = sent(api, user)
        second = await asked(api, user)
        assert "has just been confirmed" in second["output"] and sent(api, user) == before, second
        assert (await asked(api, user))["status"] == "interrupted"


# --- a step that asks for something else when it runs again ---


@not_in_workflows
@pytest.mark.parametrize(
    ("rule", "first"),
    [
        ("stop", "failed"),
        ("ask_user", "failed"),
        ("first_wins", "failed"),
        ("ask_user", "succeeded"),
        ("first_wins", "succeeded"),
    ],
)
async def test_other_arguments_the_second_time(
    make_settings: Any, user: str, world: World, monkeypatch: pytest.MonkeyPatch, rule: str, first: str
) -> None:
    settings = make_settings(flows={"changed_arguments": rule}, **ON)
    async with running(settings) as api:
        run = await asked(api, user)
        original, record, death = messenger(api).send, api.c.actions._record, Death()

        async def send(*args: Any) -> Any:
            if first == "failed" and not death.came.is_set():
                raise ActionFailed("they refused")
            return await original(*args)

        async def dies(entry: Any, status: str, result: Any) -> Any:
            saved = await record(entry, status, result)
            if not death.came.is_set():
                world.texts = iter(["another text"] * 9)
            await death()
            return saved

        monkeypatch.setattr(messenger(api), "send", send)
        monkeypatch.setattr(api.c.actions, "_record", dies)
        before = sent(api, user)
        done = await dies_and_recovers(api, user, run, death)
        flow, new = await flow_of(api, run), sent(api, user) - before
        if first == "succeeded" or rule == "stop":
            assert done["error"]["code"] == "needs_operator" and (flow.status, flow.reason) == (
                "held",
                "arguments_changed",
            ), done
            assert new == (1 if first == "succeeded" else 0)
            with pytest.raises(Conflict):
                await api.c.flows.resume(OPERATOR, flow.id, "x")
            call = (await entries(api, flow))[0].id.removeprefix("flow:")
            await api.c.flows.settle(OPERATOR, flow.id, call, "accept", "the first one counts")
            after = await go_on(api, user, flow)
            assert after["status"] == "succeeded" and sent(api, user) - before == new, after
        elif rule == "first_wins":
            assert done["status"] == "succeeded" and "they refused" in done["output"] and not new, done
        else:
            assert (
                done["status"] == "interrupted" and done["approvals"][0]["args"]["text"] == "another text"
            ), done
            assert (await resume(api, user, done)).json()["status"] == "succeeded" and sent(
                api, user
            ) - before == 1


# --- operators ---


async def held(
    api: Client, user: str, monkeypatch: pytest.MonkeyPatch, status: str = "failed"
) -> tuple[dict[str, Any], FlowRun]:
    run = await asked(api, user)
    back = lost(monkeypatch, api)
    await resume(api, user, run)
    back()
    flow = await flow_of(api, run)
    call = (await entries(api, flow))[0].id.removeprefix("flow:")
    await api.c.flows.settle(OPERATOR, flow.id, call, status, "checked", {"reference": "R"})
    return run, flow


async def test_an_operator_corrects_the_state(
    make_settings: Any, user: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(**ON)) as api:
        run, flow = await held(api, user, monkeypatch)
        for values, error in (
            ({"to": "eve@example.com"}, ValidationFailed),
            ({"text": ["x"]}, ValidationFailed),
            ({}, ValidationFailed),
        ):
            with pytest.raises(error):
                await api.c.flows.edit(OPERATOR, flow.id, values, "x")
        with pytest.raises(Forbidden):
            await api.c.flows.edit(
                Principal("x", "test", frozenset({"flows:read"})), flow.id, {"text": "x"}, "x"
            )
        before = sent(api, user)
        await api.c.flows.edit(OPERATOR, flow.id, {"text": "corrected"}, "a typo")
        after = await go_on(api, user, flow)
        assert after["status"] == "interrupted" and after["approvals"][0]["args"]["text"] == "corrected", (
            after
        )  # what was approved before was another text
        done = (await resume(api, user, after)).json()
        assert done["status"] == "succeeded" and "MSG" in done["output"] and sent(api, user) == before + 1, (
            done
        )
        async with api.c.uow() as uow:
            seen = [x.action for x in await uow.audit_logs.find(limit=200, resource=f"flow:{flow.id}")]
        assert {"flow.edited", "flow.settled", "flow.resumed"} <= set(seen), seen
        assert run["id"] != after["id"]


async def test_two_people_where_the_settings_say_so(
    make_settings: Any, user: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(flows={"operator": {"edit": "two", "resume": "two"}}, **ON)) as api:
        run, flow = await held(api, user, monkeypatch)
        stale = (await api.c.flows.resume(OPERATOR, flow.id, "x"))["proposal"]["id"]
        edit = (await api.c.flows.edit(OPERATOR, flow.id, {"text": "better"}, "x"))["proposal"]["id"]
        with pytest.raises(Forbidden):
            await api.c.flows.decide(OPERATOR, edit, True)
        assert (await api.c.flows.show(OPERATOR, flow.id))["state"]["text"] == "hi"
        await api.c.flows.decide(SECOND, edit, True)
        assert (await api.c.flows.show(OPERATOR, flow.id))["state"]["text"] == "better"
        with pytest.raises(Conflict):  # it was proposed for the state before
            await api.c.flows.decide(SECOND, stale, True)
        new = (await api.c.flows.resume(SECOND, flow.id, "x"))["proposal"]["id"]
        busy = await same_agent(api, user, run, "bob@example.com")
        with pytest.raises(Conflict, match="active run"):
            await api.c.flows.decide(OPERATOR, new, True)
        await api.http.post(f"/v1/runs/{busy['id']}/cancel", headers=api.as_(user))
        await api.until(api.as_(user), busy["id"], "cancelled")
        run_id = (await api.c.flows.decide(OPERATOR, new, True))["run_id"]
        assert (await api.until(api.as_(user), run_id, "interrupted", "failed"))["status"] == "interrupted"


async def test_who_sees_what(make_settings: Any, user: str, world: World) -> None:
    async with running(make_settings(**ON)) as api:
        run = await asked(api, user)
        flow, owner = await flow_of(api, run), Principal(user, "test", frozenset({"chat"}), user_id=user)
        mine = await api.c.flows.show(owner, flow.id)
        assert (
            mine["status"] == "waiting"
            and "state" not in mine
            and [x["step"] for x in mine["steps"]][-1] == "send"
        ), mine
        assert "ada@example.com" not in str(await api.c.flows.history(owner, flow.id, 10))
        seen = await api.c.flows.show(OPERATOR, flow.id)
        assert seen["state"]["text"] == "hi" and "ada@example.com" not in str(seen), seen  # masked
        with pytest.raises(NotFound):
            await api.c.flows.show(Principal("y", "test", frozenset({"chat"}), user_id="somebody"), flow.id)


async def test_the_same_over_the_api(
    make_settings: Any, user: str, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with running(make_settings(**ON)) as api:
        run = await asked(api, user)
        back = lost(monkeypatch, api)
        await resume(api, user, run)
        back()
        _, plain = await api.c.api_keys.create("test", "operator", ["flows:read", "flows:write"])
        op, h = {"X-API-Key": plain}, api.as_(user)
        flow = (await api.http.get("/v1/flows?status=held", headers=h)).json()["data"][0]
        assert flow["run_id"] == run["id"] and flow["reason"] == "outcome_unknown", flow
        path = f"/v1/flows/{flow['id']}"
        assert "state" not in (await api.http.get(path, headers=h)).json()
        assert (await api.http.get(path, headers=api.as_("somebody"))).status_code == 404
        assert (await api.http.post(f"{path}/resume", headers=h, json={"reason": "x"})).status_code == 403
        seen = (await api.http.get(path, headers=op)).json()
        assert seen["editable"] == ["text"] and seen["unresolved"][0]["why"] == "unknown", seen
        early = await api.http.post(f"{path}/resume", headers=op, json={"reason": "x"})
        assert early.status_code == 409 and "unresolved" in early.text, early.text
        settle = {"status": "failed", "note": "they never got it"}
        assert (
            await api.http.post(
                f"{path}/actions/{seen['unresolved'][0]['call']}/settle", headers=op, json=settle
            )
        ).status_code == 204
        assert (
            await api.http.post(f"{path}/edit", headers=op, json={"values": {"to": "x"}, "reason": "x"})
        ).status_code == 422
        assert (
            await api.http.post(f"{path}/edit", headers=op, json={"values": {"text": "new"}, "reason": "x"})
        ).json() == {"run_id": None, "proposal": None}
        states = (await api.http.get(f"{path}/history", headers=op)).json()["data"]
        assert states[0]["state"]["text"] == "new" and states[1]["state"]["text"] == "hi", states
        after = (await api.http.post(f"{path}/resume", headers=op, json={"reason": "x"})).json()["run_id"]
        assert (await api.until(h, after, "interrupted", "failed"))["status"] == "interrupted"
        assert (
            await api.http.post(f"{path}/close", headers=op, json={"reason": "x"})
        ).status_code == 409  # it is not held any more


# --- steps at the same time ---


async def test_two_approvals_at_once(make_settings: Any, user: str, world: World) -> None:
    async with running(make_settings(flows={"parallel_approvals": True}, **ON)) as api:
        run, before = await asked(api, user, "beside"), sent(api, user)
        assert len(run["approvals"]) == 2, run
        ways = {a["args"]["text"]: a["id"] for a in run["approvals"]}
        decisions = [
            {"approval_id": ways["bob"], "type": "reject"},
            {"approval_id": ways["ada"], "type": "approve"},
        ]
        path = f"/v1/runs/{run['id']}/resume"
        one = await api.http.post(
            path, headers=api.as_(user), json={"decisions": decisions[:1], "mode": "wait"}
        )
        assert one.status_code >= 400 and sent(api, user) == before  # it goes on once all of them are decided
        done = (
            await api.http.post(path, headers=api.as_(user), json={"decisions": decisions, "mode": "wait"})
        ).json()
        assert done["output"] == "ada: ada@example.com; bob: no" and sent(api, user) == before + 1, done
        assert (await api.http.post("/v1/privacy/erase", headers=api.as_(user))).status_code == 200


async def test_approvals_at_once_have_to_be_switched_on(make_settings: Any, user: str, world: World) -> None:
    async with running(make_settings(**ON)) as api:
        run, before = await asked(api, user, "beside"), sent(api, user)
        assert run["status"] == "failed" and sent(api, user) == before, run


# --- what is kept ---


async def test_a_flow_may_keep_its_state_with_the_conversation(
    make_settings: Any, user: str, world: World
) -> None:
    async with running(make_settings(**ON)) as api:
        agent = await make_agent(api, flow="counts")
        first = await api.ask(api.as_(user), "go", agent["slug"])
        second = await api.ask(api.as_(user), "go", agent["slug"], thread_id=first["thread_id"])
        fresh = await api.ask(api.as_(user), "go", agent["slug"])
        assert [x["output"] for x in (first, second, fresh)] == ["round 1", "round 2", "round 1"]


async def test_the_state_is_deleted_with_the_conversation_and_in_time(
    make_settings: Any, user: str, world: World
) -> None:
    async with running(make_settings(**ON)) as api:

        async def kept(flow: FlowRun) -> bool:
            return (
                await api.c.runtime.flow_saver.aget_tuple(
                    {"configurable": {"thread_id": flow.id, "checkpoint_ns": ""}}
                )
                is not None
            )

        run = await asked(api, user)
        flow = await flow_of(api, run)
        assert await kept(flow)
        copy = await api.http.post("/v1/privacy/export", headers=api.as_(user))
        assert copy.status_code == 200 and [x["id"] for x in copy.json()["flows"]] == [flow.id], copy.text
        await api.http.post(f"/v1/runs/{run['id']}/cancel", headers=api.as_(user))
        assert (
            await api.http.delete(f"/v1/threads/{run['thread_id']}", headers=api.as_(user))
        ).status_code == 204
        assert not await kept(flow)
        other = await asked(api, user)
        waits = await flow_of(api, other)
        done = await flow_of(api, await asked(api, user, "counts"))
        while await api.c.flows.purge(now()):
            pass
        assert await kept(waits) and not await kept(done)


async def test_the_state_is_encrypted_and_gets_the_new_key(
    make_settings: Any, user: str, world: World
) -> None:
    from wallet_assistant.adapters.persistence.crypto import Cipher
    from wallet_assistant.adapters.persistence.flow_checkpoints import open_flow_checkpoints, rotate_flows

    other = "bm5ubm5ubm5ubm5ubm5ubm5ubm5ubm5ubm5ubm5ubm4="
    world.text = f"secret-{new_id()}"
    async with running(make_settings(**ON)) as api:
        flow = await flow_of(api, await asked(api, user))
        found = b"".join([bytes(x, "utf8") if isinstance(x, str) else bytes(x) for x in await raw(api, flow)])
        assert found and world.text.encode() not in found
        for keys, count in (((other, [KEY]), True), ((other, [KEY]), False)):
            done = [n async for _, n in rotate_flows(api.c.settings, Cipher(*keys))]
            assert (sum(done) > 0) is count, done
        async with open_flow_checkpoints(api.c.settings, Cipher(other)) as saver:  # the old key is gone
            tuple_ = await saver.aget_tuple({"configurable": {"thread_id": flow.id, "checkpoint_ns": ""}})
            assert tuple_ and tuple_.checkpoint["channel_values"]["text"] == world.text
        async for _ in rotate_flows(
            api.c.settings, Cipher(KEY, [other])
        ):  # the other tests use the same database
            pass


async def raw(api: Client, flow: FlowRun) -> list[Any]:
    """Every value that is stored for the flow, as it is in the database or the files."""
    from pathlib import Path

    import sqlalchemy as sa

    from wallet_assistant.adapters.persistence.dialect import make_engine
    from wallet_assistant.adapters.persistence.flow_checkpoints import FLOW_FOLDER, flow_file

    s = api.c.settings
    if s.persistence.checkpoints == "filesystem":
        return [f.read_bytes() for f in (Path(s.persistence.path) / FLOW_FOLDER).rglob("*") if f.is_file()]
    file = flow_file(s)
    engine = make_engine(f"sqlite:///{file}" if file else s.database.url.get_secret_value(), 1)
    out: list[Any] = []
    schema = "" if file else f"{s.flows.checkpoint_schema}."
    async with engine.connect() as c:
        for table in (
            ("checkpoints", "writes") if file else ("checkpoints", "checkpoint_blobs", "checkpoint_writes")
        ):
            rows = await c.execute(
                sa.text(f"select * from {schema}{table} where thread_id = :t"), {"t": flow.id}
            )
            out += [x if isinstance(x, bytes) else str(x) for row in rows for x in row]
    await engine.dispose()
    return out


async def test_a_flow_that_goes_on_is_not_judged_again(
    make_settings: Any,
    user: str,
    world: World,
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A second model lets the call through, and would refuse it when it is made again: half a payment helps nobody."""
    judge = request.getfixturevalue("second")
    async with running(make_settings(**ON)) as api:
        agent = await make_agent(api, tools=["pay"], judge_calls=["pay"])
        judge.update(fields={"response": "no"}, answer="no")
        run = await api.ask(api.as_(user), "use pay ada@example.com", agent["slug"])
        assert run["status"] == "interrupted", run
        judge.update(fields={"response": "yes"}, answer="yes")
        back = lost(monkeypatch, api)
        await resume(api, user, run)
        back()
        flow = await flow_of(api, run)
        assert (flow.status, flow.reason) == ("held", "outcome_unknown")
        [entry] = await entries(api, flow)
        await api.c.flows.settle(
            OPERATOR, flow.id, entry.id.removeprefix("flow:"), "succeeded", "checked", {"reference": "R-7"}
        )
        done = await go_on(api, user, flow)
        assert done["status"] == "succeeded" and "Sent: R-7" in done["output"], done
