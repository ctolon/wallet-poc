"""What an agent definition may contain. Definitions choose from what the code offers; they never carry code."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from wallet_assistant.application.knowledge import check_filter
from wallet_assistant.config.settings import SearchChoice
from wallet_assistant.domain.errors import ValidationFailed


class FilePermission(BaseModel):
    """The first matching rule decides. `interrupt` asks the user."""

    model_config = ConfigDict(extra="forbid")

    operations: list[Literal["read", "write"]] = Field(min_length=1, description="What the rule is about")
    paths: list[str] = Field(min_length=1, description="Such as /memories/**")
    mode: Literal["allow", "deny", "interrupt"] = Field(default="allow", description="What happens then")


class SubagentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_-]{1,40}$", description="What the main agent calls it")
    description: str = Field(
        min_length=1, max_length=1000, description="Tells the main agent when to delegate"
    )
    system_prompt: str = Field(min_length=1, max_length=20000, description="Its own prompt")
    tools: list[str] = Field(default=[], description="Names of tools")
    model: str | None = Field(default=None, description="Model alias; the main agent's model when empty")
    skills: list[str] = Field(default=[], description="Names of skills")


class KnowledgeUse(SearchChoice):
    filter: dict[str, Any] = Field(
        default={}, description='Only documents that fit, such as `{"team": "sales", "year": {"gte": 2025}}`'
    )
    filter_fields: list[str] = Field(
        default=[], description="Fields of the metadata by which the model may narrow a search further"
    )

    @model_validator(mode="after")
    def _fits(self) -> KnowledgeUse:
        try:
            check_filter(self.filter)
        except ValidationFailed as e:
            raise ValueError(e.message) from None
        return self


class AgentConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    system_prompt: str = Field(
        min_length=1, max_length=20000, description="May be a Jinja template, see harness.md"
    )
    model: str | None = Field(
        default=None, description="Model alias from llm.models; the default model when empty"
    )
    fallback_models: list[str] = Field(
        default=[], description="Tried in this order when a model does not answer"
    )
    temperature: float | None = Field(default=None, ge=0, le=2, description="Not together with `thinking`")
    thinking: Literal["low", "medium", "high"] | None = Field(
        default=None,
        description="How much `model` and `fallback_models` think before they answer. They must support it, and max_tokens must leave room",
    )
    tools: list[str] = Field(default=[], description="Names of tools")
    flow: str | None = Field(
        default=None,
        description="Name of a graph flow that answers in place of the model. system_prompt and the model settings then count for the steps that ask the model",
    )
    knowledge_base_ids: list[str] = Field(default=[], description="Where `search_knowledge` looks")
    knowledge: KnowledgeUse = Field(default=KnowledgeUse(), description="How it looks there")
    # --- delegation ---
    subagents: list[SubagentConfig] = Field(default=[], description="Specialists the agent can hand work to")
    general_purpose_subagent: bool = Field(
        default=False, description="Adds a copy of the agent for long side tasks, with a context of its own"
    )
    max_delegations: int = Field(default=10, ge=1, le=100, description="Tasks for subagents in one run")
    max_parallel_delegations: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="How many of them work at the same time; agents.max_parallel_delegations when empty",
    )
    delegation_scripts: bool = Field(
        default=False,
        description="The agent may also write a script that starts many subagents and combines what they find. Only with subagents that read and never ask the user",
    )
    # --- planning, files, skills, code ---
    planning: bool = Field(default=False, description="Lets the agent keep a to-do list for the conversation")
    files: Literal["none", "scratch", "persistent"] = Field(
        default="none",
        description="scratch: files that live with the conversation. persistent: also /memories/, kept per user",
    )
    artifacts: bool = Field(
        default=False,
        description="Adds /artifacts, for files that are results: they are in the file storage, and the user can list and download them. Needs files or the sandbox",
    )
    knowledge_files: bool = Field(
        default=False,
        description="Adds /knowledge, which holds the documents of knowledge_base_ids as text that can only be read. Needs files or the sandbox",
    )
    file_permissions: list[FilePermission] = Field(
        default=[], description="Which paths may be read and written"
    )
    approvals: dict[str, Literal["ask", "skip"]] = Field(
        default={},
        description="By tool name or pattern, as in hitl.tools: ask for more calls, or skip some if hitl.agents_may_skip allows it",
    )
    long_term_memory: bool = Field(
        default=False,
        description="Loads /memories/AGENTS.md into every conversation; the agent keeps it up to date itself",
    )
    skills: list[str] = Field(default=[], description="Folders in src/wallet_assistant/skills")
    code_interpreter: list[Literal["python", "javascript"]] = Field(
        default=[],
        description="Languages the agent may write for calculations; its code has no network and no files",
    )
    code_tools: list[str] = Field(
        default=[],
        description="Tools that only read; the agent calls them from code, many in one step, instead of directly",
    )
    sandbox: bool = Field(default=False, description="Shell commands in an isolated machine per conversation")
    allowed_commands: list[str] = Field(
        default=[], description="Programs the agent may start in the sandbox; every one when empty"
    )
    denied_commands: list[str] = Field(
        default=[], description="Programs the agent may not start in the sandbox"
    )
    guards: list[str] = Field(
        default=[],
        description="Names from guardrails.models that also judge this agent, besides those for all",
    )

    # --- answers ---
    response_schema: dict[str, Any] | None = Field(
        default=None, description="JSON Schema with a `title`; the output is then JSON that follows it"
    )
    rubric: str | None = Field(
        default=None,
        max_length=5000,
        description="A second model call checks the answer against this and asks for a revision",
    )
    max_revisions: int = Field(default=2, ge=1, le=10, description="With `rubric`")

    # --- context ---
    context: list[str] = Field(
        default=[], description="Sources in agent_runtime/context/own/ that the model is told about"
    )
    summarize_at_tokens: int | None = Field(
        default=None,
        ge=1000,
        description="Summarise the conversation at this length; `agents.summarize_at_tokens` when empty",
    )
    summary_model: str | None = Field(
        default=None,
        description="Name from llm.models that writes the summaries; `agents.summary_model` when empty",
    )
    compact_tool: bool = Field(
        default=False, description="Lets the agent summarise the conversation when it sees fit"
    )
    clear_tool_results_at_tokens: int | None = Field(
        default=None,
        ge=1000,
        description="Drop old tool results from the context at this length, before summarising",
    )
    tool_search: bool = Field(
        default=False, description="For many tools: the agent looks up the ones it needs"
    )

    # --- optional parts, see docs/harness.md ---
    judge_model: str | None = Field(
        default=None,
        description="Name from llm.models for the judges and the router below; the agent's own model when empty",
    )
    scan_tool_results: bool = Field(
        default=False, description="Withholds tool results that look like instructions to the agent"
    )
    judge_calls: list[str] = Field(
        default=[],
        description="Tools whose calls a second model checks first; it blocks the risky ones. Comes before the user's approval and does not replace it",
    )
    judge_question: str | None = Field(
        default=None,
        max_length=2000,
        description="What the second model is asked, so that yes means block; a general question about harm when empty",
    )
    routes: dict[str, str] = Field(
        default={},
        description="Models to choose from for each answer: name from llm.models and when to take it. The first is used when the choice fails",
    )
    advisor: str | None = Field(
        default=None, description="Name from llm.models of a stronger model that the agent may ask for advice"
    )
    adaptive_thinking: bool = Field(
        default=False,
        description="Thinks harder after a question or a failure than after a tool that simply worked",
    )
    tell_budget: bool = Field(default=False, description="Tells the model how many calls and tokens are left")
    repair_calls: bool = Field(
        default=False, description="Repairs broken JSON in tool calls, which small models produce"
    )
    watch_every: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="After so many model calls a second model looks at the work and corrects the course",
    )
    watch_instructions: str | None = Field(
        default=None, max_length=5000, description="What it pays attention to"
    )
    reminders: list[str] = Field(default=[], description="Said again to the model during long work")
    remind_every: int = Field(default=10, ge=1, le=100, description="Model calls between two reminders")
    work_log: bool = Field(
        default=False,
        description="Records every tool result in full, also after a summary, and lets the agent search the record",
    )
    stale_files: bool = Field(
        default=False, description="Tells the agent when a file it has read was changed since"
    )
    plan_mode: bool = Field(
        default=False,
        description="The agent first plans without changing anything, and begins once the user has approved the plan",
    )
    background_tools: list[str] = Field(
        default=[], description="Slow tools that only read; the agent goes on while they run"
    )
    writes_capabilities: bool = Field(
        default=False,
        description="The agent writes parts of itself in Python, which run in this process from the next answer on. Needs features.agent_code, files: none and no sandbox",
    )
    writes_answer_formats: bool = Field(
        default=False,
        description="The agent writes a data model for its answer and answers with it. Needs the same as writes_capabilities",
    )
    verify_commands: list[str] = Field(
        default=[],
        description="Patterns of commands such as `pytest*`; after changing files the agent may not finish before one of them has passed. Needs the sandbox",
    )
    smart_search: bool = Field(
        default=False, description="Finds code by what it does. Needs the sandbox with `rg` in its image"
    )
    # --- limits ---
    max_model_calls: int = Field(default=25, ge=1, le=100, description="In one run")
    max_tool_calls: int = Field(default=25, ge=1, le=100, description="In one run")
    max_same_calls: int = Field(
        default=5,
        ge=1,
        le=100,
        description="The same tool with the same arguments; after that the agent is told to change its approach",
    )
    tool_retries: int = Field(default=2, ge=0, le=5, description="Only for tools that do not write")
    plugins: list[str] = Field(default=[], description="Capabilities registered in agent_runtime/plugins.py")

    @model_validator(mode="after")
    def _consistent(self) -> AgentConfig:
        if (self.artifacts or self.knowledge_files) and self.files == "none" and not self.sandbox:
            raise ValueError("artifacts and knowledge_files need files or the sandbox")
        if self.long_term_memory and self.files != "persistent":
            raise ValueError("long_term_memory needs files: persistent")
        if self.code_tools and not (
            "python" in self.code_interpreter and set(self.code_tools) <= set(self.tools)
        ):
            raise ValueError("code_tools needs python in code_interpreter, and tools that the agent has")
        if self.delegation_scripts:
            if "python" not in self.code_interpreter or not (self.subagents or self.general_purpose_subagent):
                raise ValueError("delegation_scripts needs subagents, and python in code_interpreter")
            if self.files != "none" or self.sandbox:
                raise ValueError(
                    "delegation_scripts needs files: none and sandbox: false; many subagents at once would overwrite each other's work"
                )
        if self.thinking and self.temperature is not None:
            raise ValueError("models that think do not accept a temperature; set only one of the two")
        if (self.writes_capabilities or self.writes_answer_formats) and (
            self.files != "none" or self.sandbox
        ):
            raise ValueError(
                "an agent that writes code for this process can have neither files nor a sandbox"
            )
        if self.writes_answer_formats and self.response_schema is not None:
            raise ValueError("writes_answer_formats and response_schema exclude each other")
        if self.response_schema is not None and not self.response_schema.get("title"):
            raise ValueError("response_schema needs a title")
        if self.response_schema is not None and self.response_schema.get("type") != "object":
            raise ValueError("response_schema must describe an object")
        return self
