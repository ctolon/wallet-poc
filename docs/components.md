# Client, server and agent runtime

Every component on one page: who shows the conversation, who decides about access, who runs the agent, and where data is kept. How a question travels through the harness is in [system-design.md](system-design.md), how the code is divided in [architecture.md](architecture.md).

```mermaid
flowchart TB
  subgraph client [Client]
    direction LR
    browser[Browser] --> bff[Web server<br/>session, holds the key]
    play[Playground,<br/>terminal]
    program[Your programs<br/>REST, OpenAI API, AG-UI]
    agents[Other agents<br/>MCP, A2A]
  end
  gateway[Gateway or proxy<br/>TLS, optional sign-in]

  subgraph server [Server]
    direction TB
    subgraph api [API process]
      direction LR
      edge[Sign-in, scopes, groups,<br/>rate limit, body limit] --> routers[Routers] --> services[Use cases<br/>runs, conversations, agents,<br/>approvals, knowledge]
    end
    subgraph worker [Worker process, one or more]
      direction LR
      jobs[Jobs<br/>runs, documents, webhooks] ~~~ periodic[Scheduler<br/>outbox, recovery, retention, schedules]
    end
  end

  subgraph runtime [Agent runtime, inside both processes]
    direction LR
    assemble[Harness<br/>assembles the agent] --> loop[Agent loop] --> wrapper[Model wrapper<br/>masking, budget, fallback]
    loop --> gate[Approvals, limits,<br/>guardrails] --> tools[Tools, subagents,<br/>graph flows]
  end

  subgraph state [State]
    direction LR
    db[(PostgreSQL<br/>runs, checkpoints, notes,<br/>audit, ledger)]
    redis[(Redis<br/>rate limits)]
    queue[[Queue<br/>postgres]]
    bus[[Event bus<br/>postgres]]
    vectors[(Vectors<br/>pgvector)]
    files[(Files, artifacts<br/>ceph)]
  end

  subgraph outside [Outside]
    direction LR
    models[Model providers]
    systems[Your systems]
    remote[MCP servers, A2A agents]
    sandbox[Sandbox]
  end

  bff --> gateway
  play --> gateway
  program --> gateway
  agents --> gateway
  gateway --> edge
  services --> runtime
  jobs --> runtime
  services --> state
  worker <--> state
  runtime --> db
  runtime -. live events .-> bus -. SSE .-> routers
  wrapper --> models
  tools --> systems
  tools --> remote
  tools --> sandbox
```

## Client

| Component | What it does | What it never has |
|---|---|---|
| Browser | Shows the conversation and asks for approvals | An API key, or a say in who the user is |
| Web server (`web/`) | Keeps the session, adds the key and the user's id, lets only the paths in `lib/routes.ts` through | Data of its own: everything comes from the API |
| Playground, terminal chat | Try agents and see each step | A place in production, see [playground-and-chat.md](playground-and-chat.md) |
| Your programs | Use the same API | More rights than their key |

A client starts a run and follows its events. It may lose the connection at any time: the run goes on, and `Last-Event-ID` continues where it stopped.

## Server

| Component | What it does | Chosen with |
|---|---|---|
| Gateway or proxy | TLS, and sign-in if you want it there | [gateway.md](gateway.md) |
| Sign-in and access | Who asks, for which user, with which scopes and groups | `auth`, [security.md](security.md#sign-in) |
| Limits | Requests, runs, tokens for each day, body size | `rate_limit`, `quota`, `api` |
| Use cases | The rules: who owns a conversation, when a run may start, what is recorded | code in `application/` |
| Worker | Runs in the background, indexes documents, delivers webhooks | `worker.roles`, `runs.worker_concurrency` |
| Scheduler | Hands jobs to the queue, takes over the work of dead processes, deletes what is old | `worker.jobs`, `retention` |

API and worker are the same image. A short answer is made in the API process, a background run in the worker; the state in PostgreSQL lets either one finish what the other began.

## Agent runtime

It is a library inside of these processes, not a server. `application` knows it only as the port `AgentRuntime`.

| Component | What it does | Page |
|---|---|---|
| Harness | Turns the definition of an agent into tools, limits and instructions | [harness.md](harness.md) |
| Agent loop | Model call, tool calls, checkpoint, again | [harness.md](harness.md#one-step) |
| Model wrapper | The only way to a model, also for second models such as judges: masks personal data, counts tokens, falls back | [harness.md](harness.md#the-model-wrapper) |
| Approvals, limits, guardrails | Stand between the model and every effect | [security.md](security.md#approval-policy) |
| Tools and subagents | Your code, and agents with a context of their own | [tools.md](tools.md), [agents.md](agents.md) |
| Graph flows | Steps in a fixed order, written in code | [graph-flows.md](graph-flows.md) |

## State

| Store | Holds | If it is lost |
|---|---|---|
| PostgreSQL | Everything that must not be lost | Restore the backup, [back-up-and-restore.md](how-to/back-up-and-restore.md) |
| Redis | Rate limits | Counters start again |
| Queue | Ids of jobs, no content | The scheduler queues what is still open again |
| Event bus | Events of running answers, encrypted, for a short time | Clients read the finished answer instead |
| Vector store | Vectors and, unless encrypted, passages | Index again with `POST /v1/knowledge-bases/{id}/reindex` |
| File storage | Uploaded files and `/artifacts`, encrypted | Restore the backup |

## Which way data takes

| Data | Way | Protected by |
|---|---|---|
| A message | Client, API, PostgreSQL, model wrapper, model | Encrypted at rest; masked before an external model |
| An answer | Model, wrapper, event bus, API, client | Output guardrail while it is written |
| A change in another system | Model, approval, action ledger, your system | The user sees exactly the arguments that are sent; each call happens once |
| Text of strangers | Tool result, tool guardrail, model | `hitl.untrusted`: from then on changes ask the user |
| A document | Upload, file storage, worker, vector store | Groups on the knowledge base and on the document |
| Who did what | Every use case, audit log | A chain of hashes; a second copy with `audit.copy_to` |

Every component with a port can be exchanged by configuration: [adapters.md](adapters.md).
