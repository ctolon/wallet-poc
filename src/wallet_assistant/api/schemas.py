from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints, model_validator

from wallet_assistant.config.settings import SearchChoice
from wallet_assistant.domain.models import ApprovalStatus, RunStatus

Slug = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$")]
Content = Annotated[str, StringConstraints(min_length=1, max_length=100_000)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


Group = Annotated[str, Field(min_length=1, max_length=200, pattern=r"^[^,*]+$")]
"""As the identity provider calls it. `*` and commas have a meaning of their own."""


class AgentCreate(Body):
    slug: Slug
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    config: dict[str, Any] = Field(description="See GET /v1/admin/tools for tool names")
    allowed_groups: list[Group] = Field(
        default=[], max_length=100, description="Who may use it; empty means everybody"
    )


class AgentPatch(Body):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    config: dict[str, Any] | None = Field(
        default=None, description="Only the given fields change; null resets one"
    )
    allowed_groups: list[Group] | None = Field(
        default=None, max_length=100, description="Takes effect for all versions at once"
    )


class Rollback(Body):
    version: int = Field(ge=1)


ImageRef = Annotated[str, Field(min_length=1, max_length=100_000_000)]


class Message(Body):
    role: Literal["user"] = "user"
    content: str = Field(default="", max_length=100_000)
    images: list[ImageRef] = Field(
        default=[], max_length=20, description="Ids from POST /v1/images, or data: URLs"
    )

    @model_validator(mode="after")
    def _says_something(self) -> Message:
        if not (self.content or self.images):
            raise ValueError("a message needs content or images")
        return self


class RunCreate(Body):
    input: Content | list[Message] = Field(description="Text, or a list of user messages")
    thread_id: str | None = Field(
        default=None, description="Continue a conversation; a new one starts when empty"
    )
    metadata: dict[str, str] = {}
    system_prompt: str | None = Field(
        default=None, min_length=1, max_length=20000,
        description="In place of the agent's own prompt, for this answer only. The ground rules still follow. Needs the scope `agents:write`",
    )  # fmt: skip

    def messages(self) -> list[dict[str, Any]]:
        return (
            [{"role": "user", "content": self.input}]
            if isinstance(self.input, str)
            else [m.model_dump() for m in self.input]
        )


class McpCallback(Body):
    url: str = Field(max_length=8000, description="The full address the sign-in service sent the browser to")


class McpKey(Body):
    key: SecretStr = Field(min_length=1, max_length=8000)


class McpPromptValues(Body):
    arguments: dict[str, str] = {}


class McpCompletion(McpPromptValues):
    argument: str
    value: str = ""


class McpResource(Body):
    uri: str = Field(max_length=4000)


class ApprovalDecision(Body):
    approval_id: str
    type: Literal["approve", "reject", "answer"]
    message: str | None = Field(
        default=None,
        max_length=4000,
        description="The answer to a question, or the reason for a rejection. A form (`args.form`) with several fields is answered with a JSON object",
    )


class Resume(Body):
    decisions: list[ApprovalDecision] = Field(min_length=1)
    mode: Literal["async", "wait", "stream"] = "async"


class ThreadCreate(Body):
    agent_id: str = Field(description="Agent id or slug")
    title: str | None = Field(default=None, max_length=200)
    metadata: dict[str, str] = {}


class ThreadBranch(Body):
    run_id: str = Field(description="The last answer that the new conversation keeps")
    before: bool = Field(
        default=False, description="Leave this run out as well, to ask its question again in other words"
    )


class ThreadPatch(Body):
    title: str | None = Field(default=None, max_length=200)
    metadata: dict[str, str] | None = None


class FeedbackCreate(Body):
    score: Literal[-1, 0, 1]
    comment: str | None = Field(default=None, max_length=2000)


class Chunks(Body):
    """Empty values are those of `knowledge.chunks`."""

    size: int | None = Field(default=None, ge=200, le=4000)
    overlap: int | None = Field(default=None, ge=0, le=1000)
    by_headings: bool | None = None


Metadata = Annotated[
    dict[Annotated[str, Field(pattern=r"^[\w.-]{1,64}$")], bool | int | float | str | list[str]],
    Field(max_length=50),
]


class KnowledgeBaseSearch(Body):
    """How this knowledge base is searched. Empty values are those of `knowledge`."""

    search: Literal["hybrid", "vector", "words"] | None = Field(
        default=None, description="A change needs `reindex`"
    )
    language: str | None = Field(
        default=None,
        pattern=r"^[a-z_]{1,40}$",
        description="Of its documents, for the search by words. A change needs `reindex`",
    )
    words_weight: float | None = Field(default=None, ge=0, le=1)
    fusion: Literal["rank", "score"] | None = None
    rank_constant: int | None = Field(default=None, ge=1, le=1000)
    min_score: float | None = None
    neighbours: int | None = Field(default=None, ge=0, le=3)


class KnowledgeBaseCreate(Body):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    allowed_groups: list[Group] = Field(
        default=[], max_length=100, description="Whose questions it answers; empty means everybody's"
    )
    chunks: Chunks = Chunks()
    search: KnowledgeBaseSearch = KnowledgeBaseSearch()


class KnowledgeBasePatch(Body):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    allowed_groups: list[Group] | None = Field(default=None, max_length=100)
    chunks: Chunks | None = None
    search: KnowledgeBaseSearch | None = None


class Reindexed(BaseModel):
    documents: int


class SourceOut(BaseModel):
    name: str
    type: str | None
    status: Literal["new", "queued", "running", "ready", "failed"]
    error: str | None
    every_minutes: int | None
    last_sync_at: datetime | None
    counts: dict[str, int] = Field(
        description="added, updated, removed, unchanged and skipped in the last sync"
    )
    problems: list[str] = Field(description="The first files that were left out, and why")
    knowledge_base_id: str | None


class DocumentCreate(Body):
    file_id: str
    metadata: Metadata = Field(default={}, description="For filters")
    allowed_groups: list[Group] = Field(
        default=[],
        max_length=100,
        description="Who gets to see it; empty means everybody who may read the knowledge base",
    )


class DocumentPatch(Body):
    metadata: Metadata | None = Field(default=None, description="Replaces all of it")
    allowed_groups: list[Group] | None = Field(default=None, max_length=100)


class SearchRequest(Body):
    query: str = Field(min_length=1, max_length=2000)
    limit: int = Field(default=5, ge=1, le=50)
    filter: dict[str, Any] = Field(
        default={}, description='By metadata, filename, source and path, such as {"year": {"gte": 2025}}'
    )
    options: SearchChoice = Field(default=SearchChoice(), description="Replaces settings for this search")
    groups: list[str] | None = Field(
        default=None, max_length=100, description="Find only what somebody in these groups may read"
    )


class ApiKeyCreate(Body):
    name: str = Field(min_length=1, max_length=200)
    scopes: list[str] = Field(min_length=1)
    groups: list[str] = Field(
        default=[],
        max_length=100,
        description="What it may use, and hand on with X-User-Groups; `*` is every group",
    )
    expires_at: datetime | None = None


class ApiKeyRotate(Body):
    grace_seconds: int = Field(default=3600, ge=0, le=604800)


class WebhookCreate(Body):
    url: str = Field(max_length=2000)
    events: list[str] = Field(min_length=1)


# --- responses ---


class Page[T](BaseModel):
    data: list[T]
    next_cursor: str | None = Field(description="Pass as `cursor` for the next page; null on the last one")


class Listing[T](BaseModel):
    data: list[T]


FlowStatus = Literal["running", "waiting", "held", "completed", "failed", "cancelled"]


class FlowOut(BaseModel):
    id: str
    name: str
    engine: str
    status: FlowStatus = Field(description="`waiting`: for the user. `held`: for an operator")
    reason: str | None = Field(
        description="Why it is held: outcome_unknown, arguments_changed, action_unresolved or run_failed"
    )
    thread_id: str
    run_id: str = Field(description="The newest run that worked on it")
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None


class FlowStep(BaseModel):
    step: str
    at: datetime


class FlowAction(BaseModel):
    call: str
    tool: str
    status: str = Field(description="`pending` and `unknown` have to be settled before the flow goes on")
    result: dict[str, Any] | None
    created_at: datetime
    changed: bool = Field(description="The step asked for something else when it ran again")


class FlowUnresolved(BaseModel):
    call: str
    tool: str
    why: str


class FlowProposalOut(BaseModel):
    id: str
    flow_id: str
    kind: Literal["edit", "resume"]
    data: dict[str, Any]
    status: Literal["pending", "approved", "rejected"]
    created_at: datetime


class FlowDetail(FlowOut):
    steps: list[FlowStep]
    state: dict[str, Any] = Field(default={}, description="Personal data is masked")
    editable: list[str] = []
    actions: list[FlowAction] = []
    unresolved: list[FlowUnresolved] = Field(default=[], description="What keeps the flow from going on")
    warnings: list[str] = Field(default=[], description="What was done already")
    proposals: list[FlowProposalOut] = []


class FlowHistoryEntry(BaseModel):
    at: datetime
    next: list[str]
    state: dict[str, Any] = {}


class FlowReason(Body):
    reason: str = Field(min_length=1, max_length=2000, description="For the audit log")


class FlowEdit(FlowReason):
    values: dict[str, Any] = Field(min_length=1)


class FlowSettle(Body):
    status: Literal["succeeded", "failed", "accept"]
    note: str = Field(
        min_length=1, max_length=2000, description="How you know, such as the reference in the other system"
    )
    result: dict[str, Any] | None = Field(
        default=None, description="What the other system would have answered. The step goes on with it"
    )


class FlowChanged(BaseModel):
    run_id: str | None = Field(default=None, description="The run in which it goes on")
    proposal: FlowProposalOut | None = Field(default=None, description="Waits for a second person")


class RunError(BaseModel):
    code: str
    message: str


class Source(BaseModel):
    source: str
    document_id: str
    text: str


class ApprovalOut(BaseModel):
    id: str
    run_id: str
    thread_id: str
    tool: str
    args: dict[str, Any]
    summary: str = Field(description="Built from the arguments, never from the model's text")
    allowed_decisions: list[Literal["approve", "reject", "answer"]] = Field(
        description="`answer` for a question of the agent (tool `ask_user`) and for a tool that the client runs, with the text or the result in `message`"
    )
    status: ApprovalStatus
    expires_at: datetime
    created_at: datetime


class RunSummary(BaseModel):
    id: str
    thread_id: str
    agent_id: str
    status: RunStatus
    output: str | None
    error: RunError | None
    usage: dict[str, int]
    sources: list[Source]
    created_at: datetime
    finished_at: datetime | None


class RunOut(RunSummary):
    agent_version: int
    metadata: dict[str, Any]
    started_at: datetime | None
    approvals: list[ApprovalOut] = Field(description="Operations waiting for the user")


class ThreadOut(BaseModel):
    id: str
    agent_id: str
    title: str | None
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class ArtifactOut(BaseModel):
    id: str
    thread_id: str
    path: str
    content_type: str
    size: int
    created_at: datetime
    updated_at: datetime


class MessageOut(BaseModel):
    id: str | None
    role: str
    content: str
    run_id: str | None
    images: list[ImageInfo] = []


class ImageInfo(BaseModel):
    id: str = Field(description="For GET /v1/images/{id}")
    content_type: str


class ImageOut(ImageInfo):
    size: int
    created_at: datetime


class Transcription(BaseModel):
    text: str


class SpeechRequest(BaseModel):
    """OpenAI's request. Other fields are accepted and ignored: the model is a setting."""

    input: str = Field(min_length=1, max_length=100_000)
    voice: str | None = Field(default=None, max_length=200)
    response_format: Literal["mp3", "opus", "aac", "flac", "wav"] | None = None


class Capabilities(BaseModel):
    images: bool
    image_types: list[str]
    max_image_mb: float
    transcription: bool
    speech: bool
    artifacts: bool = Field(description="Agents may leave files for the user, see /v1/artifacts")
    debug: bool = Field(description="The user may see the steps of a run, as `trace.*` events")


class AgentOut(BaseModel):
    id: str
    slug: str
    name: str
    description: str
    allowed_groups: list[str]
    version: int
    created_at: datetime
    updated_at: datetime


class AgentDetail(AgentOut):
    config: dict[str, Any]


class AgentVersionOut(BaseModel):
    version: int
    config: dict[str, Any]
    created_by: str
    created_at: datetime


class FeedbackOut(BaseModel):
    id: str
    run_id: str
    score: int
    comment: str | None
    created_at: datetime


class MemoryOut(BaseModel):
    id: str
    kind: str = Field(description="fact, episode or procedure")
    text: str
    created_at: datetime


class MemorySwitch(Body):
    on: bool = Field(
        description="false: agents neither read nor write notes, files under /memories/ and earlier conversations"
    )


class KnowledgeBaseOut(BaseModel):
    id: str
    name: str
    description: str
    allowed_groups: list[str]
    chunks: dict[str, Any]
    search: dict[str, Any]
    created_at: datetime


class DocumentOut(BaseModel):
    id: str
    knowledge_base_id: str
    file_id: str
    filename: str
    metadata: dict[str, Any]
    allowed_groups: list[str]
    status: Literal["queued", "running", "ready", "failed"]
    error: str | None
    chunks: int
    source: str | None = Field(description="The document source it came from; null for an upload")
    path: str | None
    created_at: datetime


class FileOut(BaseModel):
    id: str
    filename: str
    content_type: str
    size: int
    sha256: str
    created_at: datetime


class SearchHitOut(BaseModel):
    document_id: str
    knowledge_base_id: str
    source: str
    text: str
    score: float
    metadata: dict[str, Any]


class ApiKeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    scopes: list[str]
    groups: list[str]
    expires_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class ApiKeyCreated(ApiKeyOut):
    key: str = Field(description="Shown only once")


class AuditEntry(BaseModel):
    seq: int
    id: str
    created_at: datetime
    actor: str
    action: str
    resource: str
    detail: dict[str, Any]
    hash: str


class UsageRow(BaseModel):
    day: datetime
    agent_id: str
    status: RunStatus
    runs: int
    input_tokens: int
    output_tokens: int


class Usage(BaseModel):
    since: datetime
    until: datetime
    data: list[UsageRow]


class ModelInfo(BaseModel):
    provider: str
    model: str


class FeatureInfo(BaseModel):
    features: dict[str, bool]
    backends: dict[str, str]
    models: dict[str, ModelInfo]


class ToolInfo(BaseModel):
    name: str
    description: str
    writes: bool
    requires_approval: bool


class WebhookOut(BaseModel):
    id: str
    url: str
    events: list[str]
    created_at: datetime


class WebhookCreated(WebhookOut):
    secret: str = Field(description="Shown only once")


# --- OpenAI compatibility ---


class ChatMessage(BaseModel):
    role: Literal["system", "developer", "user", "assistant", "tool"]
    content: str | list[dict[str, Any]] | None = None


class ChatCompletion(BaseModel):
    """The supported part of OpenAI's request. Unknown sampling options are accepted and ignored."""

    model: str
    messages: list[ChatMessage] = Field(min_length=1)
    stream: bool = False
    stream_options: dict[str, Any] | None = None
    tools: list[Any] | None = None
    n: int | None = None
    response_format: dict[str, Any] | None = None


class ResponseCreate(BaseModel):
    """The supported part of OpenAI's request. Unknown sampling options are accepted and ignored."""

    model: str
    input: str | list[dict[str, Any]]
    instructions: str | None = None
    previous_response_id: str | None = None
    conversation: str | dict[str, Any] | None = None
    store: bool = True
    background: bool = False
    stream: bool = False
    tools: list[dict[str, Any]] | None = None
    tool_choice: str | dict[str, Any] | None = None
    text: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None


class ScheduleCreate(BaseModel):
    agent: str = Field(description="Agent id or slug")
    cron: str = Field(
        default="", description="Five fields: minute hour day month weekday", examples=["0 9 * * 1-5"]
    )
    at: datetime | None = Field(default=None, description="Instead of cron: once, at this time")
    timezone: str = Field(default="UTC", examples=["Europe/Istanbul"])
    input: str = Field(min_length=1, max_length=16000)


class SchedulePatch(BaseModel):
    enabled: bool


class ScheduleOut(BaseModel):
    id: str
    agent_id: str
    cron: str
    timezone: str
    input: str
    next_run_at: datetime
    enabled: bool
    last_run_id: str | None
    last_error: str | None
    confirmed_at: datetime
    created_at: datetime


class ConfigRollback(Body):
    version: int = Field(ge=0)


class SkillFiles(Body):
    files: dict[str, str] = Field(
        min_length=1, max_length=200, description="Text by path, such as SKILL.md or scripts/check.py"
    )
