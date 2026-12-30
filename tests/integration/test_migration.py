from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any

import psycopg
import pytest
import sqlalchemy as sa

from wallet_assistant import cli
from wallet_assistant.adapters.persistence.dialect import Moment
from wallet_assistant.adapters.persistence.tables import metadata
from wallet_assistant.domain.models import new_id


async def test_new_pods_wait_for_the_schema(
    postgres_server: str,
    make_settings: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    name = f"t_{new_id().replace('-', '')}"
    url = f"{postgres_server.rsplit('/', 1)[0]}/{name}"
    monkeypatch.setattr(cli, "get_settings", lambda: make_settings(database={"url": url}))

    with pytest.raises(SystemExit, match="gave up"):  # no database yet
        await cli.wait(0)
    with psycopg.connect(postgres_server, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    with pytest.raises(SystemExit, match="alembic_version"):  # no schema
        await cli.wait(0)
    await cli.migrate()
    await cli.migrate()  # every deployment repeats it
    await cli.wait(0)
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("UPDATE alembic_version SET version_num = '9999'")  # a newer version was here
        await cli.wait(0)
    with psycopg.connect(postgres_server, autocommit=True) as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


async def test_the_migrations_make_the_tables_of_the_code(
    postgres_server: str, make_settings: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A new migration holds what is new, and nothing that an earlier one forgot."""
    name = f"t_{new_id().replace('-', '')}"
    url = f"{postgres_server.rsplit('/', 1)[0]}/{name}"
    shutil.copytree(Path(cli.__file__).parent / "migrations", tmp_path / "migrations")
    table = sa.Table(
        "just_added",
        metadata,
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("at", Moment(), nullable=False),
    )
    try:
        with psycopg.connect(postgres_server, autocommit=True) as c:
            c.execute(f"CREATE DATABASE {name}")
        monkeypatch.setattr(cli, "get_settings", lambda: make_settings(database={"url": url}))
        monkeypatch.setattr(cli, "__file__", str(tmp_path / "cli.py"))
        await cli.migrate()
        await cli.new_migration("just added")
        (new,) = (tmp_path / "migrations/versions").glob("*_just_added.py")
        text = new.read_text()
        assert re.findall(r"op\.(\w+)", text) == ["create_table", "f", "drop_table"], text
        assert "sa.DateTime(timezone=True)" in text and "wallet_assistant" not in text
        await cli.migrate()
        await cli.wait(0)
    finally:
        metadata.remove(table)
        with psycopg.connect(postgres_server, autocommit=True) as c:
            c.execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
