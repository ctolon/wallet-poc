"""Operator commands: `wallet-assistant-admin migrate | wait | seed | create-key | ensure-key | rotate-key | keys | verify-audit | actions | settle | flows | flow-runs | flow-run | skills | dry-run | chat | openapi | eval`."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from wallet_assistant.config import Settings, get_settings
from wallet_assistant.domain.models import Principal, Scope

SEED_AGENT: dict[str, Any] = {
    "system_prompt": "You are a friendly, precise assistant. Answer briefly and clearly. Say so when you do not know something.",
    "tools": [
        "hello_world",
        "send_message",
        "save_memory",
        "forget_memory",
        "search_conversations",
        "read_conversation",
        "search_knowledge",
        "ask_user",
        "web_search",
        "fetch_page",
    ],
    "subagents": [
        {
            "name": "writer",
            "description": "Drafts or rewrites longer texts. Give it the topic, the audience and the length.",
            "system_prompt": "Write what you are asked for and return only the text.",
        }
    ],
    "planning": True,
    "files": "persistent",
    "long_term_memory": True,
    "skills": ["example-report"],
    "code_interpreter": ["python", "javascript"],
}


# What the tests leave out, because it needs a service of its own.
SEED_EXTRAS: dict[str, Any] = {
    "sandbox": True,
}


def local(skills: bool = False, mcp: bool = False) -> Settings:
    """Settings for commands that only need the database, so they work while a queue or vector store is down."""
    s = get_settings()
    memory = {
        name: getattr(s, name).model_copy(update={"backend": "memory"})
        for name in ("queue", "eventbus", "vector", "storage")
        if hasattr(s, name)
    }
    off = {n: False for n in ("mcp", "langfuse", "live_config", "mlflow") if hasattr(s.features, n)}
    if not skills:
        memory["skills"] = s.skills.model_copy(update={"sources": []})
    if mcp:
        off.pop("mcp", None)
    return s.model_copy(update={**memory, "features": s.features.model_copy(update=off)})


def _create(connection: Any) -> None:
    """The tables in a SQLite file, which must not be from an earlier version: there is no upgrade for one."""
    from sqlalchemy import inspect

    from wallet_assistant.adapters.persistence.tables import metadata

    metadata.create_all(connection)
    seen = inspect(connection)
    if gone := [
        f"{t.name}.{c}"
        for t in metadata.sorted_tables
        for c in sorted({c.name for c in t.columns} - {c["name"] for c in seen.get_columns(t.name)})
    ]:
        file = connection.engine.url.database
        sys.exit(
            f"{file} was made by an earlier version and has no {', '.join(gone)}. A SQLite file is not upgraded: move it away, or name another one"
        )


async def migrate(url: str | None = None) -> None:
    from alembic import command
    from alembic.config import Config

    from wallet_assistant.adapters.persistence.dialect import beside, is_sqlite, make_engine
    from wallet_assistant.adapters.secrets.providers import resolve_secrets

    settings = await resolve_secrets(get_settings())
    if url:
        settings = settings.model_copy(
            update={"database": settings.database.model_copy(update={"url": SecretStr(url)})}
        )
    url = settings.database.url.get_secret_value()
    if is_sqlite(
        url
    ):  # made as the code says it is; there is no upgrade, so start a new file when the tables change
        for file in (url, beside(url)):
            engine = make_engine(file, 1)
            async with engine.begin() as c:
                await c.run_sync(_create)
            await engine.dispose()
        return
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    config.attributes["url"] = url
    await asyncio.to_thread(command.upgrade, config, "head")
    from wallet_assistant.adapters.persistence.flow_checkpoints import make_flow_tables

    await make_flow_tables(settings)


async def new_migration(message: str) -> None:
    """Write what the tables in the code have and the database does not."""
    from alembic import command
    from alembic.config import Config

    from wallet_assistant.adapters.persistence.dialect import is_sqlite
    from wallet_assistant.adapters.secrets.providers import resolve_secrets

    url = (await resolve_secrets(get_settings())).database.url.get_secret_value()
    if is_sqlite(url):
        sys.exit("migrations are written against PostgreSQL; name one in DATABASE__URL")
    folder = Path(__file__).parent / "migrations"
    config = Config()
    config.set_main_option("script_location", str(folder))
    config.attributes["url"] = url
    number = f"{len(list((folder / 'versions').glob('*.py'))) + 1:04}"
    await asyncio.to_thread(command.revision, config, message, autogenerate=True, rev_id=number)


async def wait(seconds: float) -> None:
    """Until the schema this version needs exists, so that new pods never meet an old one."""
    import psycopg
    from alembic.script import ScriptDirectory
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg import sql

    from wallet_assistant.adapters.secrets.providers import resolve_secrets

    settings = await resolve_secrets(get_settings())
    url = settings.database.url.get_secret_value()
    if url.startswith("sqlite:"):
        return
    scripts = ScriptDirectory(str(Path(__file__).parent / "migrations"))
    # A revision this version does not know comes from a newer one: this is an older version, coming back.
    older = {x.revision for x in scripts.walk_revisions()} - {scripts.get_current_head()}

    async def behind() -> str | None:
        async with await psycopg.AsyncConnection.connect(url, connect_timeout=5) as db:
            row = await (await db.execute("SELECT version_num FROM alembic_version")).fetchone()
            if row is None or row[0] in older:
                return "the schema is not up to date"
            if settings.persistence.checkpoints == "database":
                row = await (
                    await db.execute(
                        sql.SQL("SELECT max(v) FROM {}.checkpoint_migrations").format(
                            sql.Identifier(settings.flows.checkpoint_schema)
                        )
                    )
                ).fetchone()
                if row is None or row[0] is None or row[0] < len(AsyncPostgresSaver.MIGRATIONS) - 1:
                    return "the tables of flows are not up to date"
        return None

    said, end = None, time.monotonic() + seconds
    while True:
        try:
            reason = await behind()
        except psycopg.Error as e:
            reason = str(e).splitlines()[0]
        if reason is None:
            return
        if time.monotonic() > end:
            sys.exit(f"gave up waiting for `wallet-assistant-admin migrate`: {reason}")
        if reason != said:
            print(f"waiting for `wallet-assistant-admin migrate`: {reason}", flush=True)
            said = reason
        await asyncio.sleep(2)


def available(config: dict[str, Any], tools: set[str]) -> dict[str, Any]:
    """The seed agent without the tools that are switched off."""
    from wallet_assistant.agent_runtime.harness import HARNESS_TOOLS

    own = {
        k: [t for t in config[k] if t in tools or t in HARNESS_TOOLS]
        for k in ("judge_calls", "background_tools")
        if k in config
    }
    return {**config, **own, "tools": [t for t in config["tools"] if t in tools]}


async def seed() -> None:
    from wallet_assistant.bootstrap import build
    from wallet_assistant.domain.errors import Conflict

    async with build(local(skills=True, mcp=True), single_process=True) as c:
        tools = {t["name"] for t in c.runtime.tools()}
        try:
            agent, _ = await c.agents.create(
                Principal("cli", "cli", frozenset({Scope.ADMIN})),
                "assistant",
                "Assistant",
                "Answers questions and shows how tools and approvals work",
                available({**SEED_AGENT, **SEED_EXTRAS, **get_settings().agents.seed}, tools),
            )
            print(f"created agent {agent.slug} ({agent.id})")
        except Conflict:
            print("agent 'assistant' already exists")


def _read(folder: Path) -> tuple[str, dict[str, bytes]]:
    return folder.resolve().name, {
        p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()
    }


async def stored_skills(folder: Path | None, delete: str | None) -> None:
    """The skills in the database, for the source `type: postgres`."""
    from wallet_assistant.adapters.skills.library import valid
    from wallet_assistant.adapters.skills.sources import DatabaseSource
    from wallet_assistant.bootstrap import build

    async with build(local(), single_process=True) as c:
        source = DatabaseSource(c.engine)
        if folder:
            name, files = _read(folder)
            if not valid({f"{name}/{path}": data for path, data in files.items()}, str(folder)):
                sys.exit(f"{folder} is not a skill: it needs a SKILL.md with name: {name} and a description")
            await source.put(name, files)
        if delete and not await source.delete(delete):
            sys.exit(f"there is no skill '{delete}'")
        print(*sorted({path.split("/")[0] for path in await source.files()}), sep="\n")


async def live_config(rollback: int | None) -> None:
    """Works on the store itself, so also when the application does not start any more."""
    from wallet_assistant.adapters.live_store import live_store
    from wallet_assistant.bootstrap import build
    from wallet_assistant.domain.models import LiveVersion
    from wallet_assistant.live import SETTINGS

    async with build(local(), single_process=True) as c:
        store = live_store(get_settings().live_config, c.uow)
        entries = await store.history(SETTINGS, 1000)
        if rollback is not None:
            old = next((e.value for e in entries if e.version == rollback), {} if rollback == 0 else None)
            if old is None:
                sys.exit(f"there is no version {rollback}")
            await store.add(LiveVersion(SETTINGS, entries[0].version + 1 if entries else 1, old, "cli"))
            entries = await store.history(SETTINGS, 1000)
        for e in entries[:20]:
            print(
                f"{e.version:>4}  {e.created_at:%Y-%m-%d %H:%M}  {e.author}  {json.dumps(e.value, ensure_ascii=False)[:300]}"
            )


async def create_key(name: str, scopes: list[str], groups: list[str] | None = None) -> None:
    from wallet_assistant.bootstrap import build

    async with build(local(), single_process=True) as c:
        _, plain = await c.api_keys.create("cli", name, scopes, groups=groups)
        print(plain)


async def ensure_key(name: str, file: Path, scopes: list[str], groups: list[str] | None = None) -> None:
    from wallet_assistant.bootstrap import build

    plain = (await asyncio.to_thread(file.read_text)).strip()
    async with build(local(), single_process=True) as c:
        new = await c.api_keys.ensure("cli", name, scopes, plain, groups)
        print(f"key '{name}' {'registered' if new else 'already exists'}")


async def rotate_key() -> None:
    from wallet_assistant.adapters.keys.ring import open_cipher
    from wallet_assistant.adapters.persistence.rotate import rotate
    from wallet_assistant.bootstrap import build

    s = local()
    s = s.model_copy(update={"storage": get_settings().storage})
    async with build(s, single_process=True) as c, open_cipher(c.settings) as cipher:
        storage = None
        storage = c.knowledge.storage if s.features.rag and s.storage.encrypt else None
        async for place, count in rotate(c.settings, c.engine, cipher, storage):
            print(f"{count:8} {place}", flush=True)
    if s.features.rag and s.knowledge.encrypt_passages:
        print(
            "passages in the vector store keep the key they have until their knowledge base is indexed again (.../reindex); do not remove the old key before that"
        )
        return
    print("everything has the current key; the old ones are only needed for backups")


async def stored_keys(new: bool, rewrap: bool) -> None:
    from wallet_assistant.adapters.keys.ring import KeyRing
    from wallet_assistant.adapters.registry import load
    from wallet_assistant.adapters.secrets.providers import resolve_secrets

    s = await resolve_secrets(get_settings())
    if s.security.keys.store == "config":
        sys.exit(
            "the keys are in the settings (security.keys.store is config): see docs/how-to/change-the-encryption-key.md"
        )

    def work() -> None:
        store = load("keys", s.security.keys.store)(s)
        try:
            if new and not (key := KeyRing(s, store).new()):
                sys.exit("somebody else has just made a key; look at the list")
            if new and key:
                print(
                    f"{key.name} encrypts from {key.active_from:%Y-%m-%d %H:%M:%S %Z} on; run rotate-key after that"
                )
            if rewrap:
                print(f"{KeyRing(s, store).rewrap()} keys are now locked with {s.security.keys.wrap}")
            current = max(
                (k.number for k in store.all() if k.active_from.timestamp() <= time.time()), default=0
            )
            for k in store.all():
                state = "encrypts" if k.number == current else "opens" if k.number < current else "waits"
                print(f"{k.number:>4}  {k.name}  {state:<8}  {k.active_from:%Y-%m-%d %H:%M}  {k.wrapped_by}")
        finally:
            store.close()

    await asyncio.to_thread(work)


async def verify_audit() -> None:
    from wallet_assistant.bootstrap import build

    async with build(local(), single_process=True) as c:
        intact, checked = await c.audit.verify(c.uow)
        print(f"{'intact' if intact else 'BROKEN after entry'} ({checked})")
        if not intact:
            sys.exit(1)


async def mcp_tools(name: str, token: str | None) -> None:
    """Only the allowed tools, or all of them while `tools` is empty."""
    from wallet_assistant.adapters.mcp.client import McpServers

    servers = get_settings().mcp_servers
    if name not in servers:
        sys.exit(f"mcp_servers has no '{name}'")
    s = servers[name].model_copy(update={"definitions": None})
    if token:
        s.headers = {**s.headers, "Authorization": SecretStr(f"Bearer {token}")}
    found = await McpServers({name: s}, None)[name].tools()  # type: ignore[arg-type]
    kept = [
        t.model_dump(mode="json", by_alias=True, exclude_none=True)
        for k, t in found.items()
        if not s.tools or k in s.tools
    ]
    print(json.dumps({"tools": kept}, indent=2, ensure_ascii=False))


async def open_actions() -> None:
    """Calls nobody has a result for, oldest first."""
    from wallet_assistant.bootstrap import build
    from wallet_assistant.domain.models import now

    async with build(local(), single_process=True) as c:
        after = None
        while rows := await c.actions.unsettled(now(), after):
            for x in rows:
                print(f"{x.id}  {x.status}  {x.created_at:%Y-%m-%d %H:%M}  {x.user_id}  {x.tool}")
            after = (rows[-1].created_at, rows[-1].id)


async def drawings(name: str | None) -> None:
    from wallet_assistant.bootstrap import build

    async with build(local(), single_process=True) as c:
        flows = c.runtime.flows()
    if name and name not in flows:
        sys.exit(
            f"there is no flow '{name}'; there are: {', '.join(flows) or 'none, see features.graph_flows'}"
        )
    for flow in [name] if name else flows:
        print(f"%% {flow}\n{flows[flow]}")


async def settle(key: str, status: str, note: str, result: str | None) -> None:
    from wallet_assistant.bootstrap import build

    async with build(local(), single_process=True) as c:
        await c.actions.settle(key, status, note, json.loads(result) if result else None)
        print(f"{key} is now {status}")


async def flow_runs(status: str | None) -> None:
    from wallet_assistant.bootstrap import build

    async with build(local(), single_process=True) as c:
        after = None
        while rows := await c.flows.find(
            Principal("cli", "cli", frozenset({Scope.ADMIN})),
            100,
            after,
            **({"status": status} if status else {}),
        ):
            for x in rows:
                print(f"{x.id}  {x.status:<9}  {x.updated_at:%Y-%m-%d %H:%M}  {x.name}  {x.reason or ''}")
            after = (rows[-1].created_at, rows[-1].id)


async def flow_run(a: argparse.Namespace) -> None:
    """What an operator does with one flow. The same rules hold as over the API, also those about a second person."""
    from wallet_assistant.bootstrap import build
    from wallet_assistant.domain.errors import AgentburstError

    who = Principal(f"cli:{a.by}", "cli", frozenset({Scope.ADMIN}))
    async with build(local(mcp=a.action in ("show", "history", "edit", "approve")), single_process=True) as c:
        try:
            match a.action:
                case "show":
                    out: Any = await c.flows.show(who, a.id)
                case "history":
                    out = await c.flows.history(who, a.id, 100)
                case "edit":
                    out = await c.flows.edit(who, a.id, json.loads(a.values), a.reason)
                case "resume":
                    out = await c.flows.resume(who, a.id, a.reason)
                case "settle":
                    out = await c.flows.settle(
                        who, a.id, a.call, a.result, a.note, json.loads(a.value) if a.value else None
                    )
                case "close":
                    out = await c.flows.close(who, a.id, a.reason)
                case _:
                    out = await c.flows.decide(who, a.id, a.action == "approve")
        except AgentburstError as e:
            sys.exit(f"{e.message} {json.dumps(e.extra, default=str) if e.extra else ''}".strip())
    print(json.dumps(out or {"done": True}, indent=2, ensure_ascii=False, default=str))


async def eval_search(questions: Path, at_least: float, report: Path | None) -> bool:
    from wallet_assistant.bootstrap import build
    from wallet_assistant.evals.search import evaluate_search

    async with build(local().model_copy(update={"vector": get_settings().vector}), single_process=True) as c:
        return await evaluate_search(c.uow, c.knowledge, questions, at_least, report)


def openapi() -> None:
    from wallet_assistant.api.main import create_app

    every = dict.fromkeys(type(get_settings().features).model_fields, True)
    full: Any = {"features": every, "speech": {"synthesis": {"base_url": "http://unused"}}}
    app = create_app(Settings(_env_file=None, **full))  # type: ignore[call-arg]
    print(json.dumps(app.openapi(), indent=1, ensure_ascii=False))


def main() -> None:
    parser = argparse.ArgumentParser(prog="wallet-assistant-admin", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("migrate", help="create or upgrade the database schema")
    changed = sub.add_parser("new-migration", help="for developers: write the migration for changed tables")
    changed.add_argument("message", help="such as: bookmarks")
    waiting = sub.add_parser("wait", help="wait until the database schema fits this version")
    waiting.add_argument("--seconds", type=float, default=600)
    sub.add_parser("seed", help="create the default agent")
    key = sub.add_parser("create-key", help="create an API key and print it once")
    key.add_argument("name")
    key.add_argument("--scope", action="append", required=True, choices=[s.value for s in Scope])
    key.add_argument(
        "--group",
        action="append",
        default=[],
        help="what it may use besides what is open to everybody; * is all",
    )
    ensure = sub.add_parser("ensure-key", help="register the API key in a file, unless it is known already")
    ensure.add_argument("name")
    ensure.add_argument("file", type=Path)
    ensure.add_argument("--scope", action="append", required=True, choices=[s.value for s in Scope])
    ensure.add_argument("--group", action="append", default=[])
    sub.add_parser("hash-password", help="ask for a password and print its hash for auth.basic.users")
    sub.add_parser("rotate-key", help="encrypt everything that is stored with the current key")
    stored = sub.add_parser(
        "keys", help="list the stored encryption keys; make the next one, or lock them with another key"
    )
    stored.add_argument("--new", action="store_true", help="it takes over once every process has it")
    stored.add_argument(
        "--rewrap", action="store_true", help="lock all of them with what security.keys names now"
    )
    sub.add_parser("verify-audit", help="check the audit chain")
    sub.add_parser("flows", help="draw the graph flows as Mermaid diagrams").add_argument("name", nargs="?")
    sub.add_parser("actions", help="list calls without a confirmed result")
    close = sub.add_parser(
        "settle", help="record the result of an unknown call, after asking the other system"
    )
    close.add_argument("id")
    close.add_argument("result", choices=["succeeded", "failed"])
    close.add_argument("--note", required=True, help="how you know, e.g. the other system's reference")
    close.add_argument(
        "--result",
        dest="value",
        metavar="JSON",
        help="what the other system answered; a step of a flow goes on with it",
    )
    listed = sub.add_parser("flow-runs", help="list the graph flows that ran or wait")
    listed.add_argument(
        "--status", choices=["running", "waiting", "held", "completed", "failed", "cancelled"]
    )
    one = sub.add_parser("flow-run", help="look at one flow, correct it, and let it go on").add_subparsers(
        dest="action", required=True
    )
    for name, about in {
        "show": "its state, its calls, and what keeps it from going on",
        "history": "the state after every step",
        "edit": "correct fields of its state",
        "settle": "record what became of a call, after asking the other system",
        "resume": "let it go on from its last saved step",
        "close": "give it up; nothing is taken back",
        "approve": "a proposal of another operator, by its id",
        "reject": "a proposal of another operator, by its id",
    }.items():
        what = one.add_parser(name, help=about)
        what.add_argument("id")
        what.add_argument(
            "--by",
            default=getpass.getuser(),
            help="who does this, for the audit log; the user of the system when omitted",
        )
        if name in ("edit", "resume", "close"):
            what.add_argument("--reason", required=True)
        if name == "edit":
            what.add_argument("--values", required=True, metavar="JSON")
        if name == "settle":
            what.add_argument("call")
            what.add_argument("result", choices=["succeeded", "failed", "accept"])
            what.add_argument("--note", required=True, help="how you know, e.g. the other system's reference")
            what.add_argument(
                "--value", metavar="JSON", help="what the other system answered; the step goes on with it"
            )
    skills = sub.add_parser("skills", help="list the skills in the database; add, replace or delete one")
    change = skills.add_mutually_exclusive_group()
    change.add_argument("--put", type=Path, metavar="FOLDER")
    change.add_argument("--delete", metavar="NAME")
    changes = sub.add_parser("config", help="list what was changed while the application ran, or go back")
    changes.add_argument("--rollback", type=int, metavar="VERSION", help="0 is the state without changes")
    pin = sub.add_parser(
        "mcp-tools", help="print the tools of an MCP server as JSON, for its setting definitions"
    )
    pin.add_argument("server")
    pin.add_argument(
        "--token-from", metavar="VARIABLE", help="environment variable with a token to read the list with"
    )
    dry = sub.add_parser(
        "dry-run", help="say what the configuration would run, check every service, and stop"
    )
    dry.add_argument("--json", action="store_true")
    sub.add_parser("openapi", help="print the API description with every feature on")
    talk = sub.add_parser("chat", help="talk to an agent in the terminal and see every step")
    talk.add_argument("--agent", default="assistant")
    talk.add_argument("--user", default="operator", help="whose conversations and memories these are")
    talk.add_argument(
        "-H",
        "--header",
        action="append",
        default=[],
        metavar="'Name: value'",
        help="a header of the client, for tools that get it passed on",
    )
    talk.add_argument(
        "--print",
        dest="question",
        metavar="QUESTION",
        help="print the answer and stop; - reads the question from standard input",
    )
    talk.add_argument(
        "--image",
        action="append",
        default=[],
        metavar="PATH",
        help="goes along with the first message; /image PATH does it later",
    )
    talk.add_argument("--approve", action="store_true", help="with --print: approve every call that asks")
    talk.add_argument("--json", action="store_true", help="with --print: every event as a line of JSON")
    evaluate = sub.add_parser("eval", help="ask an agent the questions of a case file and check the answers")
    evaluate.add_argument("cases", nargs="?", type=Path, help="YAML file; the built-in cases when omitted")
    evaluate.add_argument("--agent", default="assistant")
    evaluate.add_argument("--report", type=Path, help="write the results as JSON")
    found = sub.add_parser(
        "eval-search", help="measure how well the documents for a list of questions are found"
    )
    found.add_argument("questions", type=Path, help="YAML file")
    found.add_argument(
        "--at-least",
        type=float,
        default=0,
        metavar="SHARE",
        help="fail when fewer answers are found, such as 0.9",
    )
    found.add_argument("--report", type=Path, help="write the results as JSON")
    args = parser.parse_args()
    match args.command:
        case "migrate":
            asyncio.run(migrate())
        case "new-migration":
            asyncio.run(new_migration(args.message))
        case "wait":
            asyncio.run(wait(args.seconds))
        case "seed":
            asyncio.run(seed())
        case "create-key":
            asyncio.run(create_key(args.name, args.scope, args.group))
        case "ensure-key":
            asyncio.run(ensure_key(args.name, args.file, args.scope, args.group))
        case "hash-password":
            from wallet_assistant.adapters.auth.basic import hash_password

            print(
                hash_password(getpass.getpass() if sys.stdin.isatty() else sys.stdin.readline().rstrip("\n"))
            )
        case "rotate-key":
            asyncio.run(rotate_key())
        case "keys":
            asyncio.run(stored_keys(args.new, args.rewrap))
        case "verify-audit":
            asyncio.run(verify_audit())
        case "flows":
            asyncio.run(drawings(args.name))
        case "actions":
            asyncio.run(open_actions())
        case "settle":
            asyncio.run(settle(args.id, args.result, args.note, args.value))
        case "flow-runs":
            asyncio.run(flow_runs(args.status))
        case "flow-run":
            asyncio.run(flow_run(args))
        case "skills":
            asyncio.run(stored_skills(args.put, args.delete))
        case "config":
            asyncio.run(live_config(args.rollback))
        case "mcp-tools":
            asyncio.run(mcp_tools(args.server, os.environ[args.token_from] if args.token_from else None))
        case "dry-run":
            from wallet_assistant.summary import dry_run

            sys.exit(0 if asyncio.run(dry_run(get_settings(), args.json)) else 1)
        case "chat":
            from wallet_assistant.chat import chat

            question = sys.stdin.read().strip() if args.question == "-" else args.question
            sys.exit(
                asyncio.run(
                    chat(
                        get_settings(),
                        args.agent,
                        args.user,
                        args.header,
                        question,
                        approve=args.approve,
                        as_json=args.json,
                        images=args.image,
                    )
                )
            )
        case "openapi":
            openapi()
        case "eval":
            from wallet_assistant.evals.runner import evaluate as run_cases

            sys.exit(0 if asyncio.run(run_cases(get_settings(), args.agent, args.cases, args.report)) else 1)
        case "eval-search":
            sys.exit(0 if asyncio.run(eval_search(args.questions, args.at_least, args.report)) else 1)


if __name__ == "__main__":
    main()
