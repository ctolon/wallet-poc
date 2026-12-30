"""Prompts from the MLflow Prompt Registry. The server is replaced; the client is the real one up to its `load_prompt`."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("mlflow")

from tests.conftest import running
from wallet_assistant.adapters.mlflow_prompts import MlflowPrompts
from wallet_assistant.config.settings import MlflowSettings


class Registry:
    def __init__(self) -> None:
        self.template: Any = "Be brief."
        self.version, self.down = 1, False

    def load_prompt(self, uri: str, cache_ttl_seconds: float) -> Any:
        assert cache_ttl_seconds == 0 and uri == "prompts:/house-style@production"
        if self.down:
            raise ConnectionError("no answer")
        return SimpleNamespace(name="house-style", version=self.version, template=self.template)


@pytest.fixture
def registry(monkeypatch: pytest.MonkeyPatch) -> Registry:
    fake = Registry()
    monkeypatch.setattr("mlflow.MlflowClient", lambda **_: fake)
    return fake


async def test_the_last_ones_stay_while_mlflow_is_away(registry: Registry) -> None:
    prompts = MlflowPrompts(
        MlflowSettings(prompts={"style": "house-style@production"}, refresh_seconds=0.001)
    )
    registry.down = True
    with pytest.raises(RuntimeError, match="no answer"):
        await prompts.load()
    registry.down = False
    assert await prompts.load() == {"style": "Be brief."}
    registry.down = True
    assert await prompts.load() == {"style": "Be brief."}
    registry.down, registry.template = False, [{"role": "system", "content": "x"}]
    assert await prompts.load() == {"style": "Be brief."}


async def test_a_moved_alias_changes_the_prompt(registry: Registry, make_settings: Any, user: str) -> None:
    settings = make_settings(
        features={"mlflow": True},
        mlflow={"prompts": {"style": "house-style@production"}, "refresh_seconds": 0.001},
        live_config={"refresh_seconds": 3600},
    )
    async with running(settings) as api:
        config = {"system_prompt": "Help. {% include 'style' %}"}
        made = await api.http.post(
            "/v1/agents", headers=api.admin, json={"slug": "styled", "name": "s", "config": config}
        )
        assert made.status_code == 201, made.text
        assert (await api.ask(api.as_(user), "hi", agent="styled"))["output"] == "Echo: hi"
        registry.template, registry.version = "Be long.", 2
        assert await api.c.live.refresh()
        assert api.c.runtime.settings.agents.snippets == {"style": "Be long."}
        assert api.c.prompts.versions == {"style": "house-style version 2"}
        registry.template, registry.version = "{{ nobody_knows }}", 3  # an invalid prompt changes nothing
        with pytest.raises(Exception, match="nobody_knows"):
            await api.c.live.refresh()
        assert api.c.runtime.settings.agents.snippets == {"style": "Be long."}
        await api.http.delete(f"/v1/agents/{made.json()['id']}", headers=api.admin)
