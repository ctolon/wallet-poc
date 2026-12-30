"""The profiles that can be put under the settings."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import BaseModel

from wallet_assistant.config import settings as module
from wallet_assistant.config.settings import Settings

FOLDER = Path(module.__file__).with_name("profiles")
NAMES = sorted(x.stem for x in FOLDER.glob("*.yaml"))


def _same(given: dict[str, Any], found: BaseModel) -> None:
    for key, value in given.items():
        assert key in type(found).model_fields, key  # an unknown name would be ignored
        now = getattr(found, key)
        if isinstance(now, BaseModel):
            _same(value, now)
        else:
            assert now == value, key


@pytest.mark.parametrize("name", NAMES)
def test_every_setting_of_a_profile_counts(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTBURST_PROFILES", name)
    _same(yaml.safe_load((FOLDER / f"{name}.yaml").read_text()), Settings(_env_file=None))  # type: ignore[call-arg]


def test_the_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text("runs: { worker_concurrency: 7 }")
    monkeypatch.setenv("AGENTBURST_CONFIG", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("AGENTBURST_PROFILES", ", ".join(NAMES))
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert (s.runs.worker_concurrency, s.runs.max_input_chars, s.audit.chains) == (7, 8000, 16)
    monkeypatch.setenv("AGENTBURST_PROFILES", "private,busy,none")
    with pytest.raises(RuntimeError, match="no 'none'; there are: busy, frugal, private, strict"):
        Settings(_env_file=None)  # type: ignore[call-arg]
