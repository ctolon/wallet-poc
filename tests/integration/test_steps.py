"""Runs that are given back after every step, as `queue.temporal_mode: steps` does it. `TEST_STEPS=1` runs every test that way."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from typing import Any

import pytest

from tests.conftest import Client, not_in_workflows, sse
from tests.integration.test_api import make_agent
from tests.integration.test_runs import resume, sent, start_send
from wallet_assistant.adapters.llm.fake import ScriptedChatModel
from wallet_assistant.domain.errors import ValidationFailed
from wallet_assistant.domain.models import RunStatus


@pytest.fixture
def one_at_a_time(api: Client) -> Iterator[None]:
    before = api.c.runs._policy
    api.c.runs.use(replace(before, step_by_step=True))
    yield
    api.c.runs.use(before)


async def said(api: Client, user: str, question: str, **config: Any) -> tuple[Any, ...]:
    agent = await make_agent(api, tools=["hello_world"], **config)
    ScriptedChatModel.seen.clear()
    run = await api.ask(api.as_(user), question, agent["slug"])
    kinds = [
        k for k, *_ in sse((await api.http.get(f"/v1/runs/{run['id']}/events", headers=api.as_(user))).text)
    ]
    return (
        run["status"],
        run["output"],
        run["error"],
        run["usage"],
        [k for k in kinds if k != "message.delta"],
    )


@pytest.mark.parametrize(
    "question, limits",
    [
        ("hello world to Ada", {}),
        ("hello world to Ada", {"max_model_calls": 1}),
        ("repeat the call", {"max_tool_calls": 2}),
        ("repeat the call", {"max_model_calls": 3}),
    ],
)
async def test_the_answer_and_its_limits_stay_the_same(
    api: Client, user: str, question: str, limits: dict[str, int], request: Any
) -> None:
    at_once = await said(api, user, question, **limits)
    assert "tool.completed" in at_once[-1]
    request.getfixturevalue("one_at_a_time")
    assert await said(api, user, question, **limits) == at_once


@not_in_workflows
async def test_every_step_is_claimed(
    api: Client, user: str, one_at_a_time: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    runs, after = api.c.runs, []
    release = runs._release

    async def note(run: Any, probe: Any, usage: Any) -> str:
        if run.user_id == user:  # not a run that another test left to the worker
            after.append(probe.next)
        return await release(run, probe, usage)

    monkeypatch.setattr(runs, "_release", note)
    before, run = sent(api, user), await start_send(api, user)
    assert after == ["tools: send_message"]
    assert (await resume(api, user, run)).json()["status"] == "succeeded"
    assert after[1] == "model" and sent(api, user) == before + 1


@not_in_workflows
async def test_a_run_can_be_cancelled_between_two_steps(
    api: Client, user: str, one_at_a_time: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = api.c.runs._release

    async def then_cancel(run: Any, probe: Any, usage: Any) -> str:
        after = await release(run, probe, usage)
        async with api.c.uow() as uow:
            await uow.runs.cas(run.id, {"status": RunStatus.QUEUED}, status=RunStatus.CANCELLED)
            await uow.commit()
        return after

    monkeypatch.setattr(api.c.runs, "_release", then_cancel)
    assert (await api.ask(api.as_(user), "hello world to Ada"))["status"] == "cancelled"


async def test_what_needs_one_process_is_refused(api: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime, s = api.c.runtime, api.c.settings
    queue = s.queue.model_copy(update={"backend": "temporal", "temporal_mode": "steps"})
    monkeypatch.setattr(runtime, "_s", s.model_copy(update={"queue": queue}))
    asked: dict[str, dict[str, Any]] = {
        "watch_every": {"watch_every": 2},
        "remind_every": {"reminders": ["Be brief."], "remind_every": 3},
    }
    for name, fields in asked.items():
        with pytest.raises(ValidationFailed, match=name):
            runtime.validate({"system_prompt": "x", **fields})
