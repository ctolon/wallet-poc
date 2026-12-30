"""The whole application in one process, without Docker: `make dev`, or `make chat` for the terminal.

PostgreSQL is a real server from a Python package, in a temporary folder; `--sqlite` takes a SQLite file instead. The queue,
live events, vectors and files stay in memory. Everything is gone when the process ends, unless `--data` names a folder
for the database, the documents and the keys. Never use it for real users.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import logging
import os
import re
import secrets
import shutil
import tempfile
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager, nullcontext
from pathlib import Path
from typing import Any

import uvicorn
import yaml
from dotenv import load_dotenv
from fastapi import FastAPI

SECRETS = Path("deploy/secrets")
IN_MEMORY = {
    "ENVIRONMENT": "development",
    "QUEUE__BACKEND": "memory",
    "EVENTBUS__BACKEND": "memory",
    "RATE_LIMIT__BACKEND": "memory",
    "FEATURES__PLAYGROUND": "true",
    "VECTOR__BACKEND": "memory",
    "STORAGE__BACKEND": "memory",
    "TELEMETRY__METRICS_PORT": "0",
    "PYDANTIC_AI_NO_BANNER": "1",
}


def app() -> FastAPI:
    """The API with a worker beside it. Queue and events in memory work because both share this process."""
    from wallet_assistant.adapters.telemetry.telemetry import configure_logging
    from wallet_assistant.api.main import create_app
    from wallet_assistant.config import get_settings
    from wallet_assistant.worker.main import Worker

    settings = get_settings()
    configure_logging(settings.telemetry.log_level, False)
    application = create_app(settings)
    services = application.router.lifespan_context

    @asynccontextmanager
    async def with_worker(running: Any) -> AsyncGenerator[Any]:
        async with services(running) as state:
            stop = asyncio.Event()
            worker = asyncio.create_task(Worker(running.state.container).run(stop))
            yield state
            stop.set()
            await worker

    application.router.lifespan_context = with_worker
    return application


def merged(base: Any, changes: Any) -> Any:
    if not isinstance(base, dict) or not isinstance(changes, dict):
        return changes
    return base | {k: merged(base.get(k), v) for k, v in changes.items()}


def prepare(folder: Path, database_url: str, kept: bool = False) -> list[str]:
    """Point the shipped configuration at this process. Returns what was replaced because a key is missing.

    When the folder is kept, deploy/config.dev.yaml says which adapters are used; otherwise everything is in memory.
    """
    load_dotenv("app.env")
    here = folder / "secrets"
    here.mkdir(mode=0o700, exist_ok=True)
    for file in SECRETS.glob("[!.]*"):  # the same ones as in Compose, so that `make web` can sign in
        if (
            file.name not in ("api_key_pepper", "encryption_key") or not (here / file.name).exists()
        ):  # what is kept needs its own
            shutil.copy(file, here)
    for name, value in {
        "api_key_pepper": secrets.token_hex(32),
        "encryption_key": base64.b64encode(secrets.token_bytes(32)).decode(),
    }.items():
        if not (here / name).exists():
            (here / name).write_text(value)
    (here / "database_url").write_text(database_url)

    text = Path(os.environ.get("AGENTBURST_CONFIG", "deploy/config.yaml")).read_text(encoding="utf-8")
    if kept:
        changes = Path("deploy/config.dev.yaml").read_text(encoding="utf-8")
        text = yaml.safe_dump(merged(yaml.safe_load(text), yaml.safe_load(changes)), sort_keys=False)
        text = text.replace("/data/dev", str(folder))
    text = text.replace("/run/secrets/", f"{here}/")
    for service in ("host.docker.internal", "wallet-mcp"):
        text = text.replace(f"//{service}:", "//127.0.0.1:")
    config = folder / "config.yaml"
    config.write_text(text, encoding="utf-8")
    forced = {k: v for k, v in IN_MEMORY.items() if not (kept and k.endswith("__BACKEND"))}
    os.environ |= {**forced, "AGENTBURST_CONFIG": str(config), "DATABASE__URL": database_url}

    active = re.sub(r"(^|\s)#.*", "", text)
    missing = {n for n in re.findall(r"\benv:(\w+)", active) if not os.environ.get(n)}
    os.environ |= dict.fromkeys(missing, "")
    replaced = []
    if "LLM_API_KEY" in missing:
        os.environ |= {"LLM__MODELS__DEFAULT__PROVIDER": "fake", "LLM__MODELS__DEFAULT__MODEL": "scripted"}
        replaced.append("LLM_API_KEY is not set in app.env: a scripted model answers")
    if "EMBEDDING_API_KEY" in missing or "your-embedding-model" in active:
        os.environ["EMBEDDING__PROVIDER"] = "hash"
        replaced.append("no embedding model or EMBEDDING_API_KEY is set: search matches words, not meaning")
    return replaced


def admin_key(folder: Path) -> Path:
    """The same key again when the folder is kept."""
    file = folder / "secrets" / "dev_admin_key"
    if not file.exists():
        file.touch(mode=0o600)
        file.write_text(f"abk_{secrets.token_hex(6)}_{secrets.token_hex(24)}")
    return file


async def install(key: Path) -> None:
    from wallet_assistant import cli

    await cli.migrate()
    await cli.seed()
    if (web := SECRETS / "web_api_key").exists():
        await cli.ensure_key("web", web, ["chat", "act_as", "agents:read"])
    await cli.ensure_key("dev", key, ["admin"])


@contextmanager
def database(folder: Path, sqlite: bool) -> Generator[str]:
    if sqlite:
        yield f"sqlite:///{folder / 'wallet_assistant.db'}"
        return
    from pixeltable_pgserver.postgres_server import get_server

    logging.getLogger("pixeltable_pgserver").setLevel(logging.WARNING)
    with get_server(folder / "postgres", cleanup_mode="stop") as server:
        yield server.get_uri()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m wallet_assistant.dev", description=__doc__)
    parser.add_argument("--port", type=int, default=int(os.environ.get("API_PORT", "8000")))
    parser.add_argument(
        "--reload",
        action="store_true",
        help="restart when the code changes; without --data uploaded documents are lost then",
    )
    parser.add_argument(
        "--data",
        type=Path,
        metavar="FOLDER",
        help="keep the database, the documents and the keys here for the next time",
    )
    parser.add_argument(
        "--chat", action="store_true", help="talk to the agent in this terminal instead of serving the API"
    )
    parser.add_argument("--user", default="emma.wilson", help="with --chat: whose wallet, name.surname")
    parser.add_argument(
        "--sqlite",
        action="store_true",
        help="a SQLite file as the database instead of a PostgreSQL server; SQLite has no migrations",
    )
    args = parser.parse_args()
    if args.data:
        args.data.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (
        nullcontext(args.data.resolve())
        if args.data
        else tempfile.TemporaryDirectory(prefix="wallet-assistant-dev-") as name
    ):
        folder = Path(name)
        with database(folder, args.sqlite) as url:
            notes = prepare(folder, url, kept=bool(args.data))
            key = admin_key(folder)
            asyncio.run(install(key))
            if args.chat:
                from wallet_assistant.chat import chat
                from wallet_assistant.config import get_settings

                print(*notes, sep="\n")
                asyncio.run(chat(get_settings(), user=args.user, sent=[f"X-Wallet-User: {args.user}"]))
                return
            print(
                f"\nAdministrator key{'' if args.data else ', valid until this process ends'}:\n{key.read_text()}"
            )
            print(f"Playground: http://127.0.0.1:{args.port}/playground")
            print(f"API: http://127.0.0.1:{args.port}/docs", *notes, "", sep="\n", flush=True)
            uvicorn.run(
                "wallet_assistant.dev:app", factory=True, host="127.0.0.1", port=args.port, log_config=None,
                reload=args.reload, reload_dirs=["src"] if args.reload else None, timeout_graceful_shutdown=5,
            )  # fmt: skip


if __name__ == "__main__":
    main()
