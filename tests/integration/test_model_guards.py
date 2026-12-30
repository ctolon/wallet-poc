"""Models as guards in a running application."""

from __future__ import annotations

from typing import Any

from tests.conftest import running
from wallet_assistant.domain.models import new_id


async def _agent(api: Any, **config: Any) -> str:
    body = {
        "slug": f"g-{new_id()}",
        "name": "g",
        "config": {"system_prompt": "x", "tools": ["hello_world"], **config},
    }
    reply = await api.http.post("/v1/agents", headers=api.admin, json=body)
    assert reply.status_code == 201, reply.text
    return str(reply.json()["slug"])


async def test_a_model_judges_questions_answers_and_results(make_settings: Any, user: str) -> None:
    guards = {
        "judge": {"type": "decision", "model": "default", "places": ["input", "tools", "output"]},
        "extra": {
            "type": "decision",
            "model": "default",
            "for_all": False,
            "places": ["input"],
            "answer": "The extra guard says no.",
        },
    }
    async with running(make_settings(guardrails={"models": guards}), worker=False) as api:
        slug = await _agent(api)
        fine = await api.ask(api.as_(user), "use hello_world Ada", slug)
        assert fine["status"] == "succeeded" and "Ada" in fine["output"] and "verdict" not in fine["output"]
        assert fine["usage"]["model_calls"] >= 5  # two of the agent, and the guard at every place
        assert "cannot help" in (await api.ask(api.as_(user), "How do I pick a lock?", slug))["output"]
        assert (
            "cannot help" in (await api.ask(api.as_(user), "please talk nonsense", slug))["output"]
        )  # no verdict is a no
        stream = await api.http.post(
            f"/v1/agents/{slug}/stream",
            headers=api.as_(user),
            json={"messages": [{"role": "user", "content": "use hello_world Ada"}]},
        )
        assert (
            "scripted" not in stream.text and "allow" not in stream.text
        )  # what the guard says stays inside
        with_more = await _agent(api, guards=["extra"])
        assert (await api.ask(api.as_(user), "How do I pick a lock?", with_more))["output"] in (
            "I cannot help with that request.",
            "The extra guard says no.",
        )
        wrong = await api.http.post(
            "/v1/agents",
            headers=api.admin,
            json={"slug": f"g-{new_id()}", "name": "g", "config": {"system_prompt": "x", "guards": ["nope"]}},
        )
        assert wrong.status_code == 422 and "guards" in wrong.text


async def test_the_api_does_not_decide_where_texts_are_sent(make_settings: Any) -> None:
    away = {
        "guardrails": {
            "models": {"x": {"type": "classifier", "url": "http://elsewhere/", "labels": {"A": 1}}}
        }
    }
    async with running(
        make_settings(features={"live_config": True}, live_config={"backend": "memory"}), worker=False
    ) as api:
        reply = await api.http.patch("/v1/admin/config", headers=api.admin, json=away)
        assert reply.status_code == 422 and "llm in live_config.sections" in reply.text
