# Wallet Assistant

A digital wallet chatbot, proof of concept

People choose who they are, ask about their wallet in a chat, send money, download a spending report, and approve what touches their cards or their money. The data is made up and comes from `wallet-mcp`, a small [FastMCP](https://gofastmcp.com) server. The assistant is built with [Pydantic AI](https://pydantic.dev/docs/ai/), the API with FastAPI, the web application with Next.js.

```mermaid
flowchart LR
  browser[Browser] --> web[Web, Next.js]
  web -- "X-User-Id and X-Wallet-User: emma.wilson" --> api[API and worker]
  api -- "X-Wallet-User: emma.wilson" --> mcp[wallet-mcp]
  api --> llm[LiteLLM, DeepSeek]
  api --> state[(SQLite or PostgreSQL)]
```

The browser cannot choose the wallet: the web server sets `X-Wallet-User` from the signed session and drops what the browser sends. The model cannot either, because no wallet tool takes a user as an argument.

## Quick start

Step by step, with every address: [guide.md](guide.md).

Put the key of LiteLLM into `app.env` as `LLM_API_KEY` (`make init` creates the file). Its address and the model, `go-deepseek-flash`, are in `deploy/config.yaml`.

| | Development | Production |
|---|---|---|
| Start | `make dev`, Ctrl-C stops it | `make up`, `make down` stops it |
| Needs | [uv](https://docs.astral.sh/uv/) and Node.js 24 | Docker Compose |
| Database, checkpoints, memory | SQLite in `data/dev` | PostgreSQL |
| Queue and live events | SQLite | PostgreSQL |
| Vectors | SQLite | pgvector |
| Files | `data/dev/files` | Ceph, through S3 |
| Settings | `deploy/config.yaml`, then `deploy/config.dev.yaml` on top | `deploy/config.yaml` |

- Chat: http://localhost:3100
- Admin console: http://localhost:3100/admin, with a key from `make admin-key n=alex`, or the one `make dev` prints
- API documentation: http://localhost:8000/docs

Before real people use it: the Ceph in `docker-compose.yml` is a demo that forgets its files when it stops, and the login asks for no password and only works on this machine. Set `storage.endpoint_url` with its keys, and `WEB_AUTH_MODE=oidc` in `.env`.

## Switches

All in `deploy/config.yaml`, with comments beside them. Any of them can be overridden in `app.env`; restart afterwards.

| What | Now | To change it |
|---|---|---|
| Debug view | on | `features.debug: false`: people only see "Thinking", never reasoning, tool calls or results |
| Memory across conversations | on | `features.memory: false`: each conversation only knows itself |
| Search in earlier conversations by meaning | off: by words and dates | `features.semantic_recall: true` and a real model under `embedding`, see [docs/memory.md](docs/memory.md#by-meaning) |
| Pictures in messages | on | `features.images` |
| Approvals | `get_cards`, `freeze_card` and `send_money` | `hitl.tools`. No assistant can switch off the one for `send_money` |
| Sending money and spending reports | on | `features.graph_flows: false` |
| Protection of the assistant | on: tool results that give orders are withheld, a second model checks `freeze_card` and `transfer_money`, broken calls are repaired | `scan_tool_results`, `judge_calls` and `repair_calls` under `agents.seed`, later in the admin console |
| Limit for one answer | 100,000 tokens | `quota.tokens_per_run`; `quota.tokens_per_day` limits each user |
| Sign-in at a gateway | off | [`make gateway`](#sign-in-at-a-gateway) |
| Documents (RAG) | off | `features.rag: true` with the hash embedding, or the Qwen3 block below it |
| Rate limit | off | `features.rate_limit: true`; `rate_limit.backend: memory` or `redis` |
| Live events through Redis | off | `eventbus.backend: redis`, and `redis` in `COMPOSE_PROFILES` in `.env` |
| Speech, web search, sandboxes, schedules, A2A, MCP server, OpenAI-compatible API, AG-UI, tracing | off | their entry under `features` or in the same file |

The adapters nobody uses now (Milvus, Qdrant, MongoDB, Kafka, NATS, Vault and the others) are in the code and in `docker-compose.yml`: [docs/adapters.md](docs/adapters.md).

## The wallet server

`wallet-mcp/server.py` reads `wallet-mcp/data/users.json`: `emma.wilson`, `liam.carter`, `sofia.rossi` and `noah.bennett`. Dates count back from today. Its tools are `get_profile`, `get_balances`, `get_cards`, `list_transactions`, `get_spending_summary`, `freeze_card`, `check_transfer`, `send_money` and `get_transfer`; transfers and frozen cards are forgotten when the server restarts. For another person add them to that file and to `web/src/lib/demo-users.json`.

To connect a real wallet, name its MCP server in `mcp_servers.wallet`. A header alone proves nothing, so that server has to be out of reach for everyone but the assistant, or get a token instead: [docs/how-to/connect-accounts-of-users.md](docs/how-to/connect-accounts-of-users.md).

## Sending money and reports

Both are [graph flows](docs/graph-flows.md): code decides the order of the steps, and the assistant calls them as one tool.

```mermaid
flowchart LR
  ask([Send 25 euros to Liam]) --> read[Read<br/>the model finds name and amount]
  read --> check{Check<br/>contact, balance, limits}
  check -- not possible --> no([Says why])
  check -- possible --> approve{The user approves<br/>exactly these values}
  approve -- no --> no
  approve -- yes --> send[Send, once]
```

- `transfer_money` (`flows/own/transfer.py`, written with LangGraph): the application gives each transfer a reference of its own, which stays the same when a step runs again. If the answer of the wallet is lost, `get_transfer` asks for that reference. If the wallet does not know it either, nothing is sent again: the flow is held, and no other transfer to the same person leaves this user's wallet until an operator has [settled it](docs/how-to/resume-a-held-flow.md). To let it go on takes two operators (`flows.operator`).
- `spending_report` (`flows/own/spending_report.py`, written with pydantic-graph): totals, categories compared with the period before, payments that were charged twice or declined. The numbers are computed in code; the model only writes the sentences at the top. The user downloads a Markdown and a CSV file below the conversation.

An installation that already has its assistant does not get the new tools by itself: `agents.seed` only counts for a new one. Add `transfer_money` and `spending_report` to its tools in the admin console, and switch on files and results for the report.

## Sign-in at a gateway

`make gateway` starts everything with [Envoy](https://www.envoyproxy.io) in front of the API, on port 8090. It checks a JWT and passes on who the user is, as `X-User-Id` and `X-Wallet-User`. What the client sends in these headers is thrown away.

```sh
TOKEN=$(make -s gateway-token user=emma.wilson)   # stands in for the sign-in of your company
curl localhost:8090/v1/agents/assistant/invoke -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: application/json" -d '{"input": "What is my balance?"}'
```

For your own sign-in, change the issuer, the audience and the keys in `deploy/gateway/envoy.yaml`. What else production needs: [docs/gateway.md](docs/gateway.md).

## With the API


```sh
KEY=$(docker compose exec -T api wallet-assistant-admin create-key app --scope chat --scope act_as)
curl localhost:8000/v1/agents/assistant/invoke -H "X-API-Key: $KEY" -H "X-User-Id: emma.wilson" -H "X-Wallet-User: emma.wilson" \
  -H "Content-Type: application/json" -d '{"input": "Which cards do I have?"}'
```

The status is `interrupted`, and `approvals` holds the action that waits for the user. `RUN` is the `id` of that answer. Their decision, with `approvals[0].id` in place of the dots:

```sh
curl localhost:8000/v1/runs/$RUN/resume -H "X-API-Key: $KEY" -H "X-User-Id: emma.wilson" -H "X-Wallet-User: emma.wilson" \
  -H "Content-Type: application/json" -d '{"decisions": [{"approval_id": "...", "type": "approve"}], "mode": "wait"}'
```

## Where to change what

| What | Where |
|---|---|
| Your own tools (`greeting.py` and `messages.py` are examples) | `src/wallet_assistant/agent_runtime/tools/own/`, [guide](docs/how-to/add-a-tool.md) |
| What the model always knows, what it must not say | `context/own/` and `guards/own/` in `src/wallet_assistant/agent_runtime`, [guide](docs/how-to/add-a-context-source.md), [guide](docs/how-to/add-a-guard.md) |
| The assistant: prompt, subagents, files, memory, limits | The admin console or `/v1/agents`, [docs/agents.md](docs/agents.md) |
| Settings and feature switches | `deploy/config.yaml`; all of them: [docs/configuration.md](docs/configuration.md) |
| Settings and secrets from JSON files | `AGENTBURST_CONFIG=/path/config.json`, `AGENTBURST_SECRETS=/path/secrets.json`; the same form, the second one is optional. Environment variables win over secrets, secrets over the configuration |
| Environment variables that override them, and keys | `app.env` (the setting `a.b` is `A__B`) |
| Which services run, ports, web login | `.env` |
| What users read about each tool | `web/src/lib/tools.ts` |

The package of an adapter loads when it is first used. Packages of adapters you do not use may be missing; when one is needed, the error names the `uv sync --extra …` command. For a smaller image see `EXTRAS` in `.env`.

## Documentation

New here: [the first hour](docs/getting-started.md). Everything else: [docs/README.md](docs/README.md).

| To | Read |
|---|---|
| Understand it | [System design](docs/system-design.md), [architecture](docs/architecture.md), [the harness](docs/harness.md), [memory](docs/memory.md), [knowledge](docs/knowledge.md), [persistence](docs/persistence.md) |
| Set it up | [Choose a setup](docs/choose-a-setup.md), [configuration](docs/configuration.md), [adapters](docs/adapters.md), [security](docs/security.md), [live configuration](docs/live-configuration.md), [sandbox](docs/sandbox.md) |
| Run it | [Reference architecture](docs/reference-architecture.md), [hardening](docs/production-hardening.md), [operations](docs/operations.md), [Kubernetes](docs/kubernetes.md), [playground and terminal chat](docs/playground-and-chat.md) |
| Extend it | [Add a tool](docs/how-to/add-a-tool.md), [have several](docs/how-to/have-several.md) of something, [build a custom harness](docs/how-to/build-a-custom-harness.md) and the [other guides](docs/README.md#how-to) |

## Architecture

```
browser → web (session) → api, worker → application (use cases, ports) → domain
adapters and agent_runtime implement the ports; bootstrap.py puts everything together
```

`domain` and `application` import no framework, and only `agent_runtime` uses the harness. `make check` enforces it.

## Production architecture

This is where to go for many users, not what `make up` starts. There PostgreSQL is also the queue, the event bus and the vector store, and one container of each part runs. That is enough for one machine.

```mermaid
flowchart LR
  gw[Gateway<br/>TLS, sign-in] --> api[api]
  gw --> web[web] --> api
  api & worker[workers] --> pg[(PostgreSQL)] & redis[(Redis)] & models[Models, tools]
  worker --- nats[[NATS]]
  api & worker --> vec[(Vector store)] & s3[(Object storage)]
```

| Component | Its job |
|---|---|
| `api` | Requests, event streams and short answers. Keeps nothing itself, so any number may run |
| `worker` | Answers in the background, documents, webhooks, recovery and everything that repeats |
| `web` | The web application and the session of the browser |
| PostgreSQL | Everything that must not be lost: conversations, checkpoints, memory, approvals, audit log |
| NATS JetStream | The queue between `api` and `worker`. Carries ids only |
| Redis | Pieces of an answer while it is written, and rate limits |
| Vector store | Passages of documents, found by meaning |
| Object storage | Uploaded files and artifacts |

All of them in one drawing, with ports, numbers, settings and what happens when one fails: [docs/reference-architecture.md](docs/reference-architecture.md). NATS, Redis and the stores can be exchanged by configuration: [docs/adapters.md](docs/adapters.md).

## How it behaves

- **Runs.** `invoke` and `stream` run in the API process, `runs` goes through the queue to a worker; with Temporal in `steps` all three do. When a process dies, another worker continues from the checkpoint. A client that lost its connection continues with `GET /v1/runs/{id}/events` and `Last-Event-ID`.
- **Approval.** Every tool that changes something asks the user first. An approval works once, expires, and is tied to the arguments.
- **Action ledger.** A call that changes something is written down first and carries an idempotency key. A call whose answer was lost is not repeated, and neither is another one with the same target; its result is looked up. If that fails too, `wallet-assistant-admin actions` lists it and `wallet-assistant-admin settle` closes it.
- **Personal data.** E-mail addresses, phone numbers, IBANs, card numbers and Turkish identity numbers reach an external model as `<EMAIL_1>` and so on. Detection works by pattern; names and places need [Presidio](docs/how-to/mask-names.md). Conversations, approvals, notes and checkpoints are encrypted in the database, uploaded files before they are stored; passages are **not**, unless you [switch it on](docs/how-to/encrypt-passages.md), and vectors never are.
- **Images and speech.** Off by default: `features.images`, `features.speech`, [guide](docs/how-to/add-images-and-speech.md).
- **From other programs.** Claude Code, Codex, OpenCode, Pi and LiteLLM: [docs/clients.md](docs/clients.md).
- **Protection.** `guardrails` checks messages, tool results and answers, also while they are streamed, and removes keys from them. `quota.tokens_per_day` limits each user.
- **OpenAI-compatible API.** `POST /v1/responses`, which can also ask for approval, and `POST /v1/chat/completions`; `model` is the assistant's short name. Tools that need approval are only offered with `X-Thread-Id`.
- **AG-UI.** `POST /v1/agents/{name}/agui`, for clients such as CopilotKit.
- **A2A.** The card is at `/a2a/{name}/.well-known/agent-card.json`, the endpoint is `POST /a2a/{name}`. Set `a2a.public_url` when others reach it from outside.
- **Schedules.** `POST /v1/schedules` asks a question regularly, by cron expression.
- **Temporal.** Every job is a workflow: follow it at http://localhost:8233. Only ids and names of tools reach Temporal, never the text of a conversation. `queue.temporal_mode: steps` makes every step of an answer visible: [docs/temporal.md](docs/temporal.md).

## Before production

`ENVIRONMENT=production` refuses to start with unsafe settings (scripted model, missing encryption key, actions without approval, `hash` embeddings). The rest is up to you:

1. Delete the example tools and `adapters/demo`.
2. End TLS at the `proxy` service or your own proxy; the services only listen on `127.0.0.1`.
3. Back up the database and, somewhere else, the encryption key: [guide](docs/how-to/back-up-and-restore.md). Without the key, conversations cannot be opened. Read the [threat model](docs/threat-model.md), and name tools that read the web in `hitl.untrusted`.
4. The single-node services in Compose have no passwords and are meant for development; use your own clusters.
5. Switch the web login to OIDC: `WEB_AUTH_MODE=oidc`, `OIDC_*` and `WEB_SITE_URL` in `.env`; the callback is `<WEB_SITE_URL>/api/oidc/callback`. Limit `/admin` and `/api/staff*` to your internal network.
6. The Docker sandbox reaches the host's Docker socket, which equals root on the host: [docs/sandbox.md](docs/sandbox.md).

## Kubernetes

Plain manifests with kustomize, for Argo CD or `kubectl`: [docs/kubernetes.md](docs/kubernetes.md). The migration of every version runs before its pods.

## Development

```sh
make check      # lint, types, layer rules
make test       # unit and integration tests; starts PostgreSQL and Redis containers itself
make contract   # every adapter against its real service
make e2e        # against the running stack
make eval       # after changing the model: ready-made questions, src/wallet_assistant/evals/cases.yaml
make openapi    # after changing the API: writes the web client's types
```

Web: `cd web && npm ci && npm test && npm run build`; browser tests with `E2E_STAFF_KEY=abk_… npm run e2e`.
