# Architecture

How the code is divided and what happens between the processes. For the parts of the harness and how a question travels through them, start with [system-design.md](system-design.md).

## The processes

```mermaid
flowchart LR
  subgraph clients [Clients]
    web[Web application]
    other[Your own program]
    coding[Claude Code, Codex, OpenCode]
  end
  subgraph app [This project]
    api[API<br/>wallet-assistant-api]
    worker[Worker<br/>wallet-assistant-worker]
  end
  db[(PostgreSQL<br/>state, checkpoints)]
  queue[[Queue<br/>postgres]]
  bus[[Event bus<br/>postgres]]
  model[Model provider]
  vectors[(Vector store<br/>pgvector)]
  files[(File storage<br/>ceph)]
  clients --> api
  api --> db & bus & model
  worker --> db & bus & model
  worker <--> queue
  api --> vectors & files
  worker --> vectors & files
```

The API answers `invoke` and `stream` requests by running the agent itself, except with [Temporal in `steps`](temporal.md). Background runs, documents and webhooks go to the worker. Both processes are built from the same code by `bootstrap.py`, and either can take over a run from the other: the database, not the process, knows how far a run is.

## Layers

```mermaid
flowchart TB
  api[api<br/>FastAPI routers] --> boot
  worker[worker<br/>jobs, periodic work] --> boot
  boot[bootstrap<br/>puts everything together] --> adapters & runtime & application
  runtime[agent_runtime<br/>the harness] --> application
  runtime --> adapters
  adapters[adapters<br/>databases, queues, models] --> application
  application[application<br/>use cases and ports] --> domain[domain<br/>entities, errors, rules]
```

An arrow means "may import". `make check` runs import-linter with three rules, written in `pyproject.toml`:

1. `bootstrap` is above `application`, and `application` is above `domain`.
2. `domain` and `application` import no adapter, no web framework, no SQLAlchemy and no agent library.
3. `api`, `worker`, `adapters` and `config` do not import `pydantic_ai_harness`. Only `agent_runtime` does.

The second rule is what makes the use cases testable without services, and the third one keeps an upgrade of the harness in one package.

| Package | Contents |
|---|---|
| `domain` | Entities as plain dataclasses, the states of a run, errors with their HTTP status, detection of personal data |
| `application` | `runs.py` (life of a run), `actions.py` (ledger of changes), `threads.py`, `agents.py`, `knowledge.py`, `passages.py`, `sources.py`, `schedules.py`, `messages.py` (between conversations), `recall.py` (search in earlier ones), `audit.py`, `admin.py`, and the interfaces in `ports` |
| `adapters` | One folder or module per port. `registry.py` maps the name in the configuration to a class |
| `agent_runtime` | `runtime.py` (executes and resumes), `harness.py` (assembles an agent), `config.py` (what a definition may contain), `model.py` (masking and fallback), `approvals.py`, `commands.py`, `instructions.py`, `guards/`, `guardrails.py`, `context/`, `plugins.py`, `extras.py` (the optional parts), `budget.py` (the limit of tokens), `flows/`, `tools/`, `sandbox/`, `workflows.py` and `durable.py` ([an agent as a workflow](temporal.md)) |
| `api` | `main.py` builds the application, `deps.py` signs callers in, `protection.py` limits bodies and sets headers, one router per part of the API |
| `worker` | `main.py` takes jobs, `periodic.py` holds what repeats |
| `config` | `settings.py`: every setting with its default and the check before production. `profiles/`: ready sets of settings |
| `bootstrap.py` | Reads the configuration, resolves secrets, opens connections, connects ports with adapters |
| `live.py` | [Settings that change](live-configuration.md) while the application runs |
| `server.py`, `summary.py`, `cli.py`, `dev.py` | Starts the API; the report at the start and `dry-run`; `wallet-assistant-admin`; `make dev` |

### Ports

An interface is a `Protocol` in `src/wallet_assistant/application/ports/__init__.py`. An adapter does not inherit from it; it only has to have the same methods, and pyright checks that where `bootstrap.py` passes it on.

| Port | Implemented by |
|---|---|
| `UnitOfWork`, `Repository` | `adapters/persistence` |
| `MessageQueue` | `adapters/queue` |
| `EventBus` | `adapters/eventbus` |
| `VectorStore`, `Embedder`, `Reranker` | `adapters/vector`, `adapters/embedding` |
| `Reader`, `DocumentSource`, `PassageSearch` | `adapters/documents`, `adapters/persistence/passages.py` |
| `ObjectStorage` | `adapters/storage` |
| `RateLimiter` | `adapters/cache` |
| `Authenticator` | `adapters/auth` |
| `SecretProvider` | `adapters/secrets` |
| `KeyStore`, `KeyWrapper` | `adapters/keys` |
| `LiveStore` | `adapters/live_store.py` |
| `PromptSource` | `adapters/mlflow_prompts.py` |
| `AuditSink` | `adapters/audit` |
| `Speech` | `adapters/speech.py` |
| `Messenger` | `adapters/demo`: the system behind the example tool `send_message` |
| `AgentRuntime` | `agent_runtime/runtime.py` |
| `Telemetry`, `WebhookSender` | `adapters/telemetry`, `adapters/webhook_sender.py` |

## Life of a run

A **thread** is a conversation, a **run** is one answer in it. A thread has at most one active run; the database enforces that with a partial unique index, and a second request gets 409.

```mermaid
stateDiagram-v2
  [*] --> queued: created
  queued --> running: a process takes the lease
  running --> interrupted: a call waits for the user
  interrupted --> queued: the user decided
  interrupted --> expired: nobody decided in time
  running --> queued: the process died, or a step of Temporal ended
  running --> succeeded
  running --> failed: an error, or too many attempts
  running --> cancelled
  queued --> cancelled
  interrupted --> cancelled
```

A background run, from the request to the last event:

```mermaid
sequenceDiagram
  participant C as Client
  participant A as API
  participant D as Database
  participant S as Worker: scheduler
  participant Q as Queue
  participant W as Worker: runs
  participant B as Event bus
  C->>A: POST /v1/agents/assistant/runs
  A->>D: run + outbox message, one transaction
  A-->>C: 202 with the run's id
  S->>D: take messages from the outbox
  S->>Q: publish the id of the run
  Q->>W: job
  W->>D: claim: status running, lease, attempt + 1
  loop while the agent works
    W->>B: message.delta, tool.started, ...
    W->>D: checkpoint after every step
    W->>D: extend the lease
  end
  C->>A: GET /v1/runs/{id}/events
  A->>B: replay, then follow
  B-->>C: events as they come
  W->>D: status succeeded, output, webhook deliveries
  W->>B: run.succeeded
```

- The **outbox** closes the gap between database and queue: a run that was saved is published, even if the process dies right after the commit.
- Only ids travel through the queue, never the text of a conversation.
- `invoke` and `stream` skip outbox and queue. The API claims the run and executes it in its own process. If the client disconnects, the run goes on. With `queue.temporal_mode: steps` or `workflow` they take the same way as a background run.

## When a process dies

The queue does not track long work; the lease in the database does. A process that executes a run extends the lease every `runs.poll_seconds`.

```mermaid
sequenceDiagram
  participant W1 as Worker 1
  participant D as Database
  participant S as Scheduler
  participant W2 as Worker 2
  W1->>D: checkpoint, step 4
  Note over W1: the process is killed
  Note over D: the lease ends after runs.lease_seconds
  S->>D: recover: runs with an old lease
  S->>D: status queued, new outbox message
  W2->>D: claim, attempt 2
  W2->>D: read the checkpoint
  Note over W2: continues after step 4
```

The checkpoint, not the job, decides what happens next (`probe` in `runtime.py`): start, continue, ask the user, or only record a result that was already there. After `runs.max_attempts` attempts the run fails with the code `worker_lost`. What a tool did before the crash is found in the action ledger below, so it does not happen twice.

A process that is told to stop gives its runs `runs.shutdown_seconds`. What is not finished by then is recovered in the same way.

## Approval and the action ledger

```mermaid
sequenceDiagram
  participant M as Model
  participant R as Runtime
  participant D as Database
  participant U as User
  participant X as Other system
  M->>R: send_message(to, text)
  R->>D: approval: exact arguments, their hash, expiry
  R-->>U: run.interrupted with the approvals
  U->>R: POST /v1/runs/{id}/resume: approve
  R->>D: approval becomes consumed, ledger entry pending
  R->>X: the call, with the entry's id as idempotency key
  alt answer arrives
    X-->>R: result
    R->>D: entry succeeded or failed
  else no answer
    R->>X: lookup by idempotency key
    R->>D: entry succeeded, failed or unknown
  end
  R->>M: result
```

- An approval holds the hash of the arguments. It fits this call only, once, until it expires.
- The ledger entry (table `tool_executions`) is written **before** the call leaves. After a crash the entry says what was under way.
- While the outcome of a call is not known, **no other call of this user with the same target is sent**, from whichever run, conversation or agent. The target is whom or what the call is aimed at; another amount or text makes no difference. The user is not even asked. A tool that names no `target` waits as a whole. To wait can be made up for, to pay twice mostly cannot.
- An unknown outcome is never repeated. The job `reconciliation` looks it up again; what stays open is listed by `wallet-assistant-admin actions` and closed with `wallet-assistant-admin settle`.
- A resume must decide every pending approval, each exactly once.

This protects every tool that sends its call through `actions.run`, see [how-to/add-a-tool.md](how-to/add-a-tool.md). Which calls ask at all is described in [security.md](security.md#approval-policy).

## Live events

`stream`, `GET /v1/runs/{id}/events` and the web page read the same stream of server-sent events. Every event has an id; a client that lost its connection sends it as `Last-Event-ID` and gets what it missed, for `eventbus.ttl_seconds`. If the bus is silent, the API asks the database whether the run is over, so a lost event cannot leave a client waiting.

| Event | Data |
|---|---|
| `run.started` | |
| `message.delta` | A piece of the answer |
| `tool.started`, `tool.completed` | Tool, id of the call, `source`: main agent or subagent |
| `tool.progress` | How far a call of an MCP server is: `progress`, `total`, `message` |
| `plan` | The to-do list after a change |
| `sources` | Passages the answer is based on |
| `run.interrupted` | What waits for the user: approvals, questions, and tools that the client runs |
| `run.succeeded`, `run.failed`, `run.cancelled`, `run.expired` | Result or reason; the stream ends |
| `trace.*` | Prompts, reasoning, arguments and results. With `features.playground` for callers with the scope `agents:write`, with `features.debug` for everybody who may read the run |

## Knowledge

```mermaid
flowchart LR
  job[Worker, role documents] --> read[Reader] --> split[passages.py<br/>cuts the text] --> embed[Embedder] --> vectors[(VectorStore)]
  split --> words[(PassageSearch)]
  sync[SourceService] -- new and changed files --> job
  sync --- source[DocumentSource]
  ask[search_knowledge] --> service[KnowledgeService<br/>merges both searches] --> vectors & words
```

A document has a lease like a run, so an interrupted indexing starts again, and so does an interrupted sync. `search_knowledge` only searches the `knowledge_base_ids` of the agent that the user may read. Everything else: [knowledge.md](knowledge.md).

## What bootstrap.py does

`build(settings)` is the only place that knows every class. In order: resolve secret references, check the settings against production, open the encryption keys and the database, queue and event bus, storage and vector store, register tools, guards and context sources, load skills, prepare the sandbox, open the checkpoints, create the runtime and the use cases, list the health checks, and apply what live configuration has changed. It returns a `Container` and closes everything in reverse order at the end. The API, the worker, `wallet-assistant-admin` and the tests all start here.
