"""docs/database.md describes the schema, and every column of it."""

from __future__ import annotations

import importlib.util
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
PAGE = (ROOT / "docs/database.md").read_text(encoding="utf-8")
FILES = {
    "jobs": "queue/sqlite.py",
    "events": "eventbus/sqlite.py",
    "hits": "cache/rate_limit.py",
    "objects": "storage/sqlite.py",
    "chunks": "vector/sqlite.py",
}


def described(text: str = PAGE) -> dict[str, list[str]]:
    """The columns of every table on the page."""
    parts = re.split(r"^#### (\w+)$", text, flags=re.MULTILINE)
    return {
        name: re.findall(r"^\| `(\w+)` \|", re.split(r"^#{2,3} ", part, flags=re.MULTILINE)[0], re.MULTILINE)
        for name, part in zip(parts[1::2], parts[2::2], strict=True)
    }


def test_the_page_follows_the_schema() -> None:
    done = subprocess.run(
        [sys.executable, ROOT / "docs/database.py", "--check"], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr


def test_a_column_without_a_meaning_is_noticed(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = importlib.util.spec_from_file_location("database_docs", ROOT / "docs/database.py")
    assert spec and spec.loader
    page = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(page)
    assert page.missing() == []
    del page.ABOUT["Agents"]["agents"][1]["slug"]
    page.ABOUT["Agents"]["agents"][1]["colour"] = "gone"
    assert page.missing() == ["agents.colour", "agents.slug"]


@pytest.mark.parametrize("name", FILES)
def test_files_of_sqlite(name: str) -> None:
    source = (ROOT / "src/wallet_assistant/adapters" / FILES[name]).read_text(encoding="utf-8")
    made = re.search(rf"CREATE TABLE IF NOT EXISTS {name} \(.*?\)(?=;|\"|\n\"\"\")", source, re.DOTALL)
    assert made
    with sqlite3.connect(":memory:") as db:
        db.execute(made[0])
        assert described()[name] == [x[1] for x in db.execute(f"PRAGMA table_info({name})")]
