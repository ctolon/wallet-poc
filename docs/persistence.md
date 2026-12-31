# Persistence

```mermaid
flowchart TB
  subgraph db [Database]
    state[Threads, runs, approvals,<br/>agents and their versions]
    ledger[Action ledger, audit chain]
    steps[Checkpoints]
    notes[Notes of save_memory]
    memfiles[Files under /memories/]
    outbox[Outbox, idempotency records]
  end
  bus[(Event bus<br/>events of the last hour)]
  storage[(File storage<br/>uploaded files)]
  vectors[(Vector store<br/>passages)]
  run[A run] --> state & ledger & steps & notes & memfiles & bus
  run --> vectors
  document[A document] --> storage & vectors
```

The database and the uploaded files must be backed up, together with the encryption key: [how-to/back-up-and-restore.md](how-to/back-up-and-restore.md). The vector store can be rebuilt from the uploaded files. The queue and the event bus hold nothing that cannot be lost: a lost job is published again from the database, and lost events are replaced by the state of the run.

## Database

PostgreSQL is the default. `database.url` also takes `sqlite:///path/to/file.db`, for one machine:

| | PostgreSQL | SQLite |
|---|---|---|
| Processes | any number, on any number of machines | several on one machine, with a queue and an event bus that they share |
| Writing | side by side | one transaction at a time |
| `ENVIRONMENT=production` | yes | refused |
| Schema changes | migrations | none: start a new file |
| Checkpoints | same database | a second file beside it, `<file>.checkpoints` |
| Package | always installed | extra `sqlite` |

### Everything in SQLite

Everything that is kept has a SQLite version, and each can be chosen by itself. A small installation then needs no server at all:

```yaml
database: { url: "sqlite:////data/wallet_assistant.db" }
queue: { backend: sqlite, path: /data }
eventbus: { backend: sqlite, path: /data }
rate_limit: { backend: sqlite, path: /data }
vector: { backend: sqlite, path: /data }
storage: { backend: sqlite, path: /data }
```

| What | Setting | File | In production |
|---|---|---|---|
| Conversations, runs, approvals, notes, agents, audit, search by words | `database.url` | your choice | refused |
| Checkpoints | `persistence.checkpoints: sqlite`; with a SQLite database `database` does the same | `state.db` | yes |
| Files of agents, `/memories/` | `persistence.agent_files: sqlite`; as above | `state.db` | yes |
| Queue | `queue.backend: sqlite` | `queue.db` | yes |
| Live events | `eventbus.backend: sqlite` | `events.db` | yes |
| Rate limits | `rate_limit.backend: sqlite` | `limits.db` | yes |
| Vectors | `vector.backend: sqlite`, with sqlite-vec | `<collection>.db` | yes |
| Uploaded files | `storage.backend: sqlite` | `files.db` | yes |
| Keys, live configuration, skills | in the database, so in the same file | | |

The files must be on a local disk that all processes of the machine see, such as a volume of Docker. SQLite cannot lock files on NFS, so on several machines or in Kubernetes with more than one pod take servers. Back them up with `sqlite3 queue.db ".backup copy.db"` and not with `cp` while the application runs.

`make dev sqlite=1` starts everything with a SQLite database.

### Tables

`wallet-assistant-admin migrate` creates and upgrades the schema: the tables of `src/wallet_assistant/adapters/persistence/tables.py` with Alembic (`src/wallet_assistant/migrations`). `wallet-assistant-admin wait` blocks until the schema fits, for containers that start at the same time.

| Table | Holds | Encrypted columns |
|---|---|---|
| `agents`, `agent_versions` | Definitions; every change is a new version | |
| `live_config` | Changes made with [live configuration](live-configuration.md), if they are kept in the database | `value` |
| `conversation_messages` | What conversations [wrote to each other](sessions.md#let-conversations-write-to-each-other) | `text` |
| `images` | Pictures in messages, see [images-and-speech.md](images-and-speech.md) | `data` |
| `threads` | Conversations | `title` |
| `artifacts` | Names and sizes of the files under `/artifacts`; the content is in the file storage | |
| `skill_proposals` | Skills that agents proposed, with what an administrator decided | `text` |
| `runs` | One row per answer, with status, lease and usage | `input`, `output`, `system_prompt`, `request`, `client_headers`; `sources` with `knowledge.encrypt_passages` |
| `approvals` | Calls that waited or wait for the user | `args`, `summary`, `message` |
| `tool_executions` | The action ledger. Has no foreign key, so it outlives the conversation | `result` |
| `flows`, `flow_proposals` | Graph flows: what was decided and answered, and what operators propose. See [graph-flows.md](graph-flows.md) | `data` |
| `outbox`, `queue_jobs` | Jobs on their way; the second one is the queue `postgres` | |
| `memories` | Notes of `save_memory` | `text` |
| `memory_off` | Users who switched their memory off | |
| `audit_copied` | How much of each audit chain has a copy in `audit.copy_to` | |
| `run_vectors` | What the search by meaning compares, one row per answer; deleted with it | `vector` |
| `schedules` | Runs by cron expression | `input` |
| `feedback` | Scores and comments | `comment` |
| `api_keys` | Hashes with a pepper, never the keys | |
| `credentials` | What users connected to MCP servers: tokens, keys and sign-ins under way | `value` |
| `audit_logs` | Who did what; each row holds the hash of the one before, and the database refuses changes | |
| `spent_tokens` | What deleted conversations used, so that `quota.tokens_per_day` still counts it; for 24 hours | |
| `idempotency_keys` | Answers to requests with `Idempotency-Key`, for 24 hours | `body` |
| `knowledge_bases`, `files`, `documents`, `source_states` | What was uploaded, how far its indexing is, and what was last seen in a document source | |
| `passages` | Text of the documents, for the search by words | none: encrypted text cannot be searched |
| `webhooks`, `webhook_deliveries` | Subscriptions and deliveries; a payload holds ids and a status | `secret` |
| `encryption_keys` | Keys with `security.keys.store: database` | locked with the KMS or `encryption_key` |
| `skills` | Skills of a source of type `postgres` | |
| `run_events` | Events of the event bus `postgres` | the event |
| `checkpoints` | Messages of the agent after every step | `content` |
| `subagent_states` | Subagents that wait for an approval | `content` |
| `agent_files` | Files of the agent, and its plan | `content` |

Encryption is AES-256-GCM with `security.encryption_key`, or with keys that the application makes and a KMS locks: [how-to/keep-keys-in-a-kms.md](how-to/keep-keys-in-a-kms.md). Without a key the columns are stored as they are, which production refuses. Every value names its key, so it can be changed while the application runs: [how-to/change-the-encryption-key.md](how-to/change-the-encryption-key.md). Without the key nothing can be read, so back it up apart from the database. Not encrypted are the passages of documents, also where a run keeps them as the `sources` of its answer, unless [`knowledge.encrypt_passages`](how-to/encrypt-passages.md) is on.

## Checkpoints

A checkpoint is the list of messages after a step, together with the calls that wait for approval. `save_steps` in `agent_runtime/steps.py` writes it before the next step starts. Files and the plan are in `agent_files`, not in the checkpoint.

```mermaid
flowchart LR
  c1[Step 1<br/>model asks for a tool] --> c2[Step 2<br/>tool result] --> c3[Step 3<br/>second tool result] --> c4[Step 4<br/>answer]
  c2 -. crash .-> r[Another process] -- continues with step 3 --> c3
```

| Use | Where |
|---|---|
| Continue after a crash | `probe` in `runtime.py` compares the checkpoint with the run |
| Wait for the user for days | The waiting call is part of the checkpoint; no process waits |
| Remember the conversation | The next run of the thread starts with the last checkpoint |
| Look inside | `GET /v1/threads/{id}/state` and `/v1/threads/{id}/history` |

When a run ends, earlier runs keep only their last step; the newest run keeps all of them. A subagent has checkpoints of its own and continues with them too.

A step that was under way when the process died runs again. For the model that costs tokens. For a tool that changes something, the action ledger prevents a second call.

## In folders instead of the database

Checkpoints and files of agents can be ordinary files. That helps when you want to look at them, back them up with the tools you have, or edit an agent's memory by hand:

```yaml
persistence:
  checkpoints: filesystem    # or database, sqlite
  agent_files: filesystem    # or database, sqlite
  path: /data/files/state
  encrypt_files: true        # false: plain text that you can read and edit; not in production
```

```mermaid
flowchart LR
  run[Run] --> cp{checkpoints} & af{agent_files}
  cp -- database --> db[(Database)]
  af -- database --> db
  cp -- filesystem --> steps["path/checkpoints/<br/>a folder for each conversation,<br/>a file for each step"]
  af -- filesystem --> files["path/agents/<br/>the files as the agent sees them,<br/>and its plans"]
```

- The state of flows written with LangGraph goes to the same kind of place, but never into the same tables or folder: the schema `langgraph` in PostgreSQL (`flows.checkpoint_schema`), the file `flows.db`, or the folder `flows`. LangGraph gives its tables fixed names, and this application has a table called `checkpoints` already.
- Everything else, such as threads, runs, approvals and the ledger, stays in the database. To have that in a file too, use [SQLite](#everything-in-sqlite).
- The folder of a user is the SHA-256 of their id: `printf ada | sha256sum`.
- A file is written beside its target and then renamed, so a crash leaves the old one or the new one.
- The API and all workers need the same folder. On several machines that means a shared disk such as NFS. In Compose `/data/files` is a volume that all of them mount; the Kubernetes manifests mount none.
- Changing the setting does not move what is there: conversations that wait for an approval cannot go on, and memory files seem empty.
- Checkpoints are always encrypted when `security.encryption_key` is set.

## Memory

What an agent can remember, and which kind to choose, is in [memory.md](memory.md). Where it is:

| | Place |
|---|---|
| Messages, scratch files | Checkpoints and `agent_files` |
| Notes of `save_memory`, `save_episode`, `save_procedure` | `memories` |
| `/memories/` | `agent_files`, or `persistence.path` |
| Earlier conversations | `runs` |

## Uploaded files

`storage` holds the uploaded file, encrypted by this application unless `storage.encrypt` is off. Files from before the key was set stay as they are until `rotate-key` runs. `vector` holds the passages, **not encrypted** unless [`knowledge.encrypt_passages`](how-to/encrypt-passages.md) is on: use the encryption of the service. Personal data in passages is only masked on the way to an external embedding model and to an external chat model.

## Deletion

| What | How |
|---|---|
| One conversation | `DELETE /v1/threads/{id}`: runs, approvals, feedback, checkpoints, graph flows, files, events, the sandbox |
| Old conversations | `retention.conversation_days`, counted from the last message; the periodic job `retention` deletes them |
| Old notes, old files under `/memories/` | `retention.note_days` for each kind, `retention.memory_file_days`; the same job |
| Everything about a user | `POST /v1/privacy/erase`; `POST /v1/privacy/export` first returns all of it as JSON |
| Events | after `eventbus.ttl_seconds` |
| Idempotency records | after 24 hours |
| Images that no message has named | after 24 hours |
| Webhook deliveries | after 30 days |

`retention.flow_state_days` deletes graph flows that ended so long ago (90 days). One that waits for the user or for an operator stays.

The action ledger and the audit chain stay in every case. An operation whose result is not known keeps its target locked for this user, also after the conversation is deleted. They record what was done in other systems, and the audit chain names users by a pseudonym. A conversation with an active run is not deleted; cancel the run first.

`wallet-assistant-admin verify-audit` recalculates the hashes of the audit chain. Several chains and a copy elsewhere: [operations.md](operations.md#audit-trail).
