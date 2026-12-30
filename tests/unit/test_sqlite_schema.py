"""A SQLite file of an earlier version is refused with a reason."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from wallet_assistant import cli


async def test_an_old_file_is_noticed(tmp_path: Path) -> None:
    file = tmp_path / "app.db"
    await cli.migrate(f"sqlite:///{file}")
    await cli.migrate(f"sqlite:///{file}")  # the same version again
    with sqlite3.connect(file) as db:
        db.execute("ALTER TABLE memories DROP COLUMN kind")
    with pytest.raises(SystemExit, match=r"earlier version and has no memories\.kind"):
        await cli.migrate(f"sqlite:///{file}")
