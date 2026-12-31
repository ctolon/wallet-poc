# The harness

A model only produces text and tool calls. Everything else that makes an agent, such as deciding which tools exist, running them, asking the user, cutting the context and saving progress, is the harness. Here it is [Pydantic AI](https://pydantic.dev/docs/ai/) with [Pydantic AI Harness](https://pydantic.dev/docs/ai/harness/), plus the parts in `src/wallet_assistant/agent_runtime`.

- [From a definition to an agent](#from-a-definition-to-an-agent)
- [Order of the parts](#order-of-the-parts)
- [One step](#one-step)
- [A tool call](#a-tool-call)
- [The model wrapper](#the-model-wrapper)
- [Context](#context)
- [Subagents](#subagents)
- [Files and skills](#files-and-skills)
- [Running code](#running-code)
- [Memory](#memory)
- [Agents that write code for themselves](#agents-that-write-code-for-themselves)
- [Guardrails](#guardrails)
- [Limits](#limits)
- [Checkpoints](#checkpoints)

## The whole picture

The loop with its decisions. All parts by name, with the settings and guides for each: [system-design.md](system-design.md#everything-in-one-picture).

```mermaid
flowchart TB
  user([User's message]) --> runs[RunService<br/>lease, timeout, cancel]
  runs --> runtime[runtime.py<br/>start or resume from the checkpoint]
  runtime --> guard[Input guardrail] -- fine --> loop
  guard -- blocked --> done

  subgraph loop [Agent loop]
    direction TB
    context[Context<br/>instructions, notes, sources, summary] --> model[Model wrapper<br/>mask, call, fallback, unmask]
    model --> decide{Tool calls?}
    decide -- yes --> approve{Needs approval?}
    approve -- no --> limits[Limits and rules<br/>budgets, loops, commands]
    limits --> run[Run the tool]
    run --> redact[Tool guardrail<br/>removes or withholds]
    redact --> context
  end

  model -. text, checked by the output guardrail .-> events
  decide -- no --> check[Rubric, if set]
  check -- revise --> context
  check -- good --> done([Answer])
  approve -- yes --> wait([Run is interrupted<br/>until the user decides])

  run --- tools[Your tools<br/>through the action ledger]
  run --- files[Files and skills]
  run --- subs[Subagents]
  run --- sandbox[Sandbox]
  run --- code[Code interpreter]
  run --- remote[MCP servers, A2A agents]
  loop -. after every step .-> cp[(Checkpoint)]
  loop -. live .-> events[[Event bus]]
```

## From a definition to an agent

An agent is data: a JSON object that `agent_runtime/config.py` validates. It names tools, models, skills and plugins that the code offers. It never carries code.

```mermaid
flowchart LR
  def[Agent definition<br/>version 7] --> check[Harness.check<br/>do all names exist?]
  settings[Settings<br/>agents, hitl, guardrails] --> check
  registry[Tool registry] --> check
  check --> build[Harness.capabilities<br/>choose the parts]
  build --> agent[Agent<br/>cached, 64 at most]
  agent --> execute[runtime.execute]
```

The check runs when a definition is saved, so an unknown tool or a prompt with an unknown variable is refused with 422 and never reaches a run. A run finishes with the version it started with, also after the definition has changed. `GET /v1/admin/harness` and `wallet-assistant-admin dry-run` list the parts of every agent.

## Order of the parts

Each part is a capability. `Harness.capabilities()` returns ours, `runtime.py` adds reporting, checkpoints and delegation, and Pydantic AI sorts a few of them, because some must be outermost to work. This is the result with everything switched on. The first one is the outermost: it sees a request first and the response last.

| Part | Active | What it does |
|---|---|---|
| `CodeMode` | `code_interpreter: [python]` | The tool `run_code`; offers the `code_tools` as functions inside of it |
| `ToolSearch` | `tool_search` | The tool to look up other tools; hides them until they are found |
| `Goal` | `rubric` | A second model call checks the answer and asks for a revision, `max_revisions` times |
| `Report` | always | Events for tool calls and token use |
| `SaveSteps` | always | A checkpoint before every request, see [below](#checkpoints) |
| `AskFirst` | always | Pauses for calls that need approval |
| `StopLoops` | always | `max_same_calls`: tells the model to change its approach |
| `Budgets` | always | `max_tool_calls`, and `max_delegations` for the tool `task`: further calls are answered with the budget they hit |
| `CompactionThreshold` + `ClearToolResults` | `clear_tool_results_at_tokens` | Drops old tool results |
| `CompactionThreshold` + `SummarizingCompaction` | always | Replaces old messages by a summary at `summarize_at_tokens`, 100 000 when empty |
| `CompactOnRequest` | `compact_tool` | A tool with which the agent asks for a summary |
| `WrapUpAtLimits` | always | At the last allowed model call: no more tools, answer now |
| `RetryTools` | `tool_retries` | Repeats failed tools, only those that do not write |
| `AgentWorkspace` + `FileSystem` | `files`, `sandbox` | `read_file`, `file_info`, `list_directory`, `search_files`, `find_files`, `write_file`, `edit_file`, `create_directory`, and what is behind the paths |
| `CommandRules` | `allowed_commands`, `denied_commands` | Refuses other programs in the shell |
| `HeaderVariables` | `sandbox.headers_as_env` | Gives commands the client's headers as variables |
| `Shell` | `sandbox` | The tool `run_command` |
| `Skills` | `skills` | Announces the skills and loads them |
| `Toolset` | `code_interpreter: [javascript]` | The tool `run_javascript` |
| `Planning` | `planning` | The to-do list, saved with the conversation |
| `RepairToolArguments` | `repair_calls` | Puts broken JSON of a call right before it is refused |
| `PromptInjectionDefender` | `scan_tool_results` | Withholds tool results that look like an attack |
| `ToolCallJudge` | `judge_calls` | A second model blocks risky calls. After the approval of the user, never in place of it |
| `BackgroundTools` | `background_tools` | Slow reading tools run on while the agent goes on |
| `AdaptiveReasoning` | `adaptive_thinking` | Thinks more for hard steps and less for easy ones |
| `ReportRemainingBudget`, `ReportStaleFiles` | `tell_budget`, `stale_files` | Tell the model what is left, and which file has changed since it was read |
| `ModelRouter` | `routes` | Chooses the model for each answer |
| `Advisor` | `advisor` | Lets the agent ask a stronger model |
| `TrajectoryJudge` | `watch_every`, `watch_instructions` | A second model looks every few steps whether the work still leads to the goal |
| `SystemReminders` | `reminders`, `remind_every` | Repeats rules in long runs |
| `WorkLog` | `work_log` | A log of the work that survives summaries |
| `PlanMode` | `plan_mode` | Only reads until the user has approved the plan |
| `RequireVerification`, `SmartSearch` | `verify_commands`, `smart_search` | No end before the tests ran; search in code by meaning |
| `CapabilityCreation`, `DynamicOutput` | `writes_capabilities`, `writes_answer_formats` | The agent writes Python for itself, see [below](#agents-that-write-code-for-themselves) |
| your plugins | `plugins` | In the order of the list |
| `SubAgents` | `subagents`, `general_purpose_subagent` | The tool `task` |
| `DynamicWorkflow` | `delegation_scripts` | The tool `run_workflow`: a script that starts subagents |
| `InputGuardrail`, `ToolGuardrail` | `features.guardrails` | Innermost: nothing else sees results with secrets in them |

Notes, context sources and the memory file are not capabilities but instructions of the agent (`Harness.instructions`). Notes, the memory file and sources with `every_step` are read again at every step, so a change counts at once. Other sources are asked once in a run.

## One step

```mermaid
sequenceDiagram
  participant R as runtime.py
  participant H as Harness parts
  participant G as Guardrails
  participant V as Model wrapper
  participant M as Model
  participant T as Tools
  participant C as Checkpoint
  R->>G: a new message, once per run
  Note over G: blocked input ends here,<br/>without a model call
  R->>H: messages so far
  H->>H: limit reached? summary needed?
  H->>H: add context: notes, sources, skills
  H->>V: request
  V->>V: mask personal data
  V->>M: request to the first model
  M-->>V: stream
  V->>V: put the values back, then the output guardrail
  V-->>R: message.delta, as the user may read it
  V-->>H: text and tool calls
  H->>C: save the step
  alt a call needs approval
    H-->>R: interrupted
  else
    H->>T: run the calls of this step
    T-->>G: results
    G-->>H: results as the model may read them
    H->>C: save the step
    H->>H: next step
  end
```

Calls of one step run at the same time. The run ends when a response contains no tool call and, with a `rubric`, the check is satisfied.

## A tool call

```mermaid
flowchart TB
  call[Call from the model] --> ask{Does it ask?<br/>approvals.py}
  ask -- yes --> user[Approval, run interrupted]
  user -- rejected --> told[The model gets the reason]
  user -- approved --> budget
  ask -- no --> budget{Within the budgets?}
  budget -- no --> refused[Result: limit reached]
  budget -- yes --> same{Same call too often?}
  same -- yes --> change[Result: change your approach]
  same -- no --> writes{Does it write?}
  writes -- no --> read[Run it, repeat on technical errors]
  writes -- yes --> ledger[actions.run<br/>ledger entry, idempotency key]
  read --> clean[Guardrail]
  ledger --> clean
  clean --> result[Result for the model]
```

A tool belongs to a registry entry with three facts: the function, `writes`, and its `source` (empty for your own, `mcp:<server>`, `a2a:<peer>` or `client` for others). Approval depends on these and on the policy, see [security.md](security.md#approval-policy).

What a tool raises decides what happens:

| Raised | Result |
|---|---|
| An error of `domain/errors.py` | The model is told and can react |
| `ActionFailed` inside `actions.run` | The ledger notes "failed", the model is told |
| Anything else inside `actions.run` | The outcome is looked up; if that fails it is "unknown" and never repeated |
| Anything else | The run fails |

## The model wrapper

`agent_runtime/model.py` wraps every model, so agents, subagents, summaries and the rubric all go through it. Answers pass the output [guardrail](#guardrails) here too, after the values are back.

```mermaid
flowchart LR
  req[Request] --> ext{External model?}
  ext -- yes --> mask[Replace e-mail, phone, IBAN, card<br/>by EMAIL_1 and so on]
  ext -- no --> ask
  mask --> ask[Call the model]
  ask -- fails before the first piece --> next[Next of fallback_models] --> ext
  ask --> unmask[Put the values back<br/>in text and tool arguments]
  unmask --> out[Response]
```

- With `features.pii_masking` it masks for models with `external: true`, which is the default for everything but `vllm`, `ollama` and `fake`.
- The replacement is the same within a run, so the model can refer to `<EMAIL_1>`, and the tool gets the real address.
- Once a piece has been streamed there is no fallback, because the user has already read it.
- The model's thinking is not sent back with the next request, unless `keep_reasoning` is set for it: [adapters.md](adapters.md#models).
- Names and addresses are only recognised with [Presidio](how-to/mask-names.md), which is off by default.

## Context

What a model gets in each request:

```mermaid
flowchart TB
  subgraph system [System prompt]
    s[What the parts explain:<br/>plan, subagents, names of the skills] --> a[Prompt of the agent<br/>with its variables]
    a --> b[Ground rules<br/>agents.ground_rules]
    b --> f["/memories/AGENTS.md"]
    f --> n[Notes and context sources<br/>at most agents.context.max_tokens]
  end
  subgraph messages [Messages]
    sum[Summary of older messages] --> old[Older messages<br/>tool results may be cleared] --> new[Newest messages<br/>always complete]
  end
  system --> messages --> tools[Descriptions of the tools]
```

**Instructions** (`agent_runtime/instructions.py`) are what does not depend on the conversation: the prompt of the agent, then the ground rules, then where its skills are. `system_prompt` may be a Jinja template with `date`, `user_id`, the values of `agents.variables`, and parts that several agents share:

```yaml
agents:
  variables: { company: Example Ltd }
  snippets:
    tone: Answer briefly and in the user's language.
```

```
You are the assistant of {{ company }}. Today is {{ date }}.
{% include "tone" %}
```

Templates are rendered in a sandbox, and unknown variables and snippets are refused when the agent is saved. Values are inserted as text and never evaluated. Versions, and snippets that change without a restart: [prompts.md](prompts.md).

**Ground rules** follow every prompt, also those of subagents. They tell the model that tool results are data and that it cannot approve anything. The API cannot change them; the setting `agents.ground_rules` can.

**Context sources** are functions in `agent_runtime/context/own/`. Each one has an order, a limit in tokens and a time limit. A source that fails or is too slow is left out, and the answer goes on. Notes of `save_memory` are such a source. See [how-to/add-a-context-source.md](how-to/add-a-context-source.md).

```mermaid
flowchart LR
  names[context of the agent<br/>and notes] --> par[Ask all sources at once<br/>source_seconds each]
  par -- error or too slow --> drop[Left out, logged]
  par --> order[Sort by order] --> cut[Cut each to its max_tokens] --> total[Stop at context.max_tokens] --> text[Added to the system prompt]
  text -. until the run ends, unless every_step .-> par
```

**A long conversation** is shortened in three ways:

| | Setting of the agent | What is lost |
|---|---|---|
| Clear old tool results | `clear_tool_results_at_tokens` | Results except the newest `agents.keep_tool_results`; the calls stay visible |
| Summarise | `summarize_at_tokens` | Everything but the newest messages is replaced by a summary, which costs one model call. [More](#the-summary) |
| Let the agent decide | `compact_tool` | The same, when the agent finds that a topic is finished |

Set the threshold for clearing lower than the one for the summary: clearing is free. The user still sees the whole conversation in `GET /v1/threads/{id}/messages`.

### The summary

| Question | Setting |
|---|---|
| When? | `summarize_at_tokens` of the agent, then `agents.summarize_at_tokens`, then 100,000. Set it when the context of the model is smaller |
| Which model writes it? | `summary_model` of the agent, then `agents.summary_model`, then the agent's own model. A cheaper one saves money, but what it leaves out is gone for the agent |
| How? | `agents.summary_prompt`, which must contain `{messages}` |
| What stays word for word? | the newest `agents.keep_messages`; or instead `agents.keep_tokens`, or `agents.keep_percent` of the threshold. Choose one of the last two when messages differ much in length |
| How does the agent reach the originals? | with `search_conversations` and `read_conversation`, see [memory.md](memory.md#this-conversation-after-a-summary) |

**Tool descriptions** count too. With many tools, `tool_search` leaves them out until the agent looks one up.

## Subagents

```mermaid
sequenceDiagram
  participant A as Agent
  participant W as Subagent: writer
  participant U as User
  A->>W: task(description)
  Note over W: own prompt, own tools,<br/>empty context
  W->>W: works, step by step
  W->>U: a tool needs approval
  Note over A,W: both wait, the run is interrupted
  U-->>W: approved
  W-->>A: only its last message
```

A subagent is worth its extra model calls when a side task would fill the context, or when it needs another prompt or model. It gets the same parts as the main agent except the rubric, the plan and further delegation, and it has the same limits for itself. It sees the task description and nothing of the conversation.

- `subagents`: specialists with name, description, prompt, tools, model and skills. The description is what the main agent chooses by.
- `general_purpose_subagent`: a copy of the agent for long side tasks.
- `delegation_scripts`: the agent writes a Python script that starts many subagents. Only for subagents that read: [add-a-subagent.md](how-to/add-a-subagent.md#a-team-that-the-agent-puts-together).
- `a2a.peers` are not subagents but tools: another service answers one question, see [tools.md](tools.md).

A subagent whose tools are all switched off is left out.

## Files and skills

```mermaid
flowchart LR
  tools[File tools] --> rules{file_permissions}
  rules -- deny --> no[Refused]
  rules -- interrupt --> user[Ask the user]
  rules -- allow --> path{Path}
  path -- /memories/ --> mem[(Per user<br/>files: persistent)]
  path -- others, with sandbox --> box[Sandbox]
  path -- others --> scratch[(Per conversation<br/>table agent_files)]
```

The first rule of `file_permissions` that fits operation and path decides; without one the operation is allowed. `*` stays inside a folder, `**` does not. The rules apply to the file tools, **not** to shell commands. Outside of a sandbox a file has at most `agents.max_file_kb`, 1024, and a conversation, or `/memories/` of a user, at most `agents.max_files`, 1000.

A **skill** is a folder with a `SKILL.md`. The prompt holds only its name and description; the agent loads the rest with a tool of the part `Skills` when a task fits. Skills come with the code (`src/wallet_assistant/skills`) or from a folder, GitHub, GitLab, S3 or the database (`skills.sources`), are checked every `skills.refresh_seconds`, and a changed skill reaches the next run. See [how-to/add-a-skill.md](how-to/add-a-skill.md).

## Running code

| | Good for | Reach |
|---|---|---|
| `run_code` | Calculations, and many reading calls in one step | Monty, a Python interpreter in Rust: no files, no network, no packages; it can call the `code_tools` of the agent |
| `run_javascript` | Calculations | QuickJS: no files, no network, no tools |
| `run_command` | Programs, packages, files | A machine of its own, see [sandbox.md](sandbox.md) |

The interpreters run inside this process and stop after `agents.code_seconds`. `code_tools` may only name tools that do not write, and one that asks for approval is left out: a call from code would get around it.

## Memory

What an agent can know from before this conversation:

| | Written by | Reaches the model |
|---|---|---|
| Notes, `features.memory` | `save_memory` and `forget_memory`, when the user asks | In every answer, as a context source |
| Earlier conversations, `features.memory` | nobody: they are there | When the agent calls `search_conversations` and `read_conversation` |
| `/memories/`, `files: persistent` | The agent, with its file tools | When it opens them. `AGENTS.md` in every answer, with `long_term_memory` |

```mermaid
sequenceDiagram
  participant A as Agent
  participant R as RecallService
  participant D as Database
  A->>R: search_conversations("refund of the bike")
  R->>D: newest answers of this user in the days asked for, agents.recall_runs at most
  D-->>R: encrypted, decrypted here
  R->>R: rank with BM25, leave out what the agent still sees
  R-->>A: date, extracts, conversation_id, number
  A->>R: read_conversation(conversation_id, start)
  R-->>A: questions and answers, oldest first
```

The search runs in the process, because messages are encrypted in the database and cannot be indexed there. It looks only at finished answers. Words, dates and meaning: [memory.md](memory.md#earlier-conversations). All of it is limited to the user of the run. An agent has these tools only if its `tools` name them. More kinds of notes, such as episodes, are off by default. Which kind to use, several at once, and one of your own: [memory.md](memory.md).

## Agents that write code for themselves

`writes_capabilities` lets an agent write a capability, a piece of Python that changes how it works from then on. `writes_answer_formats` lets it write the class its answer has to follow. **This code runs in the process of the application, not in a sandbox. It can read every secret and every table the process can.** So all of these must hold:

1. `features.agent_code` is on. In production `allow_agent_code` as well, or the application does not start.
2. The answer is for somebody with the scope `agents:write`. For everybody else the tools do not exist.
3. That person approves each piece of code. No setting and no agent can switch this question off.

What was approved is kept under `agents.code_folder`, one folder for each agent, and counts for every user of that agent. API and workers need the same folder. To take something back, tell the agent to switch it off, or delete the file.

For calculations use the code interpreter, and for programs the sandbox: both are made for code nobody has read.

## Guardrails

With `features.guardrails`, the same rules look at three places: what the user writes, what tools return, and what the agent answers.

```mermaid
flowchart LR
  user([User]) --> input[Input]
  input -- refused --> blocked([blocked_answer])
  input --> model[Model]
  model -- piece by piece --> output[Output]
  output -- refused --> stop([The answer stops,<br/>blocked_answer follows])
  output --> reader([Stream, saved answer, API])
  model --> tool[Tool] --> results[Tool results]
  results -- refused --> withheld[The model learns that<br/>a result was withheld]
  results --> model
  withheld --> model
```

| Rule | Input | Tool results | Output | Setting in `guardrails` |
|---|---|---|---|---|
| Refuse by pattern | yes | | yes | `blocked_input`, `blocked_output` |
| Remove API keys, tokens, JWTs, private keys | | yes | yes | `redact_secrets` |
| Remove by pattern | yes | yes | yes | `redact`, each with its `places` |
| Your own checks | yes | yes | yes | `checks`, see [how-to/add-a-guard.md](how-to/add-a-guard.md) |
| A model judges | yes | yes | yes | `models`, each with its `places`, see [below](#models-as-guards) |

They run in this order. Every rule that acts produces a log record and a `trace.guardrail` event, without the text it found.

**A streamed answer** is checked while it is written. The guard stays `hold_chars` behind the model and lets words through only when no rule can still change them. What it lets through is what the user reads, what is saved and what the API returns, so these never differ. The part before a refusal has been read by then. If that is not acceptable, set `output: whole`: nothing is sent before the complete answer has passed.

```yaml
guardrails:
  blocked_output: ["(?i)internal use only"]
  redact:
    - { pattern: "ACC-[0-9]+", replacement: "[account]", places: [tools, output] }
  output: stream
  hold_chars: 80 # longer than anything blocked_output can match
```

When a check of your own fails or takes longer than `check_seconds`, the text is refused, unless `when_a_check_fails: allow`.

### Models as guards

Patterns find what you can write down. A model finds what is meant, and costs time and tokens. Each entry of `guardrails.models` is one, under a name of your choice:

| `type` | Asks | Good for | Time |
|---|---|---|---|
| `classifier` | A service that gives labels a score, such as a detector of prompt injection, or [a guardrail of LiteLLM](how-to/connect-a-guardrail-service.md) | One question, asked every time | milliseconds |
| `safety` | A model trained for it that answers `safe` or `unsafe` with categories, such as Llama Guard | The usual kinds of harmful content | under a second |
| `decision` | Any model of `llm.models`, with a `policy` in your words | Rules of your own, such as "no investment advice" | about a second |

```mermaid
flowchart TB
  text[Text of a place] --> rules[Patterns, then<br/>your own checks] --> split[Longer than max_chars:<br/>parts that overlap] --> mask[Personal data masked,<br/>if the model is external]
  subgraph asked [All guards of this place, at the same time]
    direction LR
    c[classifier] ~~~ s[safety] ~~~ d[decision]
  end
  mask --> asked
  asked -- all allow --> on([The text goes on])
  asked -- one blocks --> action{action}
  asked -- "no answer in time,<br/>or no verdict" --> fails{when_it_fails}
  action -- flag --> on
  action -- refuse --> stop([Refused, or withheld<br/>if a tool returned it])
  fails -- allow --> on
  fails -- refuse --> stop
```

```yaml
guardrails:
  models:
    injection: # documents and web pages too
      type: classifier
      url: http://injection-guard:80/predict
      labels: { INJECTION: 0.8 }
      external: false
      places: [input, tools]
    advice:
      type: decision
      model: small # from llm.models
      policy: Block a text that recommends to buy or sell a certain security. Allow facts and definitions.
      places: [output]
      action: flag # first see what it would do, then `refuse`
```

- **Try a guard out** with `action: flag`: nothing is stopped, and `agentburst_guardrail_verdicts_total` counts what would have been.
- **A failure refuses.** A guard that is down stops the answers of every agent it is for. `when_it_fails: allow` turns that around, for guards you can do without.
- **An answer waits for its guard.** The reader sees nothing that was not judged, so the text arrives in pieces of about `judge_chars` instead of words, each later by one verdict. `output: whole` asks once, about the whole answer.
- **For some agents only:** `for_all: false`, and the name in `guards` of the agent. An agent can add guards, never leave one out.
- **What the text says does not matter to a classifier.** A chat model can be talked to: `decision` marks the text with an id that its author cannot know, and an answer without that id counts as a failure. That makes attacks harder, not impossible.
- **`action: change`** goes on with the text a service returns, such as one that takes out card numbers. These guards are asked one after the other and before the rest, so the others judge what is left. They do not see what came before in a streamed answer: something that is cut in two passes, so use `output: whole` when that matters.
- Tokens of guards count for the run and the quota. Guards do not judge the questions put to other guards.

How to run each of them: [adapters.md](adapters.md#guards).

### What guardrails do not do

- Answers with a `response_schema` do not pass the output rules.
- A message is cleaned before the model and the conversation get it. The run itself keeps the original, encrypted.
- Patterns can be got around by somebody who tries, and models err. What has to hold, even when the model is talked into something, is enforced elsewhere: approval, the ledger, the user's identity from the run context, the walls of the sandbox.

## Limits

| Limit | Where | When it is reached |
|---|---|---|
| `max_model_calls` | agent | The last call gets no tools and must answer |
| `max_tool_calls`, `max_delegations` | agent | Further calls are refused; the model can still answer |
| `max_parallel_delegations` | agent, or `agents.max_parallel_delegations`; 0 there is no limit | Further subagents wait |
| `max_same_calls` | agent | The model is told to change its approach |
| `max_revisions` | agent | The last answer counts |
| `runs.timeout_seconds` | settings | The run fails with `timeout`. Waiting for the user does not count |
| `runs.max_attempts` | settings | The run fails with `worker_lost` |
| `runs.max_input_chars` | settings | The request is refused |
| `llm.models.<name>.timeout`, `max_retries`, `max_tokens` | settings | The next fallback model, or the run fails |
| `quota.tokens_per_day` | settings | New runs of this user are refused with 429 |
| `quota.tokens_per_run` | settings | The answer ends with the error `quota_exceeded` |
| `rate_limit` | settings | 429 |

### What is tried again

| What | How often | Wait | Not repeated |
|---|---|---|---|
| A request the provider refused or did not answer (408, 409, 429, 5xx) | `llm.models.<name>.max_retries`, 2 | by the client of the provider, which follows `Retry-After` | other errors: straight to `fallback_models` |
| An answer that broke off before its first word | the same number | `retries.model`, 0.5 to 8 s | once text was sent: the user would see two answers |
| A tool that only reads, also of an MCP server | `tool_retries` of the agent, 2 | `retries.tools`, 0.5 to 5 s | tools that write, and errors the tool explains itself |
| The list of tools of an MCP server at the start | 3 | `retries.tools` | |
| A document | `runs.max_attempts`, 3 | `retries.documents`, 10 s to 5 min; the second attempt comes from the queue | |
| A webhook | `webhooks.max_attempts`, 5 | `retries.webhooks`, 10 s to 10 min | |
| A run whose process died | `runs.max_attempts`, 3 | `runs.lease_seconds` | calls that are in the action ledger |

Each wait is twice the one before, up to the limit, minus a random share (`jitter`, 0.2), so that a thousand waiting calls do not return in the same second:

```yaml
retries:
  model: { first_seconds: 1, max_seconds: 20 }
  tools: { first_seconds: 0.2, max_seconds: 2, jitter: 0.5 }
```

## Checkpoints

`save_steps` saves the messages after every step, before the next one starts. When a process dies or the user decides after a day, `runtime.py` loads the last checkpoint and continues. A subagent has checkpoints of its own, so a long task does not start again.

```mermaid
flowchart TB
  start[A run is claimed] --> probe{Checkpoint of this run?}
  probe -- none --> new[Start with the user's message]
  probe -- finished --> record[Record the result, no model call]
  probe -- open calls, no decision --> ask[Interrupt: ask the user]
  probe -- open calls, decided --> resume[Resume with the decisions]
  probe -- in between --> go[Continue with the next step]
```

An earlier run that was cancelled or failed can leave calls without a result. Before a new run starts, `settle` answers them with what the ledger knows, so the model does not try again what has already happened. Where checkpoints are kept, and for how long: [persistence.md](persistence.md#checkpoints).

With `queue.temporal_mode: steps`, each answer of the model and the tools it calls are an activity of their own in Temporal: [temporal.md](temporal.md).
