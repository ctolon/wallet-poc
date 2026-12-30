"""The agent asks the user a question and goes on with the answer. Also: repeated calls are stopped."""

from __future__ import annotations

from typing import Any

import pytest

from tests.conftest import EMAIL, Client, running
from tests.integration.test_api import make_agent
from wallet_assistant.adapters.llm.fake import ScriptedChatModel


async def ask(api: Client, user: str, **config: Any) -> dict[str, Any]:
    agent = await make_agent(api, **{"tools": ["ask_user"], **config})
    return await api.ask(api.as_(user), "ask me something", agent["slug"])


async def answer(api: Client, user: str, run: dict[str, Any], **decision: Any) -> Any:
    decisions = [{"approval_id": a["id"], **decision} for a in run["approvals"]]
    return await api.http.post(
        f"/v1/runs/{run['id']}/resume", headers=api.as_(user), json={"decisions": decisions, "mode": "wait"}
    )


async def test_the_answer_reaches_the_model(api: Client, user: str) -> None:
    run = await ask(api, user)
    assert run["status"] == "interrupted"
    [question] = run["approvals"]
    assert (question["tool"], question["allowed_decisions"]) == ("ask_user", ["answer", "reject"])
    assert question["args"] == {"question": "Which colour?", "options": ["red", "blue"]}
    for bad in ({"type": "approve"}, {"type": "answer"}, {"type": "answer", "message": "  "}):
        assert (await answer(api, user, run, **bad)).status_code == 422
    done = (await answer(api, user, run, type="answer", message=f"green, write to {EMAIL}")).json()
    assert done["status"] == "succeeded" and done["output"] == f"green, write to {EMAIL}"
    sent = str(ScriptedChatModel.seen[-1])
    assert "green" in sent and EMAIL not in sent  # an answer is masked like everything else


async def test_a_question_can_be_skipped(api: Client, user: str) -> None:
    done = (await answer(api, user, await ask(api, user), type="reject")).json()
    assert done["status"] == "succeeded" and "did not want to answer" in done["output"]


async def test_questions_do_not_depend_on_approvals(make_settings: Any, user: str) -> None:
    async with running(make_settings(features={"hitl": False})) as api:
        run = await ask(api, user)
        assert run["status"] == "interrupted"
        assert (await answer(api, user, run, type="answer", message="blue")).json()["output"] == "blue"


async def test_a_one_off_question_cannot_ask_back(api: Client, user: str) -> None:
    agent = await make_agent(api, tools=["ask_user", "hello_world"])
    ScriptedChatModel.offered.clear()
    body = {"model": agent["slug"], "messages": [{"role": "user", "content": "ask me something"}]}
    r = await api.http.post("/v1/chat/completions", headers=api.as_(user), json=body)
    assert r.status_code == 200 and "ask_user" not in ScriptedChatModel.offered[-1]


async def test_coding_tools_can_use_an_agent_as_a_model(make_settings: Any, user: str) -> None:
    function = {
        "type": "function",
        "function": {"name": "bash", "parameters": {"type": "object", "properties": {}}},
    }
    messages = [{"role": "system", "content": "You have bash."}, {"role": "user", "content": "hello"}]
    async with running(make_settings(api={"ignore_client_tools": True})) as api:
        body = {"model": "assistant", "messages": messages, "tools": [function]}
        r = await api.http.post("/v1/chat/completions", headers=api.as_(user), json=body)
        assert r.json()["choices"][0]["message"]["content"] == "Echo: hello"
        assert "bash" not in str(ScriptedChatModel.seen[-1]) and "bash" not in ScriptedChatModel.offered[-1]


@pytest.mark.parametrize("limit", [2, 4])
async def test_the_same_call_is_not_repeated_for_ever(api: Client, user: str, limit: int) -> None:
    agent = await make_agent(api, tools=["hello_world"], max_same_calls=limit)
    ScriptedChatModel.seen.clear()
    run = await api.ask(api.as_(user), "repeat the call", agent["slug"])
    assert run["status"] == "succeeded" and "Change your approach" in run["output"]
    assert run["usage"]["model_calls"] == limit + 2  # the calls, the refused one and the answer
    again = await api.ask(api.as_(user), "repeat the call", agent["slug"], thread_id=run["thread_id"])
    assert again["usage"]["model_calls"] == limit + 2  # a new question starts from zero
