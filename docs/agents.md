# Agents

An agent is a set of values, not code. Create and change agents in the admin console or with `/v1/agents`; every change makes a new version, and a run finishes with the version it started with. Types, limits and defaults of all fields: [configuration.md](configuration.md#all-fields-of-an-agent).

```sh
curl localhost:8000/v1/agents -H "X-API-Key: $ADMIN_KEY" -H "Content-Type: application/json" -d '{
  "slug": "orders",
  "name": "Orders",
  "config": {
    "system_prompt": "You help with orders. Answer briefly.",
    "tools": ["hello_world", "send_message"],
    "planning": true,
    "files": "scratch",
    "subagents": [{ "name": "writer", "description": "Writes longer texts", "system_prompt": "Write what you are asked for." }]
  }
}'
```

`GET /v1/agents/{id}` returns an `ETag`; send it as `If-Match` with a change and nobody's edit gets lost. `POST /v1/agents/{id}/rollback` makes an earlier version the current one again, as a new version.

```mermaid
flowchart LR
  subgraph definition [Definition, one version]
    prompt[system_prompt, model]
    can[tools, subagents, files,<br/>skills, knowledge_base_ids]
    must[file_permissions, approvals,<br/>max_* limits]
    ctx[context, summarize_at_tokens,<br/>plugins]
  end
  settings[Settings: models, tool rules,<br/>ground rules, features] --> build[Harness is built<br/>once for each version]
  definition --> build --> run[Every run<br/>of this version]
```

The settings are the frame: an agent can only name what exists there, and only make rules stricter unless the settings allow otherwise.

## Who may use it

`allowed_groups`, beside `config`, names groups of users. For everybody else the agent does not exist, over every protocol. Empty means everybody who may chat. It is not part of a version: a change counts at once, and a rollback opens nothing. Where groups come from: [how-to/add-a-sign-in.md](how-to/add-a-sign-in.md#groups).

## Model

| Field | What it does |
|---|---|
| `system_prompt` | What the agent is and how it answers. May be a template, see [harness.md](harness.md#context) |
| `model`, `fallback_models`, `temperature` | Names from `llm.models` in the settings; the fallbacks are tried in order |
| `thinking` | `low`, `medium` or `high`, for `model` and `fallback_models` when they support it. Not together with `temperature`. Give the model room: `max_tokens` counts the thinking too |

## What it can do

| Field | What it does |
|---|---|
| `tools` | Tools the agent may use, see [tools.md](tools.md) |
| `flow` | A graph flow that answers in place of the model, see [graph-flows.md](graph-flows.md) |
| `knowledge_base_ids` | Knowledge bases that `search_knowledge` looks in, any number. The model is told their names and descriptions; those the user may not read are left out |
| `knowledge` | How it searches there: weights, number of passages, a filter it cannot leave, and `filter_fields` the model may use. See [knowledge.md](knowledge.md#where-to-set-them) |
| `subagents`, `max_delegations` | Specialists with their own prompt, tools and context. Their actions need approval too |
| `general_purpose_subagent` | Adds a copy of the agent for long side tasks |
| `max_parallel_delegations` | How many subagents work at the same time; `agents.max_parallel_delegations` when empty |
| `delegation_scripts` | The agent may write a script that starts many subagents, see [how-to/add-a-subagent.md](how-to/add-a-subagent.md#a-team-that-the-agent-puts-together) |
| `planning` | A to-do list for tasks with several steps |
| `files` | `none`, `scratch` (lives with the conversation) or `persistent` (also `/memories/`, kept for each user) |
| `artifacts` | Adds `/artifacts` for files that are results. The user lists and downloads them with `/v1/artifacts` |
| `knowledge_files` | Adds `/knowledge`: the documents of `knowledge_base_ids` as text, read only |
| `long_term_memory` | Loads `/memories/AGENTS.md` into every conversation; the agent keeps it up to date. Needs `persistent` |
| `skills` | Instructions for certain tasks, see [how-to/add-a-skill.md](how-to/add-a-skill.md). With `sandbox`, the files are also in `/tmp/skills/<name>/` there, or where `sandbox.skills_dir` says, so scripts can run |
| `code_interpreter` | Languages the agent may calculate in: `python` and `javascript`. The code has no network and no files |
| `code_tools` | Tools the agent calls from Python code instead of directly, many in one step. Only tools that do not write |
| `sandbox` | Shell commands in an isolated machine, see [sandbox.md](sandbox.md) |

### More, each off by default

| Field | What it does |
|---|---|
| `advisor` | Name of a stronger model the agent may ask |
| `adaptive_thinking`, `tell_budget`, `repair_calls` | Thinking by difficulty; the model knows what is left; broken calls are repaired |
| `scan_tool_results` | Withholds tool results that look like an attack |
| `background_tools` | Slow reading tools that run while the agent goes on |
| `plan_mode` | Reads and plans first; acts once the user has approved the plan |
| `reminders` with `remind_every`, `watch_every` with `watch_instructions`, `work_log`, `stale_files` | For long work: repeated rules, a second model that watches, a log, a note about changed files |
| `verify_commands`, `smart_search` | Commands that must have run before the end; search in code by meaning |
| `writes_capabilities`, `writes_answer_formats` | The agent writes Python for itself. Read [harness.md](harness.md#agents-that-write-code-for-themselves) first |

## What it must not do

| Field | What it does |
|---|---|
| `file_permissions` | Rules such as `{"operations": ["write"], "paths": ["/memories/**"], "mode": "interrupt"}`; `interrupt` asks the user, `deny` refuses, the first rule that fits decides |
| `approvals` | `{"hello_world": "ask"}` asks for more calls than the settings do; `"skip"` needs `hitl.agents_may_skip`. See [security.md](security.md#approval-policy) |
| `allowed_commands`, `denied_commands` | Programs for the shell, such as `["python", "ls"]` |
| `max_model_calls`, `max_tool_calls`, `max_same_calls` | Limits for one run, see [harness.md](harness.md#limits) |
| `tool_retries` | Repeats a tool that only reads when it fails for a technical reason, twice by default ([waits](harness.md#what-is-tried-again)) |

## Its answers

| Field | What it does |
|---|---|
| `response_schema` | The answer is JSON that follows this schema; it needs a `title` and the type `object` |
| `guards` | Names from `guardrails.models` that judge this agent too, see [harness.md](harness.md#models-as-guards). Those for all agents stay |
| `judge_calls`, `judge_question`, `judge_model` | A second model checks calls of these tools and blocks the risky ones. It comes after the approval of the user and does not replace it |
| `routes` | Models with a sentence about each: for every answer one of them is chosen |
| `rubric`, `max_revisions` | A second model call checks the answer against your criteria and asks for a revision |

## Its context

| Field | What it does |
|---|---|
| `context` | Sources of `agent_runtime/context/own/` that the model is told about, see [how-to/add-a-context-source.md](how-to/add-a-context-source.md) |
| `clear_tool_results_at_tokens`, `summarize_at_tokens` | Keep a long conversation inside the model's context |
| `summary_model` | A cheaper model for the summaries; `agents.summary_model` when empty |
| `compact_tool` | Lets the agent ask for a summary when a topic is finished |
| `tool_search` | For many tools: the agent looks up the ones it needs |
| `plugins` | Your own capabilities, or ready-made ones, from `agent_runtime/plugins.py` |

Every model call also gets the rules in `agents.ground_rules`. They cannot be changed through the API.

Every step of a run is saved before the next one begins. After a crash the next worker continues with the saved conversation; a subagent continues with its own. When a run ends, earlier runs keep only their last step, so `/v1/threads/{id}/history` shows the steps of the newest run and one entry for each run before it.
