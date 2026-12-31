# Reference architecture for production

One complete installation that you can copy: which servers there are, what each one does, and what is connected to what. [choose-a-setup.md](choose-a-setup.md) compares the alternatives, and [production-hardening.md](production-hardening.md) has the settings that make it safe.

It is meant for customers or a whole company, where one machine may fail without anybody noticing. For a single team, one machine with PostgreSQL and Redis is enough.

```mermaid
flowchart TB
  users([Users]) -->|1| edge
  programs([Your programs, other agents]) -->|1| edge
  edge[Load balancer, WAF<br/>and API gateway<br/>TLS, sign-in]
  idp[Identity provider<br/>Keycloak, Entra ID, Okta]
  edge -.->|2| idp

  subgraph app [Application, stateless: Kubernetes]
    direction LR
    web[web × 2<br/>session of the browser]
    api[api × 2 to 6<br/>REST, short answers, streams]
    runs[worker runs × 2 and more<br/>background answers]
    docs[worker documents × 1<br/>reads and indexes]
    sched[worker scheduler × 2<br/>outbox, recovery, webhooks]
  end
  edge -->|3| web -->|4| api
  edge -->|4| api

  subgraph data [Data, with replicas and backups]
    direction LR
    pg[(PostgreSQL<br/>primary and standby<br/>conversations, checkpoints,<br/>memory, approvals, audit)]
    redis[(Redis, with failover<br/>live events, rate limits)]
    nats[[NATS JetStream × 3<br/>queue: ids of jobs]]
    vec[(Vector store<br/>Milvus or pgvector<br/>passages of documents)]
    s3[(Object storage<br/>uploaded files, artifacts)]
  end
  api -->|5| pg
  runs -->|5| pg
  sched -->|5| pg
  sched -->|6| nats
  nats -->|7| runs
  nats -->|7| docs
  docs -->|8| s3
  docs -->|8| vec
  runs -->|9| vec
  runs -->|10, 11| redis
  api -->|10, 11| redis

  subgraph ai [Models and tools]
    direction LR
    llmgw[Model gateway, optional<br/>LiteLLM]
    llm[Model providers<br/>two of them, or vLLM]
    emb[Embedding model]
    mcp[Your systems<br/>MCP, REST, A2A]
    box[Sandbox<br/>apart from everything]
  end
  runs -->|12| llmgw --> llm
  docs -->|13| emb
  runs -->|14| mcp
  runs -->|15| box
  subgraph ops [Operations]
    direction LR
    secrets[Secret manager, KMS<br/>keys and passwords]
    prom[Prometheus, Alertmanager,<br/>Grafana, logs, traces]
    backup[(Backups, second copy<br/>of the audit log)]
  end
  app -.->|16| secrets
  prom -.->|17| app
  pg -.->|18| backup

  classDef own fill:#dbeafe,stroke:#1d4ed8,color:#0f172a
  classDef store fill:#dcfce7,stroke:#15803d,color:#0f172a
  classDef other fill:#fef3c7,stroke:#b45309,color:#0f172a
  class api,runs,docs,sched,web own
  class pg,redis,nats,vec,s3 store
  class llmgw,llm,emb,mcp,box other
```

Blue is this project, green keeps data, yellow is what agents use.

The drawing leaves out lines that repeat: every process of the application reaches PostgreSQL and Redis, and `api` reaches the same models, tools and stores as `worker runs`. Dotted lines are not part of an answer.

## What each component does

| Component | Its job | Why this one | How many | When it fails |
|---|---|---|---|---|
| Load balancer, WAF, gateway | TLS, limits for each address, and sign-in if your company has it there | What you already run | 2 | Nobody gets in; answers in the background go on |
| Identity provider | Who somebody is, and their groups | What you already run | | Nobody new can sign in; tokens that were issued count until they expire |
| `web` | Session of the browser. It holds the API key, so the browser never sees one | Part of this project | 2 | The other one takes over |
| `api` | REST, streams, short answers | Part of this project; keeps nothing itself | 2 to 6, by CPU | Another one goes on. A client continues its stream with `Last-Event-ID` |
| `worker runs` | Answers in the background | Apart from `api`, so that both grow by themselves | 2 and more, by jobs | Another one goes on from the last checkpoint after `runs.lease_seconds` |
| `worker documents` | Reads files, makes passages and vectors | A PDF takes a core and memory; an answer must not wait for it | 1 and more | Documents stay `queued` |
| `worker scheduler` | Moves jobs from the database to the queue, takes over the work of dead processes, deletes what is old. The role `webhooks`, which delivers webhooks, is a small worker beside it | One would do; the second only waits | 2 | New background work does not start until it is back |
| PostgreSQL | **The only place where the truth is.** Conversations, checkpoints, memory, approvals, action ledger, outbox, audit log | Transactions: a run and its job are written together, so neither gets lost | Primary and standby in another zone, replicated synchronously | The application stops until the standby takes over, then it connects again. See [below](#when-something-fails) |
| NATS JetStream | Hands jobs to workers. It carries ids and no content | Small, made for this, keeps messages on three servers | 3 | Jobs wait in the outbox, and nothing is lost |
| Redis | Pieces of an answer while it is written, and the counters of the rate limit | The fastest for many readers, one for each stream | Primary and replica, with failover behind one address | Streams end. With `rate_limit.backend: redis` every request to the API fails, because each one is counted. Background answers go on |
| Vector store | Finds passages of documents by meaning | `pgvector` up to about a million passages, because it needs no other server; Milvus beyond that | As its makers advise | Answers come without documents. It can be built again from the files |
| Object storage | Uploaded files and artifacts, encrypted | Every process sees the same files, on any machine | A managed one, or Ceph | No uploads and downloads |
| Model gateway | One place for keys, budgets and logs of several applications | Only with several applications; otherwise the model wrapper does the same | 2 | Every answer fails, so give it the care you give the API |
| Model providers | The model itself | Two, so that `fallback_models` has somewhere to go | 2 | The next one of `fallback_models` answers |
| Embedding model | Turns text into vectors, for documents and for the search in earlier conversations | A small model on your own machine keeps texts inside | 1 to 2 | Search goes on with words alone where it can |
| Your systems | What agents may read and change | Behind MCP or a tool of yours, with rights of the user | | The agent gets an error and says so |
| Sandbox | Runs commands that a model wrote | Never on the machines of the application | For each conversation | Commands fail, everything else works |
| Secret manager, KMS | Passwords, and the key that opens the other keys | A stolen copy of the database opens nothing | A managed one | Running processes go on; new ones do not start |
| Prometheus, Grafana, Alertmanager | Shows that something is wrong before users say so | Rules and a dashboard are in `deploy/` | 1 to 2 | You are blind, users notice nothing |
| Backups, copy of the audit log | The way back | In another account, so that one stolen password cannot delete both | | Test it, see [back-up-and-restore.md](how-to/back-up-and-restore.md) |

## What is connected to what

The numbers are those of the drawing. A firewall or a network policy has to allow these connections. "Every process" means `api` and all workers: each of them opens its connections to PostgreSQL, the queue, Redis, the vector store and the object storage when it starts, also when its role needs only some of them, and does not start without.

| | From | To | Port | What goes across | Who it is |
|---|---|---|---|---|---|
| 1 | Users, programs | Load balancer | 443 | Requests | Session, token or API key |
| 2 | Gateway, `web`, `api` | Identity provider | 443 | Sign-in, public keys for tokens | Client secret |
| 3 | Load balancer | `web` | 3000 | Pages, requests of the browser | |
| 4 | Gateway, `web` | `api` | 8000 | Requests and event streams | API key with `act_as`, or a token |
| 5 | Every process | PostgreSQL | 5432 | Everything that is kept; contents are encrypted | A user of its own, TLS |
| 6 | Every process | NATS | 4222 | Ids of jobs. `scheduler` publishes them | User and password or a token, in the URL; TLS with `tls://` |
| 7 | NATS | Workers | 4222, opened by the worker | Ids of jobs | the same |
| 8, 9 | Every process | Vector store, object storage | 19530 for Milvus, 443 | `documents` writes passages and vectors, `api` and `runs` search and read files | Token, access key |
| 10 | Every process | Redis | 6379 | Events of an answer, encrypted; counters | Password, TLS |
| 11 | Redis | `api` | 6379, opened by `api` | The same events, on to the client | the same |
| 12 | `api`, `runs` | Models | 443 | Messages. Personal data is masked before an external model | API key |
| 13 | Every process | Embedding model | 443 | Passages, questions | API key |
| 14 | `api`, `runs` | Your systems | 443 | Calls of tools; changes only after approval | Key, or the token of the user |
| 15 | `api`, `runs` | Sandbox | depends on the provider | Commands, files | |
| 16 | Every process | Secret manager, KMS | 443 | Keys, at the start and when they change | Identity of the pod |
| 17 | Prometheus | Every process, not `web` | 9464 | Numbers, no content | Network only |
| 18 | PostgreSQL, `scheduler` | Backups, copy of the audit log | 443 | Backups, audit entries | A user that may only write |
| | `webhooks` | Receivers of webhooks | 443 | Events of runs, signed | |
| | `documents` | Sources of documents, if you follow any | 443 | Files | A key for each source |
| | The migration job, KEDA | PostgreSQL | 5432 | The schema; the number of jobs | KEDA: a user of its own that may only read |

NATS and Redis never see a readable message of a user.

## The way of one answer

```mermaid
sequenceDiagram
  participant C as Client
  participant A as api
  participant P as PostgreSQL
  participant S as scheduler
  participant N as NATS
  participant W as worker runs
  participant R as Redis
  participant M as Model
  C->>A: POST /v1/agents/assistant/runs
  A->>P: run and job, in one transaction
  A-->>C: 202, id of the run
  C->>A: GET /v1/runs/{id}/events
  A->>R: listen
  S->>P: new jobs?
  S->>N: id of the job
  N->>W: id of the job
  W->>P: take the run, load conversation and memory
  loop until the answer is complete
    W->>M: messages
    M-->>W: text, calls of tools
    W->>R: pieces of the answer
    R-->>A: pieces
    A-->>C: pieces
    W->>P: checkpoint
  end
  W->>P: answer, usage, audit
```

`invoke` and `stream` go a shorter way: `api` does the work of the worker itself, without scheduler and NATS. When it dies, the scheduler hands the run to a worker.

## Where an agent remembers

There is no separate server for memory. It lives in PostgreSQL, so it is in the same backup, encrypted with the same key, and deleted with the user.

| Kind | Kept in | Reaches the model |
|---|---|---|
| Short term: this conversation | PostgreSQL, checkpoints | The last messages word for word, older ones as a summary |
| Long term: facts about a user | PostgreSQL, notes | In every answer, up to 8000 tokens |
| Long term: what was said before | PostgreSQL, conversations and `run_vectors` | What a search by words and meaning finds |
| Knowledge: your documents | Vector store and object storage | The best passages |

[memory.md](memory.md#short-term-and-long-term) has the settings.

## When something fails

- **Do not deploy during an outage.** Processes that run go on without the queue, Redis or the vector store, but new ones do not start. Rollouts, autoscaling and restarts have to wait.
- **PostgreSQL has to replicate synchronously.** With an asynchronous standby the last transactions may be missing after a failover, and with them entries of the action ledger, which keeps an action from happening twice. If you accept that, treat a failover like a restore: [what happened after the backup](how-to/back-up-and-restore.md#what-happened-after-the-backup).
- **Redis needs `maxmemory-policy noeviction`** and an alert on its memory. Otherwise it drops counters or events when it is full.
- **A secret has leaked, or an agent does harm:** [how-to/react-to-an-incident.md](how-to/react-to-an-incident.md).

## The settings

Put these beside the ones of [production-hardening.md](production-hardening.md#a-complete-example), which has sign-in, keys and limits:

```yaml
environment: production
database:
  url: file:/run/secrets/database_url # postgresql://…?sslmode=verify-full
  pool_size: 5 # see below
queue: { backend: nats, url: env:NATS_URL } # tls://…
eventbus: { backend: redis }
rate_limit: { backend: redis }
redis: { url: env:REDIS_URL } # rediss://…
vector: { backend: milvus, url: https://milvus.example.com, api_key: env:VECTOR_API_KEY }
storage: { backend: s3, bucket: wallet-assistant-files }
llm:
  default: main
  models:
    main: { provider: openai_compatible, base_url: https://models.example.com/v1, model: your-model, api_key: env:LLM_API_KEY }
embedding: { provider: openai_compatible, base_url: https://embeddings.example.com/v1, model: your-embedding-model, dimensions: 1024, api_key: env:EMBEDDING_API_KEY }
audit: { copy_to: { backend: s3, bucket: wallet-assistant-audit, retain_days: 365 } }
```

- An adapter needs its package: create the project with that option or with `all_adapters`, see [adapters.md](adapters.md). This project was created with `postgres` as queue, `postgres` for events, `pgvector` for vectors and `ceph` for files. Every one of them fits into the same place of the drawing.
- The application creates its streams in NATS with one copy. Once they exist, give them three: `nats stream ls`, then `nats stream edit NAME --replicas 3` for each. The application leaves that setting alone.
- Redis needs one address that always leads to the primary, as managed services and the usual operators offer. The application does not speak to Sentinel or to a sharded cluster.
- Count database connections with the highest number of pods: [how many](choose-a-setup.md#how-many-database-connections). Ten processes with `pool_size: 10` already need more than the 100 that PostgreSQL allows by default, so raise `max_connections` or lower `pool_size`.
- With PgBouncer take the session mode, see [choose-a-setup.md](choose-a-setup.md#how-many-database-connections).

## A start for the sizes

These are values to begin with, not measurements. Run a load test with the scripted model first: [choose-a-setup.md](choose-a-setup.md#try-it-before-your-users-do).

| Component | CPU | Memory | Disk |
|---|---|---|---|
| `api`, each | 1 | 1 GB | |
| `worker runs`, each | 1 | 1 GB | |
| `worker documents` | 2 | 4 GB | |
| `worker scheduler`, `web`, each | 0.5 | 512 MB | |
| PostgreSQL, each | 4 | 16 GB | 100 GB SSD, growing with the conversations |
| NATS, each of 3 | 1 | 1 GB | 10 GB SSD |
| Redis, each | 1 | 2 GB | |

An answer spends its time waiting for the model. So the number of answers at a time is the number of `runs` workers × `runs.worker_concurrency` (16), and the first limit is usually the one of the provider.

## Smaller, and what you may leave out

| Leave out | Then | What you lose |
|---|---|---|
| NATS | `queue.backend: postgres` | One server less to run. Workers ask the database, which matters with dozens of them |
| Milvus | `vector.backend: pgvector` | Memory and CPU of PostgreSQL are shared with the search |
| Redis | `eventbus.backend: nats`, and limits at the gateway with `features.rate_limit: false` | Limits for each user instead of each address |
| Model gateway | Providers directly under `llm.models` | Budgets over several applications |
| Kubernetes | Two machines with Compose behind a load balancer | Processes move by hand when a machine fails |

PostgreSQL, a backup and the encryption key in another place are never optional.

## In which order

1. PostgreSQL, NATS, Redis, vector store, bucket. Each with its own user and TLS.
2. Secrets: `deploy/init.sh` makes valid values. Put them into the secret manager, and a copy of `encryption_key` somewhere else.
3. `kubernetes/production`: images, `settings.env`, ingress. If a gateway or a program calls the API directly, it also needs an ingress to `api` and a rule in `base/network-policy.yaml`, because only `web` may reach it. Under `replicas` add `{ name: worker-scheduler, count: 2 }`. Before you switch on `../egress`, open the ports of your own services in it, such as 19530 for Milvus. Switch on `../workers`, `../egress`, `../monitoring` and, if you have KEDA, `../keda`: [kubernetes.md](kubernetes.md).
4. `wallet-assistant-admin dry-run` in a pod. It asks every service and names every unsafe setting.
5. The list in [production-hardening.md](production-hardening.md#before-the-first-user).
6. Stop one thing after the other while somebody writes with an agent: a worker, an `api`, a NATS server, the primary of PostgreSQL. The column *When it fails* says what you should see.
