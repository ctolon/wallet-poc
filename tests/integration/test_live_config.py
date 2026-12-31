"""Settings and skills that change while the application runs."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from tests.conftest import Client, running
from tests.integration.test_api import make_agent
from wallet_assistant.adapters.live_store import FolderLiveStore, MemoryLiveStore
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.errors import Conflict, ValidationFailed
from wallet_assistant.domain.models import LiveVersion
from wallet_assistant.live import combined, merged

URL = "/v1/admin/config"


@pytest.fixture(params=["database", "filesystem"])
async def live(request: pytest.FixtureRequest, make_settings: Any, tmp_path: Path) -> Any:
    """Settings for processes that share one store."""
    settings = make_settings(
        features={"live_config": True},
        live_config={
            "backend": request.param,
            "path": str(tmp_path / "live"),
            "refresh_seconds": 3600,
            "sections": ["agents", "guardrails", "quota", "rate_limit", "hitl", "llm"],
        },
    )
    yield settings
    off = settings.features.model_copy(update={"live_config": False})
    async with (
        running(settings.model_copy(update={"features": off}), worker=False) as api,
        api.c.uow() as uow,
    ):
        await uow.live_config.delete(version=list(range(1, 50)))
        await uow.commit()


async def change(api: Client, patch: dict[str, Any], status: int = 200, **headers: str) -> dict[str, Any]:
    r = await api.http.patch(URL, headers={**api.admin, **headers}, json=patch)
    assert r.status_code == status, r.text
    return r.json()


def test_merge_patch() -> None:
    assert merged({"a": {"b": 1, "c": 2}, "d": 3}, {"a": {"b": None, "e": 4}, "d": [5]}) == {
        "a": {"c": 2, "e": 4},
        "d": [5],
    }


@pytest.mark.parametrize("kind", ["memory", "filesystem"])
async def test_a_store_keeps_every_version(kind: str, tmp_path: Path) -> None:
    store = MemoryLiveStore() if kind == "memory" else FolderLiveStore(str(tmp_path))
    assert await store.newest() == {} and await store.read("skill:a/../b") is None
    for number in range(1, 12):
        await store.add(LiveVersion("skill:a/../b", number, {"n": number}, "me"))
    with pytest.raises(Conflict):
        await store.add(LiveVersion("skill:a/../b", 11, {}, "somebody else"))
    newest, third = await store.read("skill:a/../b"), await store.read("skill:a/../b", 3)
    assert newest and third and (newest.version, third.value) == (11, {"n": 3})
    assert [x.version for x in await store.history("skill:a/../b", 2)] == [11, 10]
    assert await store.newest() == {"skill:a/../b": 11}


@pytest.mark.parametrize(
    ("patch", "said"),
    [
        ({"agents": {"ground_rule": "x"}}, "agents.ground_rule"),
        ({"agents": {"keep_messages": 0}}, "not valid"),
        ({"rate_limit": {"backend": "redis"}}, "needs a restart"),
        ({"knowledge": {"encrypt_passages": True}}, "needs a restart"),
        ({"agents": {"recall_embedded": 900}}, "needs a restart"),
        ({"llm": {"models": {"default": {"api_key": "sk-123"}}}}, "env:NAME"),
    ],
)
def test_what_does_not_fit_is_refused(make_settings: Any, patch: dict[str, Any], said: str) -> None:
    base: Settings = make_settings()
    with pytest.raises(ValidationFailed, match=said):
        combined(base, patch, {})


async def test_a_change_reaches_every_process_and_survives_a_restart(live: Settings, user: str) -> None:
    async with running(live) as api, running(live, worker=False) as second:
        view = await change(api, {"agents": {"snippets": {"tone": "warmly"}, "max_memories": 7}})
        assert view["version"] == 1 and view["in_use"]["agents"]["max_memories"] == 7
        # The snippet can be used at once here, and in the other process as soon as it has looked.
        prompt = {"system_prompt": "Speak {% include 'tone' %}."}
        bad = await second.http.post(
            "/v1/agents", headers=second.admin, json={"slug": "warm", "name": "w", "config": prompt}
        )
        assert bad.status_code == 422
        r = await second.http.post(f"{URL}/reload", headers=second.admin)
        assert r.json() == {"changed": True, "version": 1}
        made = await second.http.post(
            "/v1/agents", headers=second.admin, json={"slug": "warm", "name": "w", "config": prompt}
        )
        assert made.status_code == 201, made.text
        assert (await second.ask(second.as_(user), "hi", agent="warm"))["output"] == "Echo: hi"
        # Now an agent needs it, so it cannot go away.
        assert "warm" in (await change(api, {"agents": {"snippets": {"tone": None}}}, 422))["detail"]
    async with running(live) as api:
        assert api.c.runtime.settings.agents.max_memories == 7
        await api.http.delete(f"/v1/agents/{made.json()['id']}", headers=api.admin)


async def test_versions(live: Settings, user: str) -> None:
    async with running(live) as api:
        await change(api, {"quota": {"tokens_per_day": 1}}, **{"If-Match": '"0"'})
        await change(api, {"quota": {"tokens_per_day": 5}}, 412, **{"If-Match": '"0"'})
        await api.ask(api.as_(user), "first")
        r = await api.http.post(
            "/v1/agents/assistant/invoke", headers=api.as_(user), json={"input": "second"}
        )
        assert r.status_code == 429  # the limit counts without a restart
        r = await api.http.post(f"{URL}/rollback", headers=api.admin, json={"version": 0})
        assert r.json()["version"] == 2 and r.json()["changes"] == {}
        await api.ask(api.as_(user), "second")
        data = (await api.http.get(f"{URL}/history", headers=api.admin)).json()["data"]
        assert [x["version"] for x in data] == [2, 1] and data[1]["value"] == {"quota": {"tokens_per_day": 1}}
        assert (await api.http.get(URL, headers=api.as_(user))).status_code == 403
        assert (await change(api, {"database": {"url": "x"}}, 422))["available"]
        logs = (await api.http.get("/v1/admin/audit-logs", headers=api.admin)).json()["data"]
        assert {"config.changed", "config.rolled_back"} <= {x["action"] for x in logs}


async def test_a_run_under_way_keeps_its_rules(live: Settings, user: str) -> None:
    """The call waits for a yes. After that asking is switched off: this one still waits, the next one does not."""
    async with running(live) as api:
        h, text = api.as_(user), 'send a message to ada@example.com saying "hi"'
        waiting = await api.ask(h, text)
        assert waiting["status"] == "interrupted", waiting
        await change(api, {"hitl": {"policy": "none"}})
        assert (await api.http.get(f"/v1/runs/{waiting['id']}", headers=h)).json()["status"] == "interrupted"
        assert (await api.ask(h, text))["status"] == "succeeded"


async def test_the_configuration_files_are_read_again(
    live: Settings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "config.json"
    file.write_text(json.dumps({"agents": {"max_memories": 5}}))
    monkeypatch.setenv("AGENTBURST_CONFIG", str(file))
    async with running(live, worker=False) as api:
        await change(api, {"agents": {"recall_runs": 9}})
        file.write_text(json.dumps({"agents": {"max_memories": 66}}))
        assert await api.c.live.refresh()
        now = api.c.runtime.settings.agents
        assert (now.max_memories, now.recall_runs) == (66, 9)
        file.write_text(json.dumps({"agents": {"max_memories": 0}}))
        with pytest.raises(ValueError, match="max_memories"):
            await api.c.live.refresh()
        assert api.c.runtime.settings.agents.max_memories == 66


async def test_two_changes_at_once_leave_no_gap(live: Settings) -> None:
    async with running(live, worker=False) as api:
        await asyncio.gather(*(change(api, {"agents": {"variables": {f"v{i}": i}}}) for i in range(5)))
        assert api.c.live.version == 5 and set(api.c.runtime.settings.agents.variables) == {
            f"v{i}" for i in range(5)
        }


async def test_skills(live: Settings, user: str) -> None:
    skill = {
        "files": {"SKILL.md": "---\nname: haiku\ndescription: Use it for poems.\n---\n\nFive, seven, five.\n"}
    }
    async with running(live) as api:
        url = "/v1/admin/skills"
        assert (await api.http.put(f"{url}/other", headers=api.admin, json=skill)).status_code == 422
        assert (
            await api.http.put(
                f"{url}/example-report",
                headers=api.admin,
                json={"files": {"SKILL.md": skill["files"]["SKILL.md"].replace("haiku", "example-report")}},
            )
        ).status_code == 409
        r = await api.http.put(f"{url}/haiku", headers=api.admin, json=skill)
        assert r.status_code == 200 and r.json()["version"] == 1, r.text
        assert {"name": "haiku", "version": 1} in (await api.http.get(url, headers=api.admin)).json()["data"]
        made = await api.http.post(
            "/v1/agents",
            headers=api.admin,
            json={"slug": "poet", "name": "p", "config": {"system_prompt": "x", "skills": ["haiku"]}},
        )
        assert made.status_code == 201, made.text
        assert (await api.ask(api.as_(user), "hi", agent="poet"))["output"] == "Echo: hi"
        assert (await api.http.delete(f"{url}/haiku", headers=api.admin)).status_code == 409
        async with running(live, worker=False) as second:
            assert "haiku" in second.c.skills.names
        await api.http.delete(f"/v1/agents/{made.json()['id']}", headers=api.admin)
        assert (await api.http.delete(f"{url}/haiku", headers=api.admin)).status_code == 204
        assert "haiku" not in api.c.skills.names
        assert (await api.http.get(f"{url}/haiku", headers=api.admin)).status_code == 404


async def test_off_by_default(api: Client) -> None:
    assert (await api.http.get(URL, headers=api.admin)).status_code == 404


def test_memory_is_refused_across_processes(make_settings: Any) -> None:
    with pytest.raises(ValueError, match="outside the process"):
        make_settings(
            features={"live_config": True}, live_config={"backend": "memory"}, server={"processes": 2}
        )


async def test_an_administrator_decides_about_proposed_skills(live: Settings, user: str) -> None:
    settings = live.model_copy(
        update={"features": live.features.model_copy(update={"skill_proposals": True})}
    )
    async with running(settings, worker=False) as api:
        agent, h = await make_agent(api, tools=["propose_skill"]), api.as_(user)
        wish = {
            "name": "refund-steps",
            "description": "When a refund is asked for",
            "instructions": "1. Look up the order.",
        }
        said = await api.ask(h, "use propose_skill " + json.dumps(wish), agent["slug"])
        assert "administrator" in said["output"], said
        url = "/v1/admin/skill-proposals"
        assert (await api.http.get(url, headers=h)).status_code == 403
        [found] = (await api.http.get(url, headers=api.admin, params={"status": "pending"})).json()["data"]
        assert "Look up the order" in found["text"]
        assert (await api.http.post(f"{url}/{found['id']}/approve", headers=api.admin)).status_code == 200
        assert (await api.http.post(f"{url}/{found['id']}/reject", headers=api.admin)).status_code == 409
        config = (await api.http.get(f"/v1/agents/{agent['id']}", headers=api.admin)).json()["config"]
        assert config["skills"] == ["refund-steps"]
        assert (await api.ask(h, "hello", agent["slug"]))["status"] == "succeeded"
        logs = (await api.http.get("/v1/admin/audit-logs", headers=api.admin)).json()["data"]
        assert {"skill.proposed", "skill.approved"} <= {x["action"] for x in logs}
        await api.http.delete(f"/v1/agents/{agent['id']}", headers=api.admin)
        await api.http.delete("/v1/admin/skills/refund-steps", headers=api.admin)
