# System design

The whole harness on one page: what the parts are, how a question travels through them, and where each one can be changed. Every part links to the page that explains it.

- [The map](#the-map)
- [Everything in one picture](#everything-in-one-picture)
- [One question, all the parts](#one-question-all-the-parts)
- [The way of a question](#the-way-of-a-question)
- [Inside the agent runtime](#inside-the-agent-runtime)
- [Instructions and context](#instructions-and-context)
- [Tools and what they reach](#tools-and-what-they-reach)
- [Knowledge](#knowledge)
- [Memory and state](#memory-and-state)
- [Guardrails and approval](#guardrails-and-approval)
- [Trust](#trust)
- [When something fails](#when-something-fails)
- [Where to change it](#where-to-change-it)

## The map

```mermaid
flowchart TB
  subgraph clients [Clients]
    direction LR
    people[Web application, playground,<br/>terminal]
    programs[Programs over REST,<br/>OpenAI API, AG-UI]
    agents[Other agents over<br/>MCP and A2A]
    people ~~~ programs
    programs ~~~ agents
  end

  subgraph edge [API]
    direction LR
    signin[Sign-in<br/>keys, OIDC, JWT] --> access[Access<br/>scopes, groups, owner] --> limits[Rate and<br/>token limits]
  end

  subgraph cases [Use cases]
    direction LR
    runs[Runs] ~~~ conversations[Conversations] ~~~ definitions[Agent definitions]
    definitions ~~~ knowledge[Knowledge,<br/>document sources]
  end

  subgraph runtime [Agent runtime]
    direction LR
    context[Instructions<br/>and context] --> guards[Guardrails] --> model[Model wrapper<br/>masking, fallback] --> approval[Approval<br/>and limits] --> tools[Tools]
    tools --> context
  end

  subgraph reach [What tools reach]
    direction LR
    own[Your systems] ~~~ helpers[Subagents]
    helpers ~~~ outside[MCP servers,<br/>A2A agents,<br/>web search]
    helpers ~~~ machines[Sandbox,<br/>code interpreter]
  end

  subgraph stores [State]
    direction LR
    db[(PostgreSQL<br/>runs, checkpoints,<br/>memory, audit)]
    vectors[(Vector store)]
    files[(File storage)]
    queue[[Queue]]
    bus[[Event bus]]
  end

  llm[Model providers]
  worker[Worker<br/>runs, documents,<br/>webhooks, schedules]

  clients --> edge --> cases --> runtime
  model <--> llm
  tools --> reach
  cases --> stores
  runtime --> stores
  queue --> worker --> cases
  bus -. live events .-> clients
```

The use cases do not know who calls them, and the runtime does not know which queue or database there is. So every protocol gets the same rights and limits, and every box in "State" and "What tools reach" can be exchanged. How that is kept apart in the code: [architecture.md](architecture.md#layers).

## Everything in one picture

The map above shows who talks to whom. This is the inside of one run with every part the harness has. Solid arrows are the way of a question, dotted ones are read or written on the side. A part that an agent's definition does not name is left out for that agent.

```mermaid
flowchart TB
  ask([Message of the user]) --> gin

  subgraph guardin [1 Input]
    gin[Input guardrail<br/>refuse, redact]
  end

  subgraph ctx [2 Context, built again for every model call]
    direction LR
    prompt[System prompt<br/>snippets, variables] ~~~ notes[Notes and<br/>/memories/] ~~~ srcs[Context sources] ~~~ hist[Messages<br/>and summary]
    hist ~~~ skl[Names of skills]
  end

  subgraph mdl [3 Model]
    direction LR
    mask[Mask<br/>personal data] --> llm[llm.models<br/>retries, fallback] --> unmask[Put it back]
  end

  subgraph gate [4 Gate, for every tool call]
    direction LR
    appr{Approval<br/>hitl, approvals} --> lim[Limits<br/>calls, repeats,<br/>delegations] --> rules[Rules<br/>files, commands]
  end

  subgraph kinds [5 Tools]
    direction TB
    subgraph near [Of this project]
      direction LR
      own[Your tools<br/>changes go through<br/>the action ledger] ~~~ fil[Files,<br/>skills] ~~~ subs[Subagents<br/>the same<br/>steps 2 to 6] ~~~ askq[ask_user<br/>waits for<br/>the user]
    end
    subgraph far [Separate systems and machines]
      direction LR
      kbt[search_knowledge<br/>vectors, words,<br/>rights] ~~~ mcp[MCP servers<br/>only listed tools] ~~~ a2a[A2A agents] ~~~ web[Web search,<br/>pages] ~~~ box[Sandbox] ~~~ code[Code<br/>interpreter]
    end
    near ~~~ far
  end

  subgraph back [6 Results]
    gtool[Tool guardrail<br/>remove secrets, withhold]
  end

  subgraph out [7 Answer]
    direction LR
    rub[Rubric<br/>good enough?] --> gout[Output guardrail<br/>while it is written]
  end

  gin --> ctx --> mdl
  mdl -- tool calls --> gate --> kinds --> back --> ctx
  mdl -- text --> out --> answer([Answer with sources])
  out -. revise .-> ctx
  gate -. waits .-> person([The user decides<br/>or answers])
  person -. resume .-> gate

  subgraph side [Beside every step]
    direction LR
    cp[(Checkpoint)] ~~~ ev[[Live events]] ~~~ tel[Metrics, traces,<br/>token use] ~~~ aud[(Audit log)]
  end
  back -.-> side
  out -.-> side
```

| Step | Set in | Extend it |
|---|---|---|
| 1, 6, 7 Guardrails | `guardrails` | [add-a-guard.md](how-to/add-a-guard.md) |
| 2 Context | the agent, `agents.context` | [add-a-context-source.md](how-to/add-a-context-source.md), [add-a-prompt.md](how-to/add-a-prompt.md), [add-a-memory.md](how-to/add-a-memory.md) |
| 3 Model | `llm.models`, `features.pii_masking` | [add-a-model.md](how-to/add-a-model.md) |
| 4 Gate | `hitl`, limits of the agent | [add-an-approval-rule.md](how-to/add-an-approval-rule.md) |
| 5 Your tools | `tools` of the agent | [add-a-tool.md](how-to/add-a-tool.md) |
| 5 Knowledge | `knowledge`, `knowledge_base_ids` of the agent | [add-a-knowledge-base.md](how-to/add-a-knowledge-base.md) |
| 5 MCP | `mcp_servers` | [add-an-mcp-server.md](how-to/add-an-mcp-server.md) |
| 5 A2A | `a2a.peers` | [add-a-remote-agent.md](how-to/add-a-remote-agent.md) |
| 5 Subagents | `subagents` of the agent | [add-a-subagent.md](how-to/add-a-subagent.md) |
| 5 Sandbox | `sandbox` | [add-a-sandbox.md](how-to/add-a-sandbox.md) |
| Anywhere around model and tools | `plugins` of the agent | [add-a-plugin.md](how-to/add-a-plugin.md) |

The exact order in the code: [harness.md](harness.md#order-of-the-parts).

## One question, all the parts

"What does our policy say about late deliveries? Tell ada@example.com that order 7 is late." What happens, step by step:

```mermaid
sequenceDiagram
  autonumber
  actor U as User
  participant R as Run
  participant G as Guardrails
  participant M as Model
  participant T as Tools
  participant X as Knowledge, your systems
  U->>R: message
  R->>G: input
  G->>M: ada@example.com is now EMAIL_1
  M->>T: search_knowledge("late deliveries")
  T->>X: only what this user may read
  X-->>G: passages
  G-->>M: passages without secrets
  M->>R: send_message(EMAIL_1, "Order 7 is late")
  Note over R: checkpoint, status interrupted,<br/>no process waits
  R-->>U: ada@example.com, "Order 7 is late": agree?
  U->>R: approve
  R->>T: write to the ledger, then send
  T->>X: with an idempotency key
  X-->>M: sent
  M->>G: answer, as it is written
  G-->>U: answer, with the policy as source
```

If the worker dies after "then send", the next one finds the entry in the ledger and does not send twice.

## The way of a question

Each station can refuse. The later ones see only what the earlier ones let through.

```mermaid
flowchart TB
  q([Question]) --> s1[Who is it?]
  s1 -- unknown --> x1[401]
  s1 --> s2[May they do this,<br/>and use this agent?]
  s2 -- no scope --> x2[403]
  s2 -- not in its groups --> x3[404]
  s2 --> s3[Within the limits?]
  s3 -- no --> x4[429]
  s3 --> s4[Is another run active<br/>in this conversation?]
  s4 -- yes --> x5[409]
  s4 --> s5[Input guardrail]
  s5 -- refused --> x6[Fixed answer,<br/>no model call]
  s5 --> s6[Agent loop]
  s6 -- a tool asks --> wait([Saved. Waits for the user,<br/>no process is busy])
  wait -- approved or rejected --> s6
  s6 --> s7[Output guardrail,<br/>while the text is written]
  s7 -- refused --> x7[Answer is stopped]
  s7 --> a([Answer, with sources and token use])
```

`invoke` and `stream` run the loop in the API; `runs` hands it to a worker, and with [Temporal in `steps`](temporal.md) all three do. It is the same code and the same loop. States of a run and what happens when a process dies: [architecture.md](architecture.md#life-of-a-run).

## Inside the agent runtime

```mermaid
flowchart LR
  def[(Agent definition<br/>one version)] --> harness[Harness<br/>chooses and orders the parts]
  subgraph library [What the code and the settings offer]
    direction TB
    models[llm.models]
    registry[Tool registry]
    skills[Skills]
    sources[Context sources]
    guards[Guards]
    plugins[Plugins]
  end
  library --> harness
  harness --> agent[Agent<br/>kept for every version]
  agent --> runtime[runtime.py<br/>start, resume, cancel]
  runtime --> events[[Events]] & checkpoint[(Checkpoint<br/>after every step)]
```

| Block | What it is for | Code | More |
|---|---|---|---|
| Definition | Data, versioned. Says which parts an agent has | `src/wallet_assistant/agent_runtime/config.py` | [agents.md](agents.md) |
| Harness | Checks the definition and puts the parts in order | `src/wallet_assistant/agent_runtime/harness.py` | [harness.md](harness.md#order-of-the-parts) |
| Runtime | Runs an agent, reports events, saves steps, resumes | `src/wallet_assistant/agent_runtime/runtime.py` | [harness.md](harness.md#one-step) |
| Model wrapper | Masks personal data, retries, falls back | `src/wallet_assistant/agent_runtime/model.py` | [harness.md](harness.md#the-model-wrapper) |
| Instructions | Templates, snippets, ground rules | `src/wallet_assistant/agent_runtime/instructions.py` | [prompts.md](prompts.md) |
| Context | What the model is told in every answer | `src/wallet_assistant/agent_runtime/context` | [add-a-context-source.md](how-to/add-a-context-source.md) |
| Guardrails | Checks input, tool results and output | `src/wallet_assistant/agent_runtime/guards`, `src/wallet_assistant/agent_runtime/guardrails.py` | [add-a-guard.md](how-to/add-a-guard.md) |
| Approvals | Decides which call waits for the user | `src/wallet_assistant/agent_runtime/approvals.py` | [security.md](security.md#approval-policy) |
| Tools | Your functions, MCP servers, other agents | `src/wallet_assistant/agent_runtime/tools` | [tools.md](tools.md) |
| Sandbox | A machine for commands and files | `src/wallet_assistant/agent_runtime/sandbox` | [sandbox.md](sandbox.md) |

## Instructions and context

A model has no memory. Everything it should know is put together again for every call, and has to fit.

```mermaid
flowchart LR
  subgraph fixed [The same for all users]
    prompt[system_prompt,<br/>snippets, variables]
    ground[Ground rules]
    names[Names of skills]
  end
  subgraph personal [For this user]
    notes[Notes]
    memfile["/memories/AGENTS.md"]
    own[Your context sources]
  end
  subgraph talk [This conversation]
    summary[Summary of old messages]
    recent[Recent messages]
    results[Tool results,<br/>old ones dropped]
  end
  fixed & personal & talk --> window[Context window<br/>of one model call]
```

What grows is cut in this order: old tool results at `clear_tool_results_at_tokens`, old messages become a summary at `summarize_at_tokens`, context sources share `agents.context.max_tokens`. The details: [harness.md](harness.md#context).

## Tools and what they reach

```mermaid
flowchart TB
  call[Tool call of the model] --> known{In the definition<br/>of this agent?}
  known -- no --> none[Does not exist]
  known -- yes --> ask{Must the user<br/>agree?}
  ask -- yes --> wait([Waits]) --> once
  ask -- no --> budget{Within the limits<br/>of the run?}
  budget -- no --> told[The model is told why]
  budget -- yes --> writes{Changes something?}
  writes -- no --> read[Runs. May be repeated]
  writes -- yes --> once[Action ledger:<br/>once, even after a crash]
  read & once --> clean[Tool guardrail<br/>removes secrets] --> model[Back to the model]
```

| | Reaches | Isolated by |
|---|---|---|
| Your tools | your systems, with the user from the run | your code: the user is never an argument |
| MCP servers | nothing but the listed `tools`, `resources` and `prompts` | allowlists, `elicitation`, `auth` for each server |
| A2A agents | another installation | only the question is sent |
| Files | this conversation, or `/memories/` of this user | the user is part of the path, `file_permissions` |
| Code interpreter | nothing | an interpreter without files and network |
| Sandbox | its own machine | container, kernel rules or virtual machine, by provider |
| Subagents | their own tools | own prompt and context, the same user |


## Knowledge

```mermaid
flowchart TB
  subgraph fill [Filling, in a worker]
    direction LR
    upload[Upload] --> read
    sources[S3, Git, Drive,<br/>web, folder] -- "every_minutes" --> read
    read[Reader<br/>PDF, Office, HTML] --> cut[Cut at headings<br/>and paragraphs] --> embed[Embedding]
    ocr[docling-serve<br/>scans, pictures] -.- read
  end
  embed --> vectors[(Vector store)]
  cut --> words[(Words<br/>in the database)]
  subgraph ask [Asking, in a run]
    direction LR
    query[search_knowledge] --> group{Knowledge bases of the agent<br/>that the user may use} --> both[Search by meaning and<br/>by words, in the documents<br/>that fit filter and rights] --> fuse[Merge, weighted] --> rank[Reranker] --> hits[Passages with<br/>document and page]
  end
  vectors & words --> both
```

One agent can have any number of knowledge bases, and one knowledge base can serve any number of agents: [knowledge.md](knowledge.md).

## Memory and state

```mermaid
flowchart LR
  subgraph run [One run]
    lease[Lease: who works on it]
    ledger[Action ledger]
  end
  subgraph thread [One conversation]
    cp[Checkpoints]
    scratch[Scratch files]
    machine[Sandbox machine]
  end
  subgraph user [One user]
    notes[Notes]
    mem["/memories/"]
    recall[Earlier conversations]
  end
  subgraph all [The installation]
    defs[Agents and versions]
    kb[Knowledge bases]
    sk[Skills]
    audit[Audit log]
  end
  run --> thread --> user --> all
```

An arrow means "lives shorter than". Nothing important is only in a process: any worker can continue any run. Which memory to choose: [memory.md](memory.md#which-one). What is stored where and for how long: [persistence.md](persistence.md).

## Guardrails and approval

A guardrail decides by rules, an approval lets the user decide. Neither depends on the model doing what it was told.

```mermaid
sequenceDiagram
  participant U as User
  participant G as Guardrails
  participant M as Model
  participant A as Approval
  participant T as Tool
  U->>G: question
  G->>G: input: refuse or redact
  G->>M: checked text, personal data masked
  M->>A: call send_message(...)
  A->>U: exactly these arguments?
  U->>A: approve
  A->>T: carried out once
  T->>G: result
  G->>M: tools: secrets removed
  loop while the answer is written
    M->>G: text
    G->>U: output: redacted, or stopped
  end
```

| Place | Guard sees | Can |
|---|---|---|
| `input` | the message of the user | refuse, change |
| `tools` | every result, before the model | withhold, change |
| `output` | the text of the answer, as it is written | stop, change |

Besides patterns and code of your own, a guard can be a model that judges: [harness.md](harness.md#models-as-guards).

## Trust

```mermaid
flowchart LR
  subgraph trusted [You decide what is here]
    settings[Settings, code] ~~~ admins[Holders of the scope admin]
  end
  subgraph checked [Checked, then used]
    user[Text of the user] ~~~ headers[Headers of the client]
  end
  subgraph foreign [Never an instruction]
    docs[Documents, web pages] ~~~ results[Results of tools,<br/>MCP servers]
  end
  trusted -- may set rules --> system[Agent]
  checked -- may ask --> system
  foreign -- may inform --> system
```

A model cannot reliably tell the three apart, so the design does not rely on it. Whoever writes the text in a document cannot widen what an agent may do: its tools, the groups of the user and the approvals are fixed outside of the model. What remains possible is a wrong answer, and a proposal the user has to refuse. The measures one by one: [security.md](security.md).

## When something fails

| What | Then |
|---|---|
| A process dies in a run | Its lease ends, another process continues from the last checkpoint. A finished call is not repeated |
| It died during a call that changes something | The ledger asks the other system with `lookup`; without an answer it stays open for a person |
| The model provider fails | Retries with growing waits, then `fallback_models`, then the run fails with a reason. [What is tried again](harness.md#what-is-tried-again) |
| A tool refuses with an error of `domain/errors.py` | The model reads the reason and can go on without it |
| A tool fails in another way | A tool that reads is repeated with `tool_retries`; then the run fails and says so |
| The reranker does not answer | The merged order counts |
| A document source is away | The last state stays, and the next sync tries again |
| The event bus is away | Runs go on; live events are missing until it is back, and the state of a run is still there to ask for |
| The client is gone | The run goes on; `GET /v1/runs/{id}/events` replays what was missed |

## Where to change it

```mermaid
flowchart LR
  subgraph data [Data, at once]
    a1[Agents, subagents] ~~~ a3[Schedules, webhooks, keys]
    a2[Knowledge bases] ~~~ a1
  end
  subgraph conf [Configuration]
    c1[Models, MCP servers] ~~~ c2[Approval, guardrails, limits] ~~~ c3[Queue, stores, sign-in]
  end
  subgraph code [A file in the project]
    d1[Tools, context, guards, skills] ~~~ d2[Plugins, adapters, endpoints]
  end
  data --> conf --> code
```

Take the first box that is enough: further down means more to maintain. A guide for each one: [How to](README.md#how-to).
