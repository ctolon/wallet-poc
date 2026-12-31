"""Interfaces the use cases depend on. Adapters implement them; nothing here imports a framework."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol, TypeVar

from wallet_assistant.domain import models as m

T = TypeVar("T")


# --- persistence ---


class Repository(Protocol[T]):
    """Filters are `field=value`. A list or tuple means IN; `field__lt`, `field__gte` and `field__ne` compare."""

    async def add(self, entity: T) -> T: ...
    async def get(self, id: str, **where: Any) -> T | None: ...
    async def find(
        self,
        *,
        limit: int = 100,
        after: tuple[datetime, str] | None = None,
        ascending: bool = False,
        order_by: str = "created_at",
        offset: int = 0,
        **where: Any,
    ) -> list[T]: ...
    async def count(self, **where: Any) -> int: ...
    async def cas(self, id: str, expect: dict[str, Any], **changes: Any) -> T | None:
        """Atomically apply `changes` if every `expect` filter still holds. Returns None otherwise."""
        ...

    async def delete(self, **where: Any) -> int: ...


class UnitOfWork(Protocol):
    """One database transaction. Leaving the block without `commit()` rolls back."""

    agents: Repository[m.Agent]
    agent_versions: Repository[m.AgentVersion]
    threads: Repository[m.Thread]
    runs: Repository[m.Run]
    approvals: Repository[m.Approval]
    tool_executions: Repository[m.ToolExecution]
    flows: Repository[m.FlowRun]
    flow_proposals: Repository[m.FlowProposal]
    outbox: Repository[m.OutboxMessage]
    api_keys: Repository[m.ApiKey]
    audit_logs: Repository[m.AuditLog]
    memories: Repository[m.Memory]
    memory_off: Repository[m.MemoryOff]
    audit_copied: Repository[m.AuditCopied]
    run_vectors: Repository[m.RunVector]
    feedback: Repository[m.Feedback]
    knowledge_bases: Repository[m.KnowledgeBase]
    files: Repository[m.StoredFile]
    images: Repository[m.Image]
    artifacts: Repository[m.Artifact]
    skill_proposals: Repository[m.SkillProposal]
    spent_tokens: Repository[m.SpentTokens]
    documents: Repository[m.Document]
    source_states: Repository[m.SourceState]
    webhooks: Repository[m.Webhook]
    webhook_deliveries: Repository[m.WebhookDelivery]
    idempotency: Repository[m.IdempotencyRecord]
    schedules: Repository[m.Schedule]
    conversation_messages: Repository[m.ConversationMessage]
    live_config: Repository[m.LiveVersion]
    credentials: Repository[m.Credential]

    async def commit(self) -> None: ...
    async def lock(self, name: str) -> None:
        """Take a lock held until the transaction ends."""
        ...

    async def take_outbox(self, limit: int) -> list[m.OutboxMessage]:
        """Lock a batch of unpublished messages, skipping ones another worker holds."""
        ...

    async def runs_without_vector(self, model: str, limit: int) -> list[m.Run]:
        """Finished runs that the search by meaning does not know yet, newest first."""
        ...

    async def last_audit(self, chain: int) -> m.AuditLog | None: ...
    async def audit_chains(self) -> list[int]: ...
    async def newest_live(self) -> dict[str, int]:
        """The newest version of every name in live_config."""
        ...

    async def tokens_since(self, user_id: str, since: datetime) -> int: ...
    async def usage(self, since: datetime, until: datetime) -> list[dict[str, Any]]: ...


UowFactory = Callable[[], AbstractAsyncContextManager[UnitOfWork]]


class LiveStore(Protocol):
    """Keeps what is changed while the application runs. Every change is a new version; an empty value is a deleted one."""

    async def newest(self) -> dict[str, int]:
        """Newest version by name. Every process asks for it every few seconds."""
        ...

    async def read(self, name: str, version: int | None = None) -> m.LiveVersion | None: ...
    async def history(self, name: str, limit: int) -> list[m.LiveVersion]:
        """Newest first."""
        ...

    async def add(self, entry: m.LiveVersion) -> None:
        """Raises Conflict when that version exists already."""
        ...


class PromptSource(Protocol):
    async def load(self) -> dict[str, str]:
        """Prompt texts by the name of the snippet they become."""
        ...


# --- messaging ---


@dataclass(frozen=True)
class Job:
    kind: str
    ref_id: str
    id: str = field(default_factory=m.new_id)


JobHandler = Callable[[Job], Awaitable["Awaitable[Any] | None"]]
"""Claims a job and returns the work it started, or None when there is nothing to do. When that work ends with a text, the job
is not over: the text says what follows, and the same job has to be handled again. Only `queue.temporal_mode` leads to it."""


class MessageQueue(Protocol):
    """At-least-once delivery. A handler that raises gets the job again, up to a limit, then it is dead-lettered.

    Handlers return quickly: long work is claimed through a database lease and continues in the background. A queue that
    follows the work itself, like Temporal, may await what the handler returns; the others ignore it.
    """

    async def start(self) -> None: ...
    async def publish(self, job: Job) -> None: ...
    async def consume(self, handler: JobHandler) -> None:
        """Run until cancelled."""
        ...

    async def ping(self) -> None: ...
    async def close(self) -> None: ...


@dataclass(frozen=True)
class RunEvent:
    type: str
    data: dict[str, Any]
    id: str = ""


class EventBus(Protocol):
    async def start(self) -> None: ...
    async def publish(self, channel: str, event: RunEvent) -> str: ...
    def subscribe(self, channel: str, after: str | None = None) -> AsyncIterator[RunEvent | None]:
        """Replay stored events after `after`, then follow. Yields None when idle so callers can check state."""
        ...

    async def last_id(self, channel: str) -> str | None:
        """Id of the newest stored event."""
        ...

    async def forget(self, channels: list[str]) -> None: ...
    async def ping(self) -> None: ...
    async def close(self) -> None: ...


class RateLimiter(Protocol):
    async def hit(self, key: str, limit: int, window_seconds: int) -> tuple[bool, int, int]:
        """Returns (allowed, remaining, seconds until reset)."""
        ...

    async def forget(self, key: str, window_seconds: int) -> None:
        """Start counting again."""
        ...


# --- people and programs that call ---


class Authenticator(Protocol):
    """One way to sign in. Raises Unauthorized, or Unavailable when whoever knows cannot be asked."""

    async def authenticate(self, credential: str) -> m.Principal: ...
    async def close(self) -> None: ...


# --- knowledge ---


@dataclass(frozen=True)
class Chunk:
    id: str
    knowledge_base_id: str
    document_id: str
    text: str
    source: str
    vector: list[float]


@dataclass(frozen=True)
class SearchHit:
    document_id: str
    text: str
    source: str
    score: float
    knowledge_base_id: str = ""  # this and `metadata` are filled in by KnowledgeService
    metadata: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class TextPage:
    text: str  # headings as in Markdown
    number: int | None = None


class Reader(Protocol):
    @property
    def types(self) -> Mapping[str, str]:
        """Content type by ending, such as `.pdf`."""
        ...

    async def read(self, name: str, data: bytes) -> list[TextPage]:
        """Raises ValidationFailed for a file that cannot be read."""
        ...


@dataclass(frozen=True)
class Among:
    """Which documents count: those that fit the filter and that somebody in `groups` may read. Without groups, everybody's."""

    filter: tuple[Mapping[str, Any], ...] = ()  # all of them have to fit
    groups: Sequence[str] | None = None


EVERYTHING = Among()


class PassageSearch(Protocol):
    """The passages by their words, and which documents a search may look at."""

    async def replace(
        self,
        knowledge_base_id: str,
        document_id: str,
        items: Sequence[tuple[str, str]],
        language: str = "simple",
    ) -> None:
        """The passages of a document as (source, text), in place of those it had."""
        ...

    async def search(
        self,
        knowledge_base_ids: list[str],
        query: str,
        limit: int,
        language: str = "simple",
        among: Among = EVERYTHING,
    ) -> list[SearchHit]: ...
    async def documents(self, knowledge_base_ids: list[str], among: Among, most: int) -> list[str] | None:
        """Ids of those that `among` lets through, at most `most`; None when it lets all of them through."""
        ...

    async def visible(self, document_ids: list[str], among: Among) -> dict[str, tuple[str, dict[str, Any]]]:
        """Knowledge base and metadata of those that exist and may be seen."""
        ...

    async def around(self, hits: list[SearchHit], neighbours: int) -> list[SearchHit]:
        """The same passages with the ones before and after them. Hits that would overlap become one."""
        ...


@dataclass(frozen=True)
class RemoteFile:
    path: str
    version: str  # changes when the content does
    size: int | None = None
    address: str = ""


class DocumentSource(Protocol):
    async def files(self) -> list[RemoteFile]:
        """All of them. Must raise when it cannot see everything, because what is missing is deleted."""
        ...

    async def read(self, file: RemoteFile) -> bytes: ...
    async def close(self) -> None: ...


class VectorStore(Protocol):
    async def start(self, dimensions: int) -> None: ...
    async def upsert(self, chunks: list[Chunk]) -> None: ...
    async def search(
        self,
        knowledge_base_ids: list[str],
        vector: list[float],
        limit: int,
        documents: list[str] | None = None,
    ) -> list[SearchHit]:
        """Best match first, only from `documents` when they are named. What a score means depends on `vector.metric`."""
        ...

    async def delete(self, knowledge_base_id: str, document_id: str | None = None) -> None: ...
    async def ping(self) -> None: ...
    async def close(self) -> None: ...


class Embedder(Protocol):
    dimensions: int

    async def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        """`query` for what somebody asks, in place of what is searched: many models treat the two differently."""
        ...


class Reranker(Protocol):
    async def rerank(self, query: str, hits: list[SearchHit], limit: int) -> list[SearchHit]: ...
    async def close(self) -> None: ...


class ObjectStorage(Protocol):
    async def start(self) -> None: ...
    async def put(self, key: str, data: bytes, content_type: str) -> None: ...
    async def get(self, key: str) -> bytes:
        """Raises NotFound for a missing key."""
        ...

    async def delete(self, key: str) -> None: ...
    async def ping(self) -> None: ...
    async def close(self) -> None: ...


class SecretProvider(Protocol):
    async def get(self, reference: str) -> str: ...


# --- example system ---


class Messenger(Protocol):
    """Stands for any system your write tools change. Replace it with your own port.

    Raises ActionFailed when the system refuses, OutcomeUnknown when a write may have been applied.
    """

    async def send(self, user_id: str, to: str, text: str, idempotency_key: str) -> dict[str, Any]: ...
    async def find(self, user_id: str, idempotency_key: str) -> dict[str, Any] | None: ...


# --- agent runtime ---


@dataclass
class Exposure:
    """Whether a conversation has read text of strangers (`hitl.untrusted`). It is never forgotten."""

    seen: bool = False
    save: Callable[[], Awaitable[None]] | None = field(default=None, repr=False)

    async def note(self) -> None:
        """Called before the text arrives, so that nothing it says can happen without this being known."""
        if not self.seen:
            if self.save:
                await self.save()
            self.seen = True


class Waits(Exception):
    """The other system needs something from the user before it does anything. The operation has not happened."""


@dataclass
class RunContext:
    """Everything a tool may know about the run it belongs to. Never visible to the model."""

    run_id: str
    thread_id: str
    user_id: str
    agent_id: str
    attempt: int = 1
    ephemeral: bool = False
    knowledge_base_ids: tuple[str, ...] = ()
    knowledge: Mapping[str, Any] = field(default_factory=dict)  # how the agent searches them
    client_headers: Mapping[str, str] = field(
        default_factory=dict, repr=False
    )  # those the settings let through
    approvals: Mapping[str, str] = field(default_factory=dict)  # what the agent's definition says about them
    groups: tuple[str, ...] = ()  # of the user
    exposure: Exposure = field(default_factory=Exposure)
    lasting: bool = False  # it goes on without the process that claimed the run, as inside a workflow
    changes: Callable[[], Awaitable[None]] | None = (
        None  # to be called before a change that is not on the action ledger
    )
    lease: str | None = (
        None  # under which the run is executed; a process that lost it may not change anything
    )
    flow: Mapping[str, str] | None = (
        None  # the flow that an operator let go on in this run: id, name, call, request
    )


@dataclass(frozen=True)
class FlowPolicy:
    """How many operators it takes: off, one or two."""

    edit: str = "one"
    resume: str = "one"


@dataclass(frozen=True)
class PendingAction:
    interrupt_id: str
    position: int
    tool: str
    args: dict[str, Any]


@dataclass(frozen=True)
class Prepared:
    """What is needed to execute a run."""

    run: m.Run
    config: dict[str, Any]
    ctx: RunContext
    decisions: Decisions | None
    started: bool
    round: int  # how many decisions of the user it has had


class RunWorkflows(Protocol):
    """Executes agents outside of the process that claimed the run, see agent_runtime/workflows.py."""

    def execute(self, run: m.Run, round: int) -> AsyncIterator[RunEvent]: ...
    async def stop(self, run_id: str) -> None: ...
    async def forget(self, run_id: str, rounds: int) -> None:
        """Delete everything that is kept of it."""
        ...

    async def purge(self, before: datetime) -> None: ...


@dataclass(frozen=True)
class RunProbe:
    """Where a run stands according to its checkpoint."""

    started: bool
    finished: bool
    pending: list[PendingAction]
    output: str | None
    next: str = ""  # what follows, in words: `model`, or `tools: ` and their names


# interrupt id -> decisions, in the order the actions were requested
Decisions = dict[str, list[dict[str, Any]]]


class AuditSink(Protocol):
    """A place for a second copy of the audit trail. The same entry may come twice; its chain and seq tell."""

    async def write(self, entries: list[dict[str, Any]]) -> None:
        """Returns once they are kept. All are of one chain and in order."""
        ...

    async def close(self) -> None: ...


class AgentRuntime(Protocol):
    def validate(self, config: dict[str, Any], request: dict[str, Any] | None = None) -> dict[str, Any]:
        """Check an agent definition, alone or with `Run.request`, and return it with defaults filled in. Raises ValidationFailed."""
        ...

    def tools(self) -> list[dict[str, Any]]: ...
    async def probe(self, run: m.Run, config: dict[str, Any]) -> RunProbe: ...
    def execute(
        self,
        run: m.Run,
        config: dict[str, Any],
        ctx: RunContext,
        decisions: Decisions | None,
        resume: bool,
        one_step: bool = False,
    ) -> AsyncIterator[RunEvent]:
        """`one_step` ends it after the next answer of the model, or after the tools which that answer called."""
        ...

    async def settle(self, run: m.Run, config: dict[str, Any], results: dict[str, dict[str, str]]) -> None:
        """Answer tool calls that earlier runs of the thread left open. `results` maps call id to text."""
        ...

    async def state(self, thread_id: str, config: dict[str, Any]) -> dict[str, Any]: ...
    async def history(self, thread_id: str, config: dict[str, Any], limit: int) -> list[dict[str, Any]]: ...
    async def messages(self, thread_id: str, config: dict[str, Any]) -> list[dict[str, Any]]: ...
    async def branch(
        self, thread_id: str, run_id: str, target: str, config: dict[str, Any], before: bool = False
    ) -> bool:
        """Copy the conversation as it was at the end of a run to the new thread `target`. False when that is no longer kept."""
        ...

    async def delete_thread(self, thread_id: str) -> None: ...
    async def run_ended(self, run_id: str) -> None:
        """Release what was held for this run only."""
        ...

    async def files(self, user_id: str) -> dict[str, str]:
        """Text files agents keep for this user across conversations, by path."""
        ...

    async def delete_files(self, user_id: str) -> int: ...
    def flow_about(self, name: str) -> dict[str, Any]:
        """`engine`, and `editable`: the fields of its state that an operator may change. For one that is gone, none."""
        ...

    async def flow_state(self, flow: m.FlowRun) -> dict[str, Any]: ...
    async def flow_history(self, flow: m.FlowRun, limit: int) -> list[dict[str, Any]]:
        """Newest first: `at`, `next` (the steps that follow) and `state`."""
        ...

    async def flow_edit(self, flow: m.FlowRun, values: dict[str, Any], dry: bool = False) -> None:
        """Raises ValidationFailed for fields and values that are not allowed, Conflict if other steps would follow."""
        ...

    async def forget_flows(self, flows: Sequence[m.FlowRun]) -> None:
        """Delete what the engines keep of them."""
        ...

    async def purge_files(self, before: datetime) -> int:
        """Delete files under /memories/ that nobody has changed since."""
        ...


# --- keys ---


@dataclass(frozen=True)
class StoredKey:
    """A key that encrypts data, locked with another one."""

    name: str
    number: int
    wrapped: str
    wrapped_by: str  # such as aws:arn:aws:kms:…; what opens it, also after the settings name something else
    active_from: datetime  # from then on it encrypts, until a later one does


class KeyStore(Protocol):
    """Blocking: it is asked at the start and then now and then, from a thread."""

    def all(self) -> list[StoredKey]:
        """In the order of their numbers."""
        ...

    def add(self, key: StoredKey) -> bool:
        """False when the number is taken, so that of several processes one makes the key."""
        ...

    def replace(self, key: StoredKey, wrapped: str, wrapped_by: str) -> bool:
        """False when somebody else changed it in the meantime."""
        ...

    def close(self) -> None: ...


class KeyWrapper(Protocol):
    def wrap(self, key: bytes) -> tuple[str, str]:
        """The locked key, and the id of what can open it."""
        ...

    def unwrap(self, wrapped: str) -> bytes: ...


# --- telemetry ---


class Telemetry(Protocol):
    def run_finished(self, status: str, seconds: float | None, usage: dict[str, int]) -> None:
        """`seconds` is the time spent executing, without waiting for the user."""
        ...

    def tool_finished(self, tool: str, outcome: str) -> None: ...
    def actions_open(self, count: int) -> None:
        """Calls to other systems that still have no confirmed outcome."""
        ...

    def flows_held(self, count: int) -> None:
        """Flows that wait for an operator."""
        ...

    def job_handled(self, kind: str, outcome: str) -> None: ...
    def approval_decided(self, tool: str, decision: str) -> None: ...
    def sign_in_refused(self, method: str) -> None: ...
    def guard_decided(self, guard: str, place: str, verdict: str) -> None: ...
    async def score(self, run_id: str, score: int, comment: str | None) -> None: ...
    async def close(self) -> None: ...


class Speech(Protocol):
    @property
    def listens(self) -> bool: ...
    @property
    def speaks(self) -> bool: ...
    async def transcribe(
        self, name: str, data: bytes, content_type: str | None = None, language: str | None = None
    ) -> str: ...
    async def speak(
        self, text: str, voice: str | None = None, format: str | None = None
    ) -> AsyncIterator[bytes]: ...
    async def close(self) -> None: ...


class WebhookSender(Protocol):
    async def check_url(self, url: str) -> None:
        """Raises ValidationFailed when the URL is not an allowed destination."""
        ...

    async def send(self, url: str, body: bytes, headers: dict[str, str]) -> int: ...
