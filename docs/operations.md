# Operations

## Processes

| Command | Does |
|---|---|
| `wallet-assistant-api` | Serves HTTP, and runs the agents of `invoke` and `stream` requests (with [Temporal in `steps`](temporal.md) the workers do) |
| `wallet-assistant-worker` | Takes jobs from the queue and does what repeats |
| `wallet-assistant-admin` | Operator commands, see [below](#commands) |

### Roles of the worker

A worker does everything unless it is told otherwise: `wallet-assistant-worker runs documents`, or `worker.roles`.

| Role | Does | Scale by |
|---|---|---|
| `runs` | Background runs of agents | Conversations at a time; `runs.worker_concurrency` for each process |
| `documents` | Reads and indexes documents | Uploads |
| `webhooks` | Delivers webhooks | Slow receivers |
| `scheduler` | Publishes the outbox, recovers runs, periodic jobs | One is enough; several are safe |

```mermaid
flowchart LR
  db[(Outbox)] --> scheduler[scheduler] --> q1[[jobs-runs]] & q3[[jobs-webhooks]]
  scheduler --> q2[[jobs-documents]] --> documents[documents]
  q1 --> runs[runs]
  q3 --> webhooks[webhooks]
```

Every role must run somewhere. Without `scheduler` no job reaches a queue, and background runs stay `queued`.

- Compose: `docker-compose.workers.yml` has one container for each role; name both files in `COMPOSE_FILE` in `.env`, then `docker compose up -d --scale worker=3` gives the runs more room.
- Kubernetes: the component `kubernetes/workers` has one Deployment for each role; put it first under `components`.

### Serve only what is needed

`features` switches a function off for the whole installation. `api.serve` limits what one process answers, for example an internal API and a public one from the same image:

```sh
API__SERVE='["agents","conversations"]' wallet-assistant-api   # for the application
API__SERVE='["admin","agents"]' wallet-assistant-api           # for operators, in another network
```

| Name | Paths |
|---|---|
| `agents` | `/v1/agents`, with `invoke`, `stream` and `runs` |
| `conversations` | `/v1/runs`, `/v1/threads`, `/v1/approvals`, `/v1/privacy`, `/v1/capabilities` |
| `admin` | `/v1/admin` |
| `memories`, `webhooks` | `/v1/memories`, `/v1/webhooks` |
| `images`, `audio` | `/v1/images`, `/v1/audio` |
| `knowledge` | `/v1/knowledge-bases`, `/v1/files`, `/v1/document-sources` |
| `mcp_servers` | `/v1/mcp` |
| `schedules` | `/v1/schedules` |
| `openai` | `/v1/responses`, `/v1/chat/completions`, `/v1/models` |
| `agui` | `/v1/agents/{id}/agui` |
| `a2a` | `/a2a` |
| `mcp` | `/mcp` |

What is not served answers 404 and is missing from `/docs`. Naming a part whose feature is off stops the start.

## Look before starting

```sh
wallet-assistant-admin dry-run          # or: wallet-assistant-api --dry-run, wallet-assistant-worker --dry-run
wallet-assistant-admin dry-run --json
```

It puts everything together, asks every service whether it answers, prints the result and stops. Nothing is served and no job is taken. The exit code is 1 when something is wrong, so a pipeline can use it. The report lists versions, features, backends, models, tools and whether they ask, skills, and for every agent the parts of its harness.

The same report appears at every start (`telemetry.banner`; in production as one log record) and at `GET /v1/admin/harness` (`features.harness_info`). It contains no secrets and no addresses. The large letters are in `src/wallet_assistant/banner.txt`.

## Server

The defaults suit one process per container. In Kubernetes start more pods; on a single machine raise `server.processes`.

| Setting | Change it when |
|---|---|
| `server.implementation` | `granian` is a server written in Rust, with the extra `granian`. Measure before you switch: the time goes into the model, not into the server |
| `server.processes` | One machine with several cores. Needs a queue and an event bus outside the process |
| `server.loop` | `auto` takes uvloop when it is there |
| `server.threads` | Many blocking calls at a time: file storage, Docker, the documents role |
| `server.max_connections` | Protects memory. More are answered with 503; an open event stream counts as one |
| `server.keep_alive_seconds` | Must be longer than the idle timeout of the load balancer in front (uvicorn only) |
| `database.pool_size` | Per process. Under load a process opens more than that: [how to count them](choose-a-setup.md#how-many-database-connections) |
| `redis.max_connections`, `redis.event_connections` | Redis allows fewer clients. The second is for the event bus: every open stream holds one connection |

Temporary files, such as copies of skills, certificates and the numbers for `/metrics`, go to the temporary folder of the system. The environment variable `TMPDIR` names another one. It must exist and be writable for the user of the process.

There is no setting for gunicorn: uvicorn and granian start and replace their processes themselves.

## Health

| Path | Means | Use for |
|---|---|---|
| `/health/live` | The process answers | Liveness: restart it |
| `/health/ready` | Every service behind it answers, each within `api.health_timeout` | Readiness: send it no requests |

Neither needs a key. A worker has no HTTP port; its metrics port shows that it lives.

## Observability

Metrics for Prometheus are on port `telemetry.metrics_port` (9464) of every process:

| Metric | Labels |
|---|---|
| `agentburst_http_requests_total` | method, route, status |
| `agentburst_http_request_seconds` | method, route |
| `agentburst_runs_total`, `agentburst_run_seconds` | status |
| `agentburst_tokens_total` | direction |
| `agentburst_actions_total` | tool, outcome |
| `agentburst_actions_open` | |
| `agentburst_flows_held` | |
| `agentburst_jobs_unfinished` | kind: jobs that wait or are being worked on. The number to scale workers by |
| `agentburst_approvals_total` | tool, decision |
| `agentburst_guardrail_verdicts_total` | guard, place, verdict (`allowed` for models only) |
| `agentburst_jobs_total` | kind, outcome |
| `agentburst_sign_ins_refused_total` | method |
| `agentburst_dependency_up` | name |

`deploy/prometheus/alerts.yml` has rules for failing runs, errors, slow answers, services that are down, actions with an unknown outcome and graph flows that need an operator. `make alerts` tests them. Grafana has a dashboard in `deploy/grafana`.

**Langfuse**: `features.langfuse` and `telemetry.langfuse`. One trace for each run, with model calls and tools; personal data is masked. Feedback of users becomes a score. In Compose the profile `langfuse` starts a server.

**OpenTelemetry**: `telemetry.otlp_endpoint` sends spans of the HTTP requests over OTLP/HTTP.

**Logs** are lines for people in development and JSON in production. Every record of a request has its `X-Request-ID`. Personal data that the patterns recognise is removed.

## Periodic jobs

They run in the role `scheduler`. `worker.jobs` changes when: seconds, or a cron expression in UTC.

| Job | Default | Does |
|---|---|---|
| `recovery` | a third of `runs.lease_seconds` | Takes over work whose process died, expires approvals |
| `reconciliation` | 60 s | Looks up actions with an unknown outcome |
| `held_flows` | 60 s | With `features.graph_flows`: counts the flows that need an operator |
| `schedules` | 5 s | Starts the runs that are due |
| `document_sources` | 15 s | Follows the document sources that are due |
| `conversation_vectors` | 15 s | With `features.semantic_recall`: embeds new answers, see [memory.md](memory.md#by-meaning) |
| `conversation_messages` | 5 s | With `features.conversation_messages`: delivers what conversations wrote to each other |
| `dependencies` | 15 s | Measures `agentburst_dependency_up` |
| `retention` | 1 h | Deletes old conversations, notes, files of memory and ended graph flows, as `retention` says |
| `audit_copy` | 10 s | With `audit.copy_to`: sends it the new entries of the audit trail |
| `cleanup` | 1 h | Deletes idempotency records and token counts after a day, webhook deliveries after 30 days, sign-ins that have ended, and images no message has named |

```yaml
worker:
  jobs: { retention: "0 3 * * *", reconciliation: 30 }
```

Your own: [how-to/add-a-periodic-job.md](how-to/add-a-periodic-job.md).

## Commands

| `wallet-assistant-admin …` | |
|---|---|
| `migrate`, `wait --seconds 600` | Upgrade the database; wait until somebody else has |
| `new-migration MESSAGE` | For developers: write the migration for changed tables, see [how-to/add-a-table.md](how-to/add-a-table.md) |
| `seed` | Create the first agent, `assistant` |
| `create-key NAME --scope … --group …`, `ensure-key NAME FILE --scope …` | A new API key; register a key from a file |
| `hash-password` | For `auth.basic.users` |
| `dry-run` | [See above](#look-before-starting) |
| `actions`, `settle ID succeeded\|failed --note …` | Actions with an unknown outcome |
| `flows`, `flow-runs --status held`, `flow-run show\|history\|settle\|edit\|resume\|close\|approve\|reject ID` | Draw the graph flows; list those that ran; [let one go on](how-to/resume-a-held-flow.md) |
| `verify-audit` | Check the [audit chains](#audit-trail) |
| `rotate-key` | Encrypt everything again after [changing the key](how-to/change-the-encryption-key.md) |
| `keys`, `keys --new`, `keys --rewrap` | [Keys that the application stores](how-to/keep-keys-in-a-kms.md): list them, make the next one, lock them with another key |
| `config`, `config --rollback VERSION` | What was changed with [live configuration](live-configuration.md), and back to an earlier version. Works while the application does not start |
| `skills`, `skills --put FOLDER`, `skills --delete NAME` | Skills in the database |
| `mcp-tools SERVER` | Print the tools of an MCP server as JSON, for `mcp_servers.<name>.definitions`; `--token-from VARIABLE` when it wants a token |
| `chat` | Talk to an agent, [playground-and-chat.md](playground-and-chat.md) |
| `eval` | Ask an agent the questions of a case file, `src/wallet_assistant/evals/cases.yaml` |
| `eval-search FILE` | [Measure how well documents are found](how-to/add-an-evaluation.md#measure-the-search-alone), and compare settings |
| `openapi` | Print the description of the API |

In Compose: `docker compose exec api wallet-assistant-admin …`.

Backups: [how-to/back-up-and-restore.md](how-to/back-up-and-restore.md).

## Audit trail

Every change writes a row to `audit_logs` in its own transaction: who, what, on which thing. A row holds the hash of the one before, and a trigger refuses changes and deletions. `wallet-assistant-admin verify-audit` recalculates the hashes, and `GET /v1/admin/audit-logs` lists the rows.

### Several chains

The rows of a chain have to be written one after the other, so with one chain all changes wait for each other for the length of a commit. That is fine for most installations. With many approvals, schedules and actions at the same time, use more chains:

```yaml
audit: { chains: 16 }
```

| Chains | Entries per second | Wait, median |
|---|---|---|
| 1 | 308 | 128 ms |
| 4 | 790 | 51 ms |
| 16 | 2604 | 12 ms |

Measured with 40 changes at the same time against PostgreSQL in a container on one machine; yours will differ, the ratio less. Each chain is checked like the only one. Entries about the same thing are always in the same chain; between chains the time tells the order. The number may be raised or lowered at any time, once all processes run a version that knows this setting.
### A second copy

The trigger does not stop somebody who may change the database itself. For that, let the worker send every entry to a place they have no access to:

```yaml
audit:
  copy_to: { backend: s3, bucket: example-audit, region: eu-central-1, retain_days: 365 }
```

The bucket has to exist, with Object Lock if `retain_days` is set: then nobody can delete or change a copy for that long, not even the owner of the account. The credentials need `s3:PutObject`, and `s3:PutObjectRetention` for the lock. One object holds up to `batch` entries, a line of JSON each: `audit/<chain>/<first>-<last>.jsonl`.

```yaml
audit:
  copy_to: { backend: postgres, url: env:AUDIT_DATABASE_URL }
```

Another database, better on another server and with other administrators. Create the table there; the user in the address needs `INSERT` on it and nothing else:

```sql
CREATE TABLE agentburst_audit (
  chain integer NOT NULL, seq bigint NOT NULL, id text NOT NULL, created_at timestamptz NOT NULL,
  actor text NOT NULL, action text NOT NULL, resource text NOT NULL, detail jsonb NOT NULL,
  prev_hash text NOT NULL, hash text NOT NULL, PRIMARY KEY (chain, seq)
);
```

```yaml
audit:
  copy_to: { backend: kafka, url: "kafka:9092", topic: wallet-assistant-audit }
```

One record for each entry, with the chain as its key. Create the topic, with a retention that fits your rules. The connection has no TLS and no login, as with the other Kafka adapters here, so keep it inside your network.

- Entries arrive some seconds later, in order for each chain. After a crash some come twice; `chain` and `seq` name an entry.
- When the other place cannot be reached, nothing is lost and chat goes on. The job fails, which you see in the log, and catches up later.
- What was copied before is sent only once. To fill a new place, stop the worker and empty the table `audit_copied`.
- To find out whether somebody has changed the database, compare the `hash` of the same `chain` and `seq` in both.


## When something is stuck

| You see | Look at |
|---|---|
| Runs stay `queued` | Is a worker with the role `scheduler` running, and one with `runs`? `agentburst_dependency_up` for the queue |
| Runs fail with `worker_lost` | The process died several times: memory limit, or a tool that kills it |
| Runs fail with `timeout` | `runs.timeout_seconds`, `llm.models.<name>.timeout` |
| Runs fail with `agent_error` | The log of the process at `run failed`, with the traceback and the id of the run |
| `agentburst_actions_open` is above 0 | `wallet-assistant-admin actions`; ask the other system, then `settle`. Until then no other call with the same target is sent for that user |
| `agentburst_flows_held` is above 0, or runs fail with `needs_operator` | [how-to/resume-a-held-flow.md](how-to/resume-a-held-flow.md) |
| 409 on a new run | The conversation has an active run, maybe one that waits for an approval |

## Updates

A new version: run `wallet-assistant-admin migrate`, then start the new processes. Old ones may still run, as long as a migration only adds.

The migration `0005` changes how a graph flow is saved. A flow that waited for an approval before the update cannot go on after it, and its run fails without sending anything. Have waiting flows answered first, or ask the users to start again.

The workflow `update-dependencies` moves the packages of the harness to their newest releases once a week, runs the checks and opens one pull request, as a draft when a check fails. `make update` does the same on your machine. Pydantic AI and its harness are pinned to exact versions, because `agent_runtime` relies on details of them.

`make audit` lists known holes in the locked packages. The workflow `security` does the same for every change and once a week, and also looks into the images and for secrets in the history. `dependabot.yml` proposes new versions of the actions, the base images and the packages of the web application. `release` pushes the images of a tag `v1.2.3` with a list of their packages and a signed statement of their origin:

```sh
gh attestation verify oci://ghcr.io/OWNER/wallet-assistant-backend:1.2.3 --owner OWNER
```


A finding that cannot be repaired yet goes into `ignore-until-fixed` in `pyproject.toml` with a reason. It comes back by itself when there is a fix.

### Changes in the template

`.template.json` remembers the template, its commit and your answers. With it, a project can take over what has changed in the template since:

```sh
make upgrade                    # to the newest state of the template
make upgrade set=mcp=true       # the same state, another answer
uv run --no-project scripts/upgrade.py --check   # only say what would change
```

```mermaid
flowchart LR
  old[Template then,<br/>your answers] --> diff[What the template<br/>has changed]
  new[Template now,<br/>your answers] --> diff
  diff --> merge[Three-way merge<br/>with your code]
  yours[Your project] --> merge --> branch[Branch template-COMMIT]
  branch --> look[Read, solve conflicts,<br/>make check test] --> commit[Commit]
```

- It works on a new branch. Without conflicts it makes one commit there; with conflicts it stops before the commit. Your own branch does not change until you merge. The project has to be a Git repository without open changes.
- Where you and the template changed the same lines, the file has conflict markers. Everything else is merged, also into files you have changed or renamed.
- A project made from a template with uncommitted changes has no commit to compare with. Then name the one it is closest to: `--from COMMIT`.
- Run `wallet-assistant-admin migrate` afterwards. Migrations of the template and your own can carry the same number; then give yours the next one.
