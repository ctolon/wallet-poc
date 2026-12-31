"""Composition root: turns settings into a running set of services."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncEngine

from wallet_assistant.adapters.auth.logins import Logins
from wallet_assistant.adapters.cache.rate_limit import MemoryRateLimiter, RedisRateLimiter, SqliteRateLimiter
from wallet_assistant.adapters.documents.reader import DocumentReader
from wallet_assistant.adapters.documents.sources import connect
from wallet_assistant.adapters.embedding.rerank import HttpReranker
from wallet_assistant.adapters.keys.ring import open_cipher
from wallet_assistant.adapters.live_store import live_store
from wallet_assistant.adapters.mcp.access import CredentialStore
from wallet_assistant.adapters.mcp.client import McpServers
from wallet_assistant.adapters.mlflow_prompts import MlflowPrompts
from wallet_assistant.adapters.persistence.agent_files import AgentFiles
from wallet_assistant.adapters.persistence.agent_folder import AgentFolder
from wallet_assistant.adapters.persistence.checkpoint_folder import CheckpointFolder
from wallet_assistant.adapters.persistence.checkpoints import CheckpointStore
from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.adapters.persistence.dialect import beside, is_sqlite, make_engine
from wallet_assistant.adapters.persistence.encrypted_storage import EncryptedStorage
from wallet_assistant.adapters.persistence.flow_checkpoints import open_flow_checkpoints
from wallet_assistant.adapters.persistence.passages import PassageIndex
from wallet_assistant.adapters.persistence.tables import STATE_FILE, STATE_TABLES, metadata
from wallet_assistant.adapters.persistence.uow import uow_factory
from wallet_assistant.adapters.presidio import NameFinder
from wallet_assistant.adapters.queue.by_role import JobQueues
from wallet_assistant.adapters.registry import load
from wallet_assistant.adapters.secrets.providers import resolve_secrets
from wallet_assistant.adapters.skills.library import SkillLibrary
from wallet_assistant.adapters.skills.sources import library
from wallet_assistant.adapters.speech import HttpSpeech
from wallet_assistant.adapters.telemetry.telemetry import AppTelemetry
from wallet_assistant.adapters.vector.encrypted import EncryptedVectors
from wallet_assistant.adapters.web import Web
from wallet_assistant.adapters.webhook_sender import SafeWebhookSender
from wallet_assistant.agent_runtime import context
from wallet_assistant.agent_runtime.approvals import Approvals
from wallet_assistant.agent_runtime.context import own as own_context
from wallet_assistant.agent_runtime.flows import own as own_flows
from wallet_assistant.agent_runtime.flows.base import Flows, Parts
from wallet_assistant.agent_runtime.flows.steps import flow_tool
from wallet_assistant.agent_runtime.guards import Checks, Guards
from wallet_assistant.agent_runtime.guards import own as own_guards
from wallet_assistant.agent_runtime.guards.models import judges
from wallet_assistant.agent_runtime.notes import noted
from wallet_assistant.agent_runtime.runtime import PydanticAgentRuntime
from wallet_assistant.agent_runtime.sandbox.base import ThreadSandbox
from wallet_assistant.agent_runtime.state import FileStore, StepStore
from wallet_assistant.agent_runtime.tools import a2a as a2a_tools
from wallet_assistant.agent_runtime.tools import builtin, own
from wallet_assistant.agent_runtime.tools import mcp as mcp_tools
from wallet_assistant.agent_runtime.tools.base import Registry, Toolbox, to_json
from wallet_assistant.application.actions import ActionService, Target
from wallet_assistant.application.admin import ApiKeyService, WebhookService
from wallet_assistant.application.agents import AgentService
from wallet_assistant.application.artifacts import ArtifactService, folders_for
from wallet_assistant.application.audit import Audit
from wallet_assistant.application.flows import FlowRecords, FlowService
from wallet_assistant.application.images import ImageService
from wallet_assistant.application.knowledge import KnowledgeService
from wallet_assistant.application.messages import ConversationMessages
from wallet_assistant.application.ports import (
    AuditSink,
    EventBus,
    FlowPolicy,
    MessageQueue,
    RateLimiter,
    RunContext,
    Speech,
    UowFactory,
)
from wallet_assistant.application.proposals import SkillProposals
from wallet_assistant.application.recall import RecallService
from wallet_assistant.application.runs import RunPolicy, RunService
from wallet_assistant.application.schedules import ScheduleService
from wallet_assistant.application.sources import SourceService
from wallet_assistant.application.threads import ThreadService
from wallet_assistant.config.settings import KnowledgeSettings, Settings, check_production
from wallet_assistant.domain.errors import ValidationFailed
from wallet_assistant.live import LiveConfig, LiveSkills, current_agents
from wallet_assistant.server import set_threads

log = logging.getLogger(__name__)


@dataclass
class Container:
    settings: Settings
    engine: AsyncEngine
    uow: UowFactory
    queue: JobQueues
    bus: EventBus
    limiter: RateLimiter
    telemetry: AppTelemetry
    audit: Audit
    logins: Logins
    runtime: PydanticAgentRuntime
    agents: AgentService
    threads: ThreadService
    runs: RunService
    flows: FlowService
    actions: ActionService
    messages: ConversationMessages
    images: ImageService
    speech: Speech
    live: LiveConfig
    prompts: Any
    """Where prompts from MLflow come from, if they do."""
    knowledge: KnowledgeService
    sources: SourceService
    schedules: ScheduleService
    artifacts: ArtifactService
    skills: SkillLibrary
    api_keys: ApiKeyService
    webhooks: WebhookService
    health: dict[str, Any]
    """Readiness checks by dependency name."""
    proposals: SkillProposals | None = None
    workflows: Any = None
    """Runs agents inside Temporal workflows, with queue.temporal_mode: workflow."""
    recall: RecallService | None = None
    """Embeds finished answers, with features.semantic_recall."""
    audit_sink: AuditSink | None = None
    """Where a second copy of the audit trail goes, with audit.copy_to."""


@asynccontextmanager
async def _state(
    s: Settings, engine: AsyncEngine, cipher: Cipher
) -> AsyncGenerator[tuple[StepStore, FileStore]]:
    """The steps of conversations and the files of agents: in the database, in a SQLite file, or in a folder. All encrypt what they write."""
    p, root = s.persistence, Path(s.persistence.path)
    engines = {"database": engine}
    if "sqlite" in (p.checkpoints, p.agent_files):
        await asyncio.to_thread(root.mkdir, parents=True, exist_ok=True)
        engines["sqlite"] = make_engine(f"sqlite:///{root / STATE_FILE}", 1)
        async with engines["sqlite"].begin() as c:
            await c.run_sync(metadata.create_all, tables=STATE_TABLES)
    try:
        yield (
            CheckpointFolder(root / "checkpoints", cipher)
            if p.checkpoints == "filesystem"
            else CheckpointStore(engines[p.checkpoints], cipher),
            AgentFolder(root / "agents", cipher if p.encrypt_files else None)
            if p.agent_files == "filesystem"
            else AgentFiles(engines[p.agent_files], cipher),
        )
    finally:
        if own := engines.get("sqlite"):
            await own.dispose()


@asynccontextmanager
async def build(settings: Settings, *, single_process: bool = False) -> AsyncGenerator[Container]:
    raw, settings = settings, await resolve_secrets(settings)
    check_production(settings, single_process=single_process)
    set_threads(settings.server)
    f, database_url = settings.features, settings.database.url.get_secret_value()
    async with AsyncExitStack() as stack:

        def closing[T](resource: T) -> T:
            stack.push_async_callback(resource.close)  # type: ignore[attr-defined]
            return resource

        cipher = await stack.enter_async_context(open_cipher(settings))
        engine = make_engine(database_url, settings.database.pool_size, settings.database.connect_timeout)
        stack.push_async_callback(engine.dispose)
        uow = uow_factory(engine, cipher)
        steps = engine
        if is_sqlite(database_url):
            steps = make_engine(beside(database_url), 1)
            stack.push_async_callback(steps.dispose)

        counts_in_redis = f.rate_limit and settings.rate_limit.backend == "redis" and not single_process
        needs_redis = "redis" in (settings.queue.backend, settings.eventbus.backend) or counts_in_redis
        redis = (
            Redis.from_url(
                settings.redis.url.get_secret_value(), max_connections=settings.redis.max_connections
            )
            if needs_redis
            else None
        )
        if redis:
            stack.push_async_callback(redis.aclose)

        limiter: RateLimiter = RedisRateLimiter(redis) if redis and counts_in_redis else MemoryRateLimiter()
        if f.rate_limit and settings.rate_limit.backend == "sqlite" and not single_process:
            limiter = closing(SqliteRateLimiter(settings.rate_limit.path))
            await limiter.start()

        telemetry = closing(AppTelemetry(settings))
        audit = Audit(settings.auth.api_key_pepper.get_secret_value(), settings.audit.chains)

        queue_args = {"postgres": [engine], "redis": [redis]}.get(settings.queue.backend, [])

        def queue_of(role: str) -> MessageQueue:
            own = settings.queue.model_copy(update={"topic": f"{settings.queue.topic}-{role}"})
            return load("queue", settings.queue.backend)(own, *queue_args)

        in_steps = settings.queue.backend == "temporal" and settings.queue.temporal_mode == "steps"
        queue = JobQueues(queue_of)
        await queue.start()
        closing(queue)
        bus_args: list[Any] = {"postgres": [engine]}.get(settings.eventbus.backend, [])
        if settings.eventbus.backend == "redis":  # every open stream holds a connection
            bus_args = [
                Redis.from_url(
                    settings.redis.url.get_secret_value(), max_connections=settings.redis.event_connections
                )
            ]
        bus: EventBus = load("eventbus", settings.eventbus.backend)(settings.eventbus, cipher, *bus_args)
        await bus.start()
        closing(bus)

        storage: Any = None
        storage = load("storage", settings.storage.backend if f.rag else "memory")(settings.storage)
        if settings.storage.encrypt:
            storage = EncryptedStorage(storage, cipher)
        await storage.start()
        closing(storage)
        embedder = load("embedding", settings.embedding.provider)(settings.embedding)
        e = settings.embedding  # vectors of another model, length or prefix cannot be compared
        meaning = f"{e.provider}/{e.model}/{e.dimensions}/{e.document_prefix}"
        vectors = EncryptedVectors(
            load("vector", settings.vector.backend if f.rag else "memory")(settings.vector),
            cipher,
            settings.knowledge.encrypt_passages,
        )
        cipher.seals_sources = settings.knowledge.encrypt_passages
        await vectors.start(embedder.dimensions)
        closing(vectors)

        def about_knowledge() -> KnowledgeSettings:
            return runtime.settings.knowledge

        knowledge = KnowledgeService(
            uow, storage, vectors, embedder, PassageIndex(engine), DocumentReader(lambda: about_knowledge().parser),
            audit, about_knowledge, settings.storage.max_file_mb * 2**20, settings.runs.max_attempts, settings.retries.documents.wait,
            closing(HttpReranker(settings.rerank)) if settings.rerank.url else None, settings.rerank.candidates,
        )  # fmt: skip
        artifacts = ArtifactService(uow, storage, lambda: runtime.settings.agents)
        documents_from = SourceService(uow, knowledge, audit, lambda: about_knowledge().sources, connect)
        fixed = Registry()  # these stay; what depends on settings that may change is made in `made_from`

        def needs_approval(ctx: RunContext, tool: str) -> bool:
            return runtime.approvals.asks(tool, own=ctx.approvals, writes=True, exposed=ctx.exposure.seen)

        def aim(tool: str) -> tuple[str, Target | None]:
            found = runtime.registry.get(tool)
            return (found.operation or tool, found.target) if found else (tool, None)

        actions = fixed.actions = ActionService(uow, audit, telemetry, needs_approval, aim)
        box = Toolbox(settings, actions, uow, closing)
        own.register(fixed, box)
        checks = Checks()
        own_guards.register(checks)
        guard_http = httpx.AsyncClient()
        stack.push_async_callback(guard_http.aclose)
        sources = context.Sources()
        own_context.register(sources, box)
        if f.memory:

            @sources.add(
                context.NOTES,
                title="Notes the user asked you to keep",
                order=0,
                max_tokens=8000,
                every_step=True,
            )
            async def notes(wanted: context.Wanted) -> str | None:
                async with uow() as u:
                    if await u.memory_off.get(wanted.run.user_id):
                        return None
                    saved = await u.memories.find(limit=2000, ascending=True, user_id=wanted.run.user_id)
                return to_json(noted(saved)) if saved else None

        @sources.add(
            context.KNOWLEDGE,
            title="Knowledge bases that search_knowledge can search",
            order=10,
            max_tokens=2000,
        )
        async def knowledge_bases(wanted: context.Wanted) -> str | None:
            found = await knowledge.readable(list(wanted.run.knowledge_base_ids), wanted.run.groups)
            fields = wanted.run.knowledge.get("filter_fields")
            told = {"filter_fields": fields} if fields else {}
            return (
                to_json(
                    [
                        {"name": kb.name, "about": kb.description, **told}
                        for kb in sorted(found, key=lambda kb: kb.name)
                    ]
                )
                if found
                else None
            )

        messages = ConversationMessages(uow, lambda: runs, lambda: runtime.settings.agents.max_message_hops)
        if f.conversation_messages:
            builtin.register_messages(fixed, messages)
        if f.schedules:
            builtin.register_schedules(fixed, lambda: schedules)
        if f.skill_proposals:
            builtin.register_proposals(fixed, lambda: proposals)
        builtin.register_questions(fixed)
        builtin.register_client_tools(fixed, settings.client_tools)
        if f.web_search and (settings.web_search.url or settings.web_search.api_key):
            builtin.register_web(fixed, Web(settings.web_search))
        if f.rag:
            builtin.register_knowledge(fixed, knowledge)
        if f.a2a:
            a2a_tools.register(fixed, settings.a2a.peers, settings.a2a.timeout)
        kept = live_store(settings.live_config, uow) if f.live_config else None
        skills: Any = None
        skills = closing(library(settings.skills, engine, *([LiveSkills(kept)] if kept else [])))
        await skills.start()
        sandbox: Any = None
        sandbox = closing(ThreadSandbox(settings.sandbox))
        images = ImageService(uow, lambda: runtime.settings)
        state, instrumentation = (
            await stack.enter_async_context(_state(settings, steps, cipher)),
            telemetry.instrumentation(),
        )

        flow_saver: Any = None
        if f.graph_flows:
            flow_saver = await stack.enter_async_context(open_flow_checkpoints(settings, cipher))

        async def made_from(s: Settings) -> PydanticAgentRuntime:
            tools = Registry(fixed)
            if f.memory:
                about_recall: dict[str, Any] = {}
                if f.semantic_recall:
                    about_recall = {
                        "embed": embedder.embed,
                        "model": meaning,
                        "min_score": s.agents.recall_min_score,
                        "embedded": s.agents.recall_embedded,
                        "patience": s.agents.recall_seconds,
                    }
                recall = RecallService(uow, s.agents, **about_recall)
                builtin.register_memory(tools, uow, s.agents, recall)
            servers = McpServers(s.mcp_servers if f.mcp else {}, CredentialStore(uow))
            if f.mcp:
                await mcp_tools.register(tools, servers, f.hitl, s.retries.tools, actions, s.actions)
            if f.graph_flows:
                flows = Flows()
                own_flows.register(flows)
                flows.join(
                    Parts(tools, s, Approvals(f.hitl, s.hitl, tools), actions, FlowRecords(uow), flow_saver),
                    flow_tool,
                )
            guards = (
                Guards(s.guardrails, checks, judges(s, guard_http), telemetry.guard_decided)
                if f.guardrails
                else None
            )
            made = PydanticAgentRuntime(
                s,
                tools,
                *state,
                context.ContextBuilder(s.agents.context, sources),
                guards,
                telemetry.trace,
                instrumentation,
                images.load,
                sandbox,
                skills,
            )
            made.flow_saver = flow_saver
            made.names = NameFinder(s.names, guard_http) if s.names.url else None
            made.mount(folders_for(artifacts, knowledge))
            made.mcp = servers
            if settings.runs_in_workflows:
                from wallet_assistant.agent_runtime import durable

                made.durable = durable
            return made

        def policy(s: Settings) -> RunPolicy:
            r = s.runs
            return RunPolicy(
                r.lease_seconds, r.poll_seconds, r.timeout_seconds, r.max_attempts, r.max_input_chars, r.shutdown_seconds,
                s.quota.tokens_per_day, s.quota.tokens_per_run, runtime.approvals.terms,
                step_by_step=in_steps, queued=in_steps or settings.runs_in_workflows,
            )  # fmt: skip

        runtime = await made_from(settings)
        runs = RunService(uow, runtime, bus, actions, audit, telemetry, policy(settings), images.attach)
        flows_of_runs = FlowService(
            uow,
            runtime,
            runs,
            actions,
            audit,
            telemetry,
            lambda: FlowPolicy(runtime.settings.flows.operator.edit, runtime.settings.flows.operator.resume),
        )

        workflows: Any = None
        if settings.runs_in_workflows:
            from wallet_assistant.adapters.queue.contents import LargeContents
            from wallet_assistant.adapters.queue.temporal import connect as connect_temporal
            from wallet_assistant.agent_runtime.durable import PLUGINS
            from wallet_assistant.agent_runtime.workflows import Workflows

            contents = LargeContents(engine, storage if settings.queue.contents == "storage" else None)
            client = await connect_temporal(settings.queue, PLUGINS, cipher, contents)
            workflows = Workflows(client, settings, bus, contents, runs.prepare, actions, runtime)
            runs.workflows = workflows
            async for slug, config in current_agents(uow):
                try:
                    runtime.validate(config)
                except ValidationFailed as e:
                    if (
                        "temporal" not in e.message.lower()
                    ):  # such as a tool that is switched off: its runs say so
                        continue
                    raise RuntimeError(f"the agent '{slug}' cannot run: {e.message}") from e

        async def adopt(changed: Settings) -> Callable[[], None]:
            """Refuses settings that would break an agent that works now."""
            s = await resolve_secrets(changed)
            try:
                s.check()
                check_production(s, single_process=single_process)
                new = await made_from(s)
            except Exception as e:  # whatever a library raises: nothing has been changed yet
                log.warning("changed settings were refused", exc_info=e)
                raise ValidationFailed(f"the settings cannot be used: {e}") from e
            async for slug, config in current_agents(uow):
                try:
                    new.validate(config)
                except ValidationFailed as e:
                    try:
                        runtime.validate(config)
                    except ValidationFailed:  # it did not work before either
                        continue
                    raise ValidationFailed(f"the agent '{slug}' would not work any more: {e.message}") from e

            def use() -> None:
                runtime.become(new)
                runs.use(policy(s))
                container.settings = s

            return use

        prompts: Any = None
        prompts = MlflowPrompts(settings.mlflow) if f.mlflow else None

        async def database() -> None:
            from sqlalchemy import text

            async with engine.connect() as c:
                await c.execute(text("SELECT 1"))

        health = {"database": database, "queue": queue.ping, "eventbus": bus.ping}
        if f.rag:
            health |= {"vector": vectors.ping, "storage": storage.ping}
        live = LiveConfig(raw, kept, prompts, adopt, uow, audit, skills)
        agents = AgentService(uow, runtime, audit)
        proposals = SkillProposals(uow, audit, agents, live.put_skill) if f.skill_proposals else None
        schedules = ScheduleService(
            uow,
            runs,
            lambda: runtime.settings.agents.max_schedules,
            lambda: runtime.settings.agents.schedule_days,
        )
        container = Container(
            settings=settings, engine=engine, uow=uow, queue=queue, bus=bus,
            limiter=limiter, telemetry=telemetry, audit=audit,
            logins=closing(Logins(settings.auth)), runtime=runtime, agents=agents,
            threads=ThreadService(uow, runtime, storage, audit, telemetry, bus, artifacts), runs=runs, actions=actions, flows=flows_of_runs, live=live, prompts=prompts, messages=messages,
            images=images, speech=closing(HttpSpeech(settings.speech)),
            knowledge=knowledge, sources=documents_from, artifacts=artifacts,
            schedules=schedules,
            skills=skills, proposals=proposals,
            api_keys=ApiKeyService(uow, audit, settings.auth.api_key_pepper.get_secret_value()),
            webhooks=WebhookService(uow, SafeWebhookSender(settings.webhooks), audit, settings.webhooks.max_attempts, settings.retries.webhooks.wait), health=health,
        )  # fmt: skip
        container.workflows = container.threads.workflows = workflows
        if kept or prompts:
            closing(live)
            await live.start()
        if settings.audit.copy_to.backend != "none":
            container.audit_sink = closing(
                load("audit", settings.audit.copy_to.backend)(settings.audit.copy_to)
            )
        if f.memory and f.semantic_recall:
            container.recall = RecallService(
                uow, settings.agents, embedder.embed, meaning, embedded=settings.agents.recall_embedded
            )
        yield container
