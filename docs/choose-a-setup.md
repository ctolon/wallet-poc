# Choose a setup

Which services, which settings and how many processes: for a first try, for a small installation, and for many users. Start small. Every step below changes configuration only, and most can be taken later without losing data.

```mermaid
flowchart TD
  q{Who uses it?} -- only you --> dev[On your machine<br/>make dev]
  q -- a team --> small[One machine<br/>Compose, PostgreSQL, Redis]
  q -- customers, or it must not stop --> many[Several machines<br/>Kubernetes, managed services]
  small -- a limit is reached --> measure[Measure which one,<br/>see below] --> many
```

The last one, complete and with every connection: [reference-architecture.md](reference-architecture.md).

## Three setups

| | On your machine | One machine | Several machines |
|---|---|---|---|
| Start | `make dev` | `docker compose up -d` | [kubernetes.md](kubernetes.md) |
| `environment` | `development` | `production` | `production` |
| `database.url` | Its own PostgreSQL; `sqlite=1` for a file | PostgreSQL | PostgreSQL with a standby and backups |
| `queue.backend` | `memory` | `postgres` | `redis`, with replicas |
| `eventbus.backend` | `memory` | `redis` | `redis` or `nats`, with replicas |
| `vector.backend` | `memory` | `pgvector`: no other server | The one your team already runs |
| `storage.backend` | `memory` | `filesystem` | `s3`, `azure_blob` or `gcs` |
| `embedding.provider` | `hash` | A real one | A real one |
| `rate_limit.backend` | `memory` | `redis` | `redis` |
| Model | Scripted, or a real one | Real, with `fallback_models` | Two providers, or a gateway in front |
| Workers | In the same process | One that does everything | One Deployment for each role |
| Profiles | none | `strict`, `private`, `frugal` as needed | these and `busy` |

`make dev` replaces the services of `deploy/config.yaml` by ones in memory, so the same file serves for all three. What is unsafe with real users is refused when `environment` is `production`: the start names every point at once.

### Without any server

One machine that must do without PostgreSQL and Redis can use SQLite for the queue, the events, the limits, the vectors, the files and the state of agents: [persistence.md](persistence.md#everything-in-sqlite). Only `database.url` has to stay PostgreSQL in production, because a SQLite database has no migrations.

## Profiles

A profile is a small file of settings for one purpose, in `src/wallet_assistant/config/profiles/`. Name the ones you want, in `app.env` or `kubernetes/production/settings.env`:

```sh
AGENTBURST_PROFILES=strict,private
```

| Profile | Purpose | What it costs |
|---|---|---|
| `strict` | Every changing tool asks again once text of strangers was read; an answer is shown after all of it has passed the guards; no `/docs`; schedules end after 30 days | More questions to the user, and answers appear at once instead of word by word |
| `private` | Conversations go after 90 days, notes after 90 to 365; users can switch their memory off; no amounts in notes | Agents remember less. **It deletes**: look at the days before you switch it on for existing conversations |
| `frugal` | Tokens per day and per answer, fewer requests, shorter messages, subagents one after the other | Heavy users are stopped |
| `busy` | More work at a time in each process, and 16 audit chains | More memory and database connections, see [below](#how-many-database-connections) |

- Your own values win: `deploy/config.yaml`, secrets and environment variables lie above the profiles. Of two profiles, the later one wins. So a profile has no effect on a setting that your file names.
- The numbers are a start, not a recommendation for your case. Copy a file under another name, change it, and it is a profile of your own.
- Try one on your machine: `AGENTBURST_PROFILES=strict make dev`.
- No profile sets a service, an address or a key; those belong in `deploy/config.yaml`.

## Choose the services

The rule for each: take what your team already runs and backs up. [adapters.md](adapters.md) has the details of each one.

### Queue

It only carries ids, a few for each answer. Every queue here is faster than the models, so speed is no reason to choose.

- **PostgreSQL**: nothing more to run, and jobs are in the same backup. Every role of every worker asks it five times a second, which starts to matter with dozens of them.
- **Redis**: when it is there anyway. Switch on its append-only file, or jobs that were waiting are lost when it dies. The scheduler finds such runs again after `runs.lease_seconds`.
- **NATS**: a small server made for this; three of them for replicas.
- **Kafka, RabbitMQ**: when your company runs them. Kafka cannot repeat one job alone, so a failing one holds up its neighbours.
- **SQS, Pub/Sub, Service Bus**: nothing to run, in the cloud where the rest is.
- **Temporal**: when people should see each job in a web page and start it again. With `temporal_mode: steps` they see every step of an answer, and any worker can go on with the next one. `temporal_mode: workflow` runs the agent itself inside Temporal, which is experimental: [temporal.md](temporal.md).

### Event bus

It carries every word of an answer while it is written, so this is the busiest part. Redis and NATS send a reader only the run it asked for. The others spare you a server and are fine for few answers at a time: PostgreSQL writes a transaction for each piece, and with Kafka or RabbitMQ every process reads everything. Nothing here is needed for long; losing it means that open streams end, and clients read the finished answer.
### Vector store and files

- Below about a million passages all of them are fast enough, and `pgvector` needs no other server. Beyond that look at the memory an index needs: [vector-stores.md](vector-stores.md).
- Changing the store or the embedding model later means indexing all documents again. The uploaded files are kept, so nothing has to be uploaded a second time.
- Files on a disk work as long as every process sees the same folder. With several machines take object storage.

### Models

- `fallback_models` in an agent helps when a provider fails. Take one from another provider.
- A gateway such as LiteLLM is worth it for several applications that share keys, budgets and logs. For this one alone it is one more thing that can fail.
- `external: true` or `false` in `llm.models` decides whether personal data is masked. Set it yourself for your own address.

## Before real users

1. `environment: production`, and `wallet-assistant-admin dry-run` ends without a problem.
2. Sign-in with your identity provider, and groups: [how-to/add-a-sign-in.md](how-to/add-a-sign-in.md).
3. A backup that you have restored once, with the encryption key in another place: [how-to/back-up-and-restore.md](how-to/back-up-and-restore.md).
4. Decide how long conversations stay: `retention`, or the profile `private`.
5. Limits for each user: `quota`, `rate_limit`, or the profile `frugal`.
6. Somebody gets the alerts, and the audit trail has [a second copy](operations.md#a-second-copy).
7. The application no longer has the Docker socket: [sandbox.md](sandbox.md#a-docker-daemon-of-its-own).

[threat-model.md](threat-model.md) says what is left for you.

## More users

Measure first. An answer spends nearly all its time waiting for the model, so a process holds many of them, and the first limit is usually the provider's.

| You see | The limit is | Change |
|---|---|---|
| `agentburst_run_seconds` grows, processes are idle | The provider: requests or tokens per minute | A higher limit there, a second provider, a smaller model for subagents |
| Background runs stay `queued`, workers are idle | `runs.worker_concurrency` | Raise it, then start more workers |
| CPU of the API near 100 % | One core for each process | More API processes; the autoscaler does it |
| CPU of a worker near 100 % | One core for each process | More workers with the role `runs`; let another one read documents |
| `too many connections`, or requests wait for the database | `database.pool_size`, or the server | See below |
| Many short waits when things are changed | The audit chain | `audit.chains`, [operations.md](operations.md#several-chains) |
| 503 with few users | `server.max_connections`: an open stream counts as one | Raise it, and the open files of the container |
| Search is slow | The index, or its memory | [vector-stores.md](vector-stores.md) |

What each part needs to grow:

| Part | How | Keep in mind |
|---|---|---|
| API | More processes, any number | They share nothing. A client may come back to another one while it reads a stream |
| Worker `runs` | More processes | Answers at a time = processes × `runs.worker_concurrency` |
| Worker `documents` | More processes | Reading a PDF takes a core and memory; keep it away from `runs` |
| Worker `scheduler` | One; a second one only for when it dies | |
| PostgreSQL | A larger machine | Everything is written to the first server; a replica only helps when it takes over |

Split the roles before you add workers: [operations.md](operations.md#roles-of-the-worker). The number of workers is fixed in the manifests; KEDA can follow the length of the queue.

### How many database connections

Each process keeps up to `database.pool_size` connections and opens as many again under load. `pgvector` has a pool of its own on top.

```text
(API processes + workers) × 2 × database.pool_size
(3 + 2) × 2 × 10 = 100
```

Keep the sum below `max_connections` of PostgreSQL, which is 100 unless somebody changed it, with room for migrations and operators. When it does not fit, lower `pool_size` first: a process rarely needs more than a few at the same moment, because answers wait for the model without holding one. With PgBouncer take the session mode; the others are not tested, because the event bus listens on its connection.

### Try it before your users do

Point a load generator at an installation with the scripted model (`provider: fake`). That shows what the application, the database and the event bus can carry, without the provider's limit and its bill. Then repeat a small part of it with the real model.

## Connect what you have

| You have | Read |
|---|---|
| Keycloak, Entra ID, Okta or another identity provider | [how-to/add-a-sign-in.md](how-to/add-a-sign-in.md) |
| A model gateway, or models of your own | [how-to/add-a-model.md](how-to/add-a-model.md), [clients.md](clients.md) |
| A guardrail service, or Presidio | [how-to/connect-a-guardrail-service.md](how-to/connect-a-guardrail-service.md), [how-to/mask-names.md](how-to/mask-names.md) |
| Open Policy Agent, or rules in a service | [how-to/place-a-rule.md](how-to/place-a-rule.md) |
| Vault or a KMS | [how-to/keep-keys-in-a-kms.md](how-to/keep-keys-in-a-kms.md) |
| Documents in S3, Git, Drive or a website | [how-to/add-a-document-source.md](how-to/add-a-document-source.md) |
| Systems with an MCP server | [how-to/add-an-mcp-server.md](how-to/add-an-mcp-server.md) |
| Websites without an API | [how-to/add-a-browser.md](how-to/add-a-browser.md) |
| Prometheus and Grafana | [operations.md](operations.md#observability) |
| Another program that waits for answers | [how-to/add-a-webhook.md](how-to/add-a-webhook.md), [clients.md](clients.md) |
