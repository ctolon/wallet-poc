"""The documents say what the code does, and their links lead somewhere."""

from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

import pytest

from wallet_assistant.adapters.registry import ADAPTERS
from wallet_assistant.agent_runtime.config import AgentConfig

ROOT = Path(__file__).parents[2]
FILES = [ROOT / "README.md", *sorted((ROOT / "docs").rglob("*.md"))]
# Written by `make init`, or meant as an example.
LATER = ("deploy/secrets/",)


def without_code(text: str) -> str:
    return re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)


def anchors(file: Path) -> set[str]:
    heads = re.findall(r"^#+ (.+)$", without_code(file.read_text(encoding="utf-8")), re.MULTILINE)
    return {re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in heads}


def test_the_tables_follow_the_code() -> None:
    done = subprocess.run(
        [sys.executable, ROOT / "docs/tables.py", "--check"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


@pytest.mark.parametrize("file", FILES, ids=lambda f: str(f.relative_to(ROOT)))
def test_links_and_paths_exist(file: Path) -> None:
    text = without_code(file.read_text(encoding="utf-8"))
    for link in re.findall(r"\]\(([^)\s]+)\)", text):
        if re.match(r"\w+:", link):
            continue
        path, _, anchor = link.partition("#")
        target = (file.parent / path).resolve() if path else file
        assert target.exists(), f"{file.name}: {link}"
        assert not anchor or anchor in anchors(target), f"{file.name}: {link}"
    for path in re.findall(r"`((?:src|deploy|kubernetes|tests|docs|integrations|web)/[\w./-]+)`", text):
        assert path.startswith(LATER) or (ROOT / path).exists(), f"{file.name}: {path}"


def test_every_adapter_and_agent_field_is_explained() -> None:
    adapters = (ROOT / "docs/adapters.md").read_text(encoding="utf-8")
    missing = {n for names in ADAPTERS.values() for n in names if f"`{n}`" not in adapters}
    agents = (ROOT / "docs/agents.md").read_text(encoding="utf-8")
    missing |= {n for n in AgentConfig.model_fields if f"`{n}`" not in agents}
    assert not missing
