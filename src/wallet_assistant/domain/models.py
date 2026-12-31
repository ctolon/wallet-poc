"""Entities. Plain dataclasses with no framework or storage knowledge."""

from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any


def now() -> datetime:
    return datetime.now(UTC)


def new_id() -> str:
    """UUIDv7: time ordered, so it indexes and paginates well."""
    ms = int(time.time() * 1000)
    raw = bytearray(ms.to_bytes(6, "big") + os.urandom(10))
    raw[6] = (raw[6] & 0x0F) | 0x70
    raw[8] = (raw[8] & 0x3F) | 0x80
    return str(uuid.UUID(bytes=bytes(raw)))


def args_hash(tool: str, args: dict[str, Any]) -> str:
    """Fingerprint of a call. Numbers and text hash alike because models send them as either."""

    def plain(v: Any) -> Any:
        if isinstance(v, dict):
            return {k: plain(x) for k, x in v.items() if x not in (None, "")}
        if isinstance(v, list | tuple):
            return [plain(x) for x in v]
        return str(v)

    body = json.dumps([tool, plain(args)], sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode()).hexdigest()


class Scope(StrEnum):
    CHAT = "chat"
    ACT_AS = "act_as"
    AGENTS_READ = "agents:read"
    AGENTS_WRITE = "agents:write"
    KNOWLEDGE_READ = "knowledge:read"
    KNOWLEDGE_WRITE = "knowledge:write"
    FLOWS_READ = "flows:read"
    FLOWS_WRITE = "flows:write"
    ADMIN = "admin"


EVERY_GROUP = "*"


def allowed(groups: Iterable[str], needed: Iterable[str]) -> bool:
    """Whether somebody in `groups` may use what is kept for the groups `needed`. Nothing needed: everybody."""
    needed, groups = set(needed), set(groups)
    return not needed or EVERY_GROUP in groups or not needed.isdisjoint(groups)


@dataclass(frozen=True)
class Principal:
    subject: str
    kind: str  # api_key | jwt | oidc | oauth2 | basic | anonymous
    scopes: frozenset[str]
    user_id: str | None = None
    client_headers: dict[str, str] = field(
        default_factory=dict, repr=False, compare=False
    )  # to pass on, see application/client_headers.py
    groups: frozenset[str] | None = None
    """None: nothing was said about them, so an administrator is in all of them and everybody else in none."""

    def has(self, scope: str) -> bool:
        return scope in self.scopes or Scope.ADMIN in self.scopes

    @property
    def member_of(self) -> list[str]:
        if self.groups is not None:
            return sorted(self.groups)
        return [EVERY_GROUP] if Scope.ADMIN in self.scopes else []


@dataclass
class Agent:
    slug: str
    name: str
    description: str = ""
    allowed_groups: list[str] = field(
        default_factory=list
    )  # empty: everybody. Not part of a version, so a rollback opens nothing
    version: int = 1
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)
    updated_at: datetime = field(default_factory=now)
    deleted_at: datetime | None = None


@dataclass
class AgentVersion:
    agent_id: str
    version: int
    config: dict[str, Any]
    created_by: str
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class Thread:
    user_id: str
    agent_id: str
    title: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    ephemeral: bool = False
    exposed: bool = False  # it has read text of strangers, see hitl.untrusted
    branched_from: str | None = None  # the conversation whose images it may still show
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)
    updated_at: datetime = field(default_factory=now)


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    INTERRUPTED = "interrupted"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"

    @property
    def terminal(self) -> bool:
        return self not in ACTIVE_STATUSES


ACTIVE_STATUSES = (RunStatus.QUEUED, RunStatus.RUNNING, RunStatus.INTERRUPTED)

RUN_TRANSITIONS: dict[RunStatus, frozenset[RunStatus]] = {
    RunStatus.QUEUED: frozenset({RunStatus.RUNNING, RunStatus.CANCELLED, RunStatus.FAILED}),
    RunStatus.RUNNING: frozenset(
        {RunStatus.QUEUED, RunStatus.INTERRUPTED, RunStatus.SUCCEEDED, RunStatus.FAILED, RunStatus.CANCELLED}
    ),
    RunStatus.INTERRUPTED: frozenset({RunStatus.QUEUED, RunStatus.CANCELLED, RunStatus.EXPIRED}),
}


def can_transition(src: RunStatus, dst: RunStatus) -> bool:
    return dst in RUN_TRANSITIONS.get(src, frozenset())


@dataclass
class Run:
    thread_id: str
    agent_id: str
    agent_version: int
    user_id: str
    input: list[dict[str, Any]]
    status: RunStatus = RunStatus.QUEUED
    output: str | None = None
    error: dict[str, Any] | None = None
    usage: dict[str, int] = field(default_factory=dict)
    sources: list[dict[str, Any]] = field(default_factory=list)  # passages the answer is based on
    metadata: dict[str, Any] = field(default_factory=dict)
    ephemeral: bool = False
    client_headers: dict[str, str] | None = field(default=None, repr=False)  # only until the run ends
    system_prompt: str | None = field(
        default=None, repr=False
    )  # in place of the agent's own, for this answer
    request: dict[str, Any] | None = field(
        default=None, repr=False
    )  # `schema` of the answer, `tools` of the client, `echo` for the client
    groups: list[str] = field(default_factory=list)  # of the user when the run was started
    token_limit: int | None = None  # set aside for it, see `quota.tokens_per_run`
    cancel_requested: bool = False
    attempt: int = 0
    lease_owner: str | None = None
    lease_until: datetime | None = None
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)
    started_at: datetime | None = None
    finished_at: datetime | None = None


ASK_USER = "ask_user"  # the tool with which an agent asks the user a question
CLIENT = "client"  # where a tool is from that the client runs


class ApprovalStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CONSUMED = "consumed"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


@dataclass
class Approval:
    """One tool call waiting for the user's decision, or a question waiting for an answer."""

    run_id: str
    thread_id: str
    user_id: str
    interrupt_id: str
    position: int
    tool: str
    args: dict[str, Any]
    args_hash: str
    summary: str
    allowed_decisions: list[str]
    expires_at: datetime
    status: ApprovalStatus = ApprovalStatus.PENDING
    message: str | None = None
    decided_by: str | None = None
    decided_at: datetime | None = None
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class ToolExecution:
    """Ledger entry written before a state-changing call leaves the system. `id` is the idempotency key."""

    id: str
    run_id: str
    user_id: str
    tool: str
    args_hash: str
    status: str = "pending"  # pending | waiting (nothing was sent yet, the other system asked something) | succeeded | failed | unknown
    result: dict[str, Any] | None = None
    operation: str | None = None  # what it does; tools that do the same share it
    target_hash: str | None = None  # whom or what it is aimed at; None stands for everything
    flow_id: str | None = None
    created_at: datetime = field(default_factory=now)
    finished_at: datetime | None = None


@dataclass
class FlowRun:
    """One execution of a graph flow. It outlives the run it began in, because an operator may take it up again."""

    id: str
    user_id: str
    thread_id: str
    run_id: str  # the newest one that worked on it
    call: str  # the tool call it answers
    name: str
    engine: str  # pydantic_graph | langgraph
    data: dict[str, Any] = field(default_factory=dict)  # see agent_runtime/flows/base.py
    status: str = "running"  # running | waiting (for the user) | held (for an operator) | completed | failed | cancelled
    reason: str | None = None  # why it is held, as the code of an error
    edits: int = 0
    created_at: datetime = field(default_factory=now)
    updated_at: datetime = field(default_factory=now)
    finished_at: datetime | None = None


@dataclass
class FlowProposal:
    """What one operator wants to do and another one has to approve, see flows.operator."""

    flow_id: str
    kind: str  # edit | resume
    data: dict[str, Any]
    version: str  # of the flow; once it changes, the proposal is void
    proposed_by: str
    status: str = "pending"  # pending | approved | rejected
    decided_by: str | None = None
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)
    decided_at: datetime | None = None


@dataclass
class OutboxMessage:
    kind: str
    ref_id: str
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class ApiKey:
    name: str
    prefix: str
    key_hash: str
    scopes: list[str]
    expires_at: datetime | None = None
    groups: list[str] = field(default_factory=list)
    revoked_at: datetime | None = None
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class AuditLog:
    actor: str
    action: str
    resource: str
    detail: dict[str, Any]
    seq: int = 0
    chain: int = 0
    prev_hash: str = ""
    hash: str = ""
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)

    def compute_hash(self) -> str:
        body = [
            self.seq,
            self.id,
            self.created_at.astimezone(UTC).isoformat(),
            self.actor,
            self.action,
            self.resource,
            self.detail,
            *([self.chain] if self.chain else []),  # entries from before there were several keep their hash
        ]
        return hashlib.sha256((self.prev_hash + json.dumps(body, sort_keys=True)).encode()).hexdigest()


@dataclass
class AuditCopied:
    """How much of a chain has a copy elsewhere. The id is the number of the chain."""

    id: str
    seq: int
    created_at: datetime = field(default_factory=now)


@dataclass
class Memory:
    user_id: str
    text: str
    kind: str = "fact"  # or episode, procedure
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class MemoryOff:
    """A user who wants no memory. The id is that of the user."""

    id: str
    created_at: datetime = field(default_factory=now)


@dataclass
class RunVector:
    """The meaning of one question and its answer, for the search in earlier conversations."""

    run_id: str
    user_id: str
    model: str
    vector: str
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class ConversationMessage:
    """From one conversation of a user to another."""

    user_id: str
    from_thread: str
    to_thread: str
    text: str
    hops: int
    """How many messages led to this one, itself included."""
    delivered_at: datetime | None = None
    run_id: str | None = None
    """The run that got it."""
    groups: list[str] = field(default_factory=list)
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class LiveVersion:
    """One version of something that was changed while the application ran: `settings`, or `skill:<name>`."""

    name: str
    version: int
    value: dict[str, Any]
    author: str
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class Schedule:
    """Starts a run for a user at the times of a cron expression."""

    user_id: str
    agent_id: str
    cron: str
    timezone: str
    input: str
    next_run_at: datetime
    enabled: bool = True
    last_run_id: str | None = None
    last_error: str | None = None
    groups: list[str] = field(
        default_factory=list
    )  # of the user when it was made or confirmed; nobody can be asked later
    confirmed_at: datetime = field(default_factory=now)  # by the user, who made it or switched it on again
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class Feedback:
    run_id: str
    user_id: str
    score: int
    comment: str | None = None
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class KnowledgeBase:
    name: str
    description: str = ""
    allowed_groups: list[str] = field(
        default_factory=list
    )  # empty: everybody who may use an agent that has it
    chunks: dict[str, Any] = field(default_factory=dict)  # what differs from knowledge.chunks
    search: dict[str, Any] = field(default_factory=dict)  # and from the way it is searched
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class SpentTokens:
    """What the runs of a deleted conversation had used, so that deleting does not refill the quota. Kept for a day."""

    user_id: str
    tokens: int
    created_at: datetime
    id: str = field(default_factory=new_id)


@dataclass
class Image:
    """A picture somebody sent. `data` is base64."""

    user_id: str
    content_type: str
    size: int
    data: str = field(repr=False)
    thread_id: str | None = None  # empty until a message names it
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class Artifact:
    """A file that an agent made for the user. Its bytes are in the file storage."""

    user_id: str
    thread_id: str
    path: str  # below /artifacts
    content_type: str
    size: int
    updated_at: datetime = field(default_factory=now)
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)

    @property
    def storage_key(self) -> str:
        return f"artifacts/{self.id}"


@dataclass
class SkillProposal:
    """A skill that an agent wrote. It counts only once an administrator has approved it."""

    user_id: str
    agent_id: str
    name: str
    text: str  # the whole SKILL.md
    status: str = "pending"  # pending | approved | rejected
    decided_by: str | None = None
    decided_at: datetime | None = None
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class StoredFile:
    owner: str
    filename: str
    content_type: str
    size: int
    sha256: str
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)

    @property
    def storage_key(self) -> str:
        return f"files/{self.id}"


@dataclass
class Document:
    """A file being indexed into a knowledge base."""

    knowledge_base_id: str
    file_id: str
    filename: str
    status: str = "queued"  # queued | running | ready | failed
    error: str | None = None
    chunks: int = 0
    source: str | None = None  # the document source it came from, with its path and version there
    path: str | None = None
    version: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)  # what a search can filter by
    allowed_groups: list[str] = field(
        default_factory=list
    )  # empty: everybody who may read the knowledge base
    attempt: int = 0
    lease_owner: str | None = None
    lease_until: datetime | None = None
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class SourceState:
    id: str  # its name in knowledge.sources
    status: str = "new"  # new | queued | running | ready | failed
    error: str | None = None
    counts: dict[str, int] = field(default_factory=dict)  # of the last sync
    problems: list[str] = field(default_factory=list)  # files that were left out, and why
    last_sync_at: datetime | None = None
    knowledge_base_id: str | None = None
    lease_owner: str | None = None
    lease_until: datetime | None = None
    created_at: datetime = field(default_factory=now)


@dataclass
class Credential:
    """What a user has connected: tokens, keys, and sign-ins that are under way."""

    id: str
    user_id: str  # empty while nobody is known
    value: str = field(repr=False)
    expires_at: datetime | None = None
    created_at: datetime = field(default_factory=now)

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= now()


@dataclass
class Webhook:
    url: str
    events: list[str]
    secret: str
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class WebhookDelivery:
    webhook_id: str
    event: str
    payload: dict[str, Any]
    status: str = "queued"  # queued | running | delivered | failed
    attempt: int = 0
    response_status: int | None = None
    lease_owner: str | None = None
    lease_until: datetime | None = None
    id: str = field(default_factory=new_id)
    created_at: datetime = field(default_factory=now)


@dataclass
class IdempotencyRecord:
    id: str  # hash of caller, path and key
    request_hash: str
    status_code: int | None = None
    body: str | None = None
    run_id: str | None = None
    user_id: str | None = None
    created_at: datetime = field(default_factory=now)
