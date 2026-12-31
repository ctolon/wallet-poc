"""Shared fixtures.

Services come from testcontainers. Set TEST_POSTGRES_URL, TEST_REDIS_URL or TEST_NATS_URL to use running ones.
Every pytest-xdist worker gets its own database, so test files can run in parallel.
"""

from __future__ import annotations

import asyncio
import base64
import os
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import Any

import httpx
import psycopg
import pytest

from wallet_assistant.config import Settings
from wallet_assistant.domain.models import new_id

EMAIL = "ada@example.com"
IBAN = "TR330006100519786457841326"
KEY = base64.b64encode(b"k" * 32).decode()


@pytest.fixture(scope="session")
def postgres_server() -> Any:
    if url := os.environ.get("TEST_POSTGRES_URL"):
        yield url
        return
    from testcontainers.postgres import PostgresContainer

    # Nothing here has to survive a crash, and waiting for a busy disk makes tests run out of time.
    c = PostgresContainer("pgvector/pgvector:pg18", driver=None).with_env("POSTGRES_INITDB_ARGS", "--no-sync")
    with c.with_command("-c max_connections=300 -c fsync=off"):
        yield c.get_connection_url()


@pytest.fixture(scope="session")
def redis_url() -> Any:
    if url := os.environ.get("TEST_REDIS_URL"):
        yield url
        return
    from testcontainers.redis import RedisContainer

    with RedisContainer("redis:8-alpine") as c:
        yield f"redis://{c.get_container_host_ip()}:{c.get_exposed_port(6379)}/0"


@pytest.fixture(scope="session")
def nats_url() -> Any:
    if url := os.environ.get("TEST_NATS_URL"):
        yield url
        return
    from testcontainers.core.container import DockerContainer
    from testcontainers.core.wait_strategies import LogMessageWaitStrategy

    container = DockerContainer("nats:2-alpine").with_command("-js").with_exposed_ports(4222)
    with container.waiting_for(LogMessageWaitStrategy("Server is ready")) as c:
        yield f"nats://{c.get_container_host_ip()}:{c.get_exposed_port(4222)}"


@pytest.fixture(scope="session")
async def database_url(request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory) -> Any:
    if os.environ.get("TEST_SQLITE"):  # the same tests with the other database
        from wallet_assistant.cli import migrate

        url = f"sqlite:///{tmp_path_factory.mktemp('db')}/test.db"
        await migrate(url)
        yield url
        return
    postgres_server: str = request.getfixturevalue("postgres_server")
    from alembic import command
    from alembic.config import Config

    name = f"t_{new_id().replace('-', '')}"
    with psycopg.connect(postgres_server, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    url = f"{postgres_server.rsplit('/', 1)[0]}/{name}"
    config = Config()
    config.set_main_option("script_location", "src/wallet_assistant/migrations")
    config.attributes["url"] = url
    await asyncio.to_thread(command.upgrade, config, "head")
    from wallet_assistant.adapters.persistence.flow_checkpoints import make_flow_tables

    await make_flow_tables(Settings(_env_file=None, database={"url": url}))  # type: ignore[call-arg]
    yield url
    with psycopg.connect(postgres_server, autocommit=True) as c:
        c.execute(f"DROP DATABASE {name} WITH (FORCE)")


@pytest.fixture(scope="session")
def make_settings(database_url: str, tmp_path_factory: pytest.TempPathFactory) -> Any:
    in_files: dict[str, Any] = {}
    sqlite = bool(os.environ.get("TEST_SQLITE"))
    if sqlite:  # and everything else that can be in a SQLite file
        root = tmp_path_factory.mktemp("sqlite")
        in_files["vector"] = {"backend": "sqlite", "path": str(root)}
        in_files["storage"] = {"backend": "sqlite", "path": str(root)}
    if os.environ.get("TEST_FILES"):  # the same tests with everything in folders that can be
        root = tmp_path_factory.mktemp("state")
        in_files["persistence"] = {
            "checkpoints": "filesystem",
            "agent_files": "filesystem",
            "path": str(root),
        }
        in_files["vector"] = {"backend": "filesystem", "path": str(root / "vectors")}
        in_files["storage"] = {"backend": "filesystem", "path": str(root / "files")}

    def make(**overrides: Any) -> Settings:
        base: dict[str, Any] = {
            "environment": "test",
            "database": {"url": database_url, "pool_size": 5},
            "auth": {"api_key_pepper": "pepper"},
            "security": {"encryption_key": KEY},
            "features": {"rate_limit": False},
            "rate_limit": {"backend": "memory"},
            "queue": {"backend": "memory"},
            "eventbus": {"backend": "memory"},
            "vector": {"backend": "memory"},
            "storage": {"backend": "memory"},
            # The scripted model marked as external, so masking is active as with a cloud provider.
            "llm": {"models": {"default": {"provider": "fake", "model": "scripted", "external": True}}},
            "runs": {"poll_seconds": 0.05, "lease_seconds": 5},
            "telemetry": {"metrics_port": 0, "banner": False},
            **in_files,
        }
        if sqlite:  # each application has a queue of its own, as with those in memory
            own = str(tmp_path_factory.mktemp("own"))
            base |= {name: {"backend": "sqlite", "path": own} for name in ("queue", "eventbus", "rate_limit")}
        if address := os.environ.get(
            "TEST_WORKFLOWS"
        ):  # the same tests with every agent inside a Temporal workflow
            topic = f"t-{new_id()}"
            base["queue"] = {
                "backend": "temporal",
                "url": address,
                "topic": topic,
                "temporal_mode": "workflow",
            }
            base["flows"] = {"experimental_temporal_workflow": True}
        for key, value in overrides.items():
            base[key] = {**base.get(key, {}), **value} if isinstance(value, dict) else value
        return Settings(_env_file=None, **base)  # type: ignore[call-arg]

    return make


postgres_only = pytest.mark.skipif(bool(os.environ.get("TEST_SQLITE")), reason="looks into PostgreSQL itself")


not_in_workflows = pytest.mark.skipif(
    bool(os.environ.get("TEST_WORKFLOWS")),
    reason="works differently there, see tests/contract/test_workflows.py",
)


@asynccontextmanager
async def steps_engine(c: Any) -> Any:
    """The database with the steps of the agents; SQLite has a file of its own for them."""
    from wallet_assistant.adapters.persistence.dialect import beside, make_engine

    engine = make_engine(beside(c.settings.database.url.get_secret_value()), 1)
    yield engine
    await engine.dispose()


class Client:
    """The running application with an in-process worker."""

    def __init__(self, app: Any, http: httpx.AsyncClient, admin_key: str, act_key: str) -> None:
        self.app, self.c, self.http = app, app.state.container, http
        self.admin = {"X-API-Key": admin_key}
        self._act = act_key

    def as_(self, user: str) -> dict[str, str]:
        return {"X-API-Key": self._act, "X-User-Id": user}

    async def until(
        self, headers: dict[str, str], run_id: str, *statuses: str, seconds: float = 15
    ) -> dict[str, Any]:
        async with asyncio.timeout(seconds):
            while True:
                run = (await self.http.get(f"/v1/runs/{run_id}", headers=headers)).json()
                if run["status"] in statuses:
                    return run
                await asyncio.sleep(0.03)

    @staticmethod
    async def eventually(condition: Any, seconds: float = 10) -> None:
        async with asyncio.timeout(seconds):
            while not condition():
                await asyncio.sleep(0.03)

    async def ask(
        self, headers: dict[str, str], text: str, agent: str = "assistant", **body: Any
    ) -> dict[str, Any]:
        r = await self.http.post(f"/v1/agents/{agent}/invoke", headers=headers, json={"input": text, **body})
        assert r.status_code == 200, r.text
        return r.json()


class _Working:
    """The worker of one application."""

    def __init__(self, container: Any) -> None:
        self._container, self._stop, self._task = container, asyncio.Event(), None

    def go_on(self) -> None:
        from wallet_assistant.worker.main import Worker

        if self._task:
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(Worker(self._container).run(self._stop))

    async def pause(self) -> None:
        self._stop.set()
        if self._task:
            await self._task
        self._task = None

    async def take_over(self) -> None:
        if _working[-1] is not self:
            await _working[-1].pause()
            _working.remove(self)
            _working.append(self)
            self.go_on()


class _Asked(httpx.ASGITransport):
    """Lets the application work that is asked, where several are open."""

    def __init__(self, works: _Working | None, **options: Any) -> None:
        super().__init__(**options)
        self._works = works

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self._works:
            await self._works.take_over()
        return await super().handle_async_request(request)


_working: list[_Working] = []


@asynccontextmanager
async def running(settings: Settings, worker: bool = True) -> Any:
    from wallet_assistant.api.main import create_app
    from wallet_assistant.cli import SEED_AGENT, available
    from wallet_assistant.domain.errors import Conflict
    from wallet_assistant.domain.models import Principal

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        c = app.state.container
        if os.environ.get("TEST_STEPS"):  # the same tests with every run given back after each step
            c.runs.use(replace(c.runs._policy, step_by_step=True))
        root = Principal("test", "test", frozenset({"admin"}))
        seed = available(SEED_AGENT, {t["name"] for t in c.runtime.tools()})
        try:
            await c.agents.create(root, "assistant", "Assistant", "", seed)
        except Conflict:  # an application with other features may have made it
            _, stored = await c.agents.get("assistant")
            if stored != c.runtime.validate(seed):
                await c.agents.patch(
                    root, "assistant", name=None, description=None, config=seed, expected_version=None
                )
        _, admin = await c.api_keys.create("test", "admin", ["admin"])
        _, act = await c.api_keys.create("test", "channel", ["chat", "act_as"])
        in_workflows = bool(os.environ.get("TEST_WORKFLOWS"))  # there, only workers run agents
        if (
            in_workflows and _working
        ):  # and two with queues of their own would take jobs from the database for each other
            await _working[-1].pause()
        works = _Working(c)
        if worker or in_workflows:
            if in_workflows and _working:
                await _working[-1].pause()  # one worker for each queue in a process
            works.go_on()
            _working.append(works)
        transport = _Asked(works if in_workflows else None, app=app, raise_app_exceptions=False)
        try:
            async with httpx.AsyncClient(transport=transport, base_url="http://test", timeout=30) as http:
                yield Client(app, http, admin, act)
        finally:
            if works in _working:
                _working.remove(works)
                await works.pause()
            if in_workflows and _working:
                _working[-1].go_on()


@pytest.fixture(scope="module")
async def api(make_settings: Any) -> Any:
    async with running(make_settings()) as client:
        yield client


@pytest.fixture
def user() -> str:
    # Without digits: an id that looks like the number of a card would be masked before it reaches the model.
    return "user-" + new_id().translate(str.maketrans("0123456789", "ghijklmnop"))


def sse(text: str) -> list[tuple[str, dict[str, Any], str]]:
    import json

    out = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        fields = dict(
            line.split(": ", 1) for line in block.split("\n") if ": " in line and not line.startswith(":")
        )
        if "data" in fields:
            data = fields["data"]
            out.append(
                (
                    fields.get("event", ""),
                    json.loads(data) if data != "[DONE]" else {"done": True},
                    fields.get("id", ""),
                )
            )
    return out
