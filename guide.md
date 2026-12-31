# Guide: how this project was set up, how to start it, where to go

## 1. Start it

Needs [uv](https://docs.astral.sh/uv/), Node.js 24, and a LiteLLM on this machine on port 4039 (`llm` in `deploy/config.yaml`). `make up` needs Docker Compose instead of uv and Node.js.

```sh
git clone https://github.com/ctolon/wallet-poc.git && cd wallet-poc
make dev      # development, without Docker
```

Then open http://localhost:3100 and choose a person. Ctrl-C stops everything.

```sh
make up       # production setup, in Docker
make down     # stop it, keeping the database
make logs     # follow the API, the worker and the web application
```

Both use the same ports, so run one of them at a time.

Before the first start, run `make init` and put the LiteLLM key into `app.env` as `LLM_API_KEY`. Without a key, `make dev` starts with a scripted model that only follows keywords.

### What each one starts

| | `make dev` | `make up` |
|---|---|---|
| Processes | wallet-mcp, API with the worker inside, web | containers: wallet-mcp, api, worker, web, postgres, ceph, and `migrate`, which runs once and exits |
| Database, checkpoints, memory | SQLite in `data/dev` | PostgreSQL |
| Queue, live events | SQLite | PostgreSQL |
| Vectors | SQLite | pgvector |
| Files | `data/dev/files` | Ceph, through S3 |
| Settings | `deploy/config.yaml` with `deploy/config.dev.yaml` on top | `deploy/config.yaml` |

`make dev` runs `scripts/dev.sh`: it installs the packages if needed, starts wallet-mcp and waits for it, then starts the web application and the API. The first start also creates the database and the assistant.

## 2. Addresses

### For people

| Address | What | Login |
|---|---|---|
| http://localhost:3100 | The chat. Leads to `/login` or `/chat` | Choose one of four people, no password |
| http://localhost:3100/account | My data: what the assistant remembers, download, delete | The same |
| http://localhost:3100/admin | Admin console, starting with usage | Administrator key |
| http://localhost:3100/admin/assistants | Prompt, tools and versions of the assistant, and "Try it" | Administrator key |
| http://localhost:3100/admin/knowledge | Knowledge bases; needs `features.rag` | Administrator key |
| http://localhost:3100/admin/keys | API keys | Administrator key |
| http://localhost:3100/admin/feedback | Thumbs up and down | Administrator key |
| http://localhost:3100/admin/audit | Who changed what | Administrator key |
| http://localhost:3100/admin/webhooks | Webhooks; needs `features.webhooks` | Administrator key |
| http://localhost:3100/admin/system | What is switched on | Administrator key |

The administrator key:

- With `make dev`: printed in the terminal at the start, and kept in `data/dev/secrets/dev_admin_key`.
- With `make up`: `make admin-key n=alex` creates one and shows it once.

### For developers

| Address | What |
|---|---|
| http://localhost:8000/docs | API documentation |
| http://localhost:8000/openapi.json | The same as a file |
| http://localhost:8000/playground | Try the assistant and see every step. Only with `make dev`; needs the administrator key |
| http://localhost:8000/health/ready | Is the API ready, with its database, queue and events |
| http://localhost:3100/api/health | Is the web application up |
| http://localhost:8100/health | Is wallet-mcp up. Only with `make dev` |
| http://localhost:8100/mcp | Endpoint for MCP clients; a browser gets 405. Only with `make dev` |

`make gateway` adds http://localhost:8090, the API behind a gateway that checks a JWT: [README](README.md#sign-in-at-a-gateway).

All of them listen on this machine only. With `make up`, wallet-mcp, PostgreSQL and Ceph have no port on the host. Change the ports of Docker in `.env`: `WEB_PORT`, `API_PORT`, `GATEWAY_PORT`.

## 3. Things to try

| Person | Ask | What happens |
|---|---|---|
| Emma Wilson | What did I spend my money on this month? | A table by category |
| Emma Wilson | Freeze my card ending in 9032 | Asks before reading the cards, and again before freezing |
| Emma Wilson | Send 25 euros to Liam for lunch | Checks the balance and the limits, then asks you to approve |
| Liam Carter | Send 900 euros to Emma | Refuses, because there is not enough money |
| Noah Bennett | Write me a report about my spending last month | A summary, and two files to download below the conversation |
| Noah Bennett | Is there a double charge in my transactions? | Finds the music subscription of 24 December, charged twice |
| Sofia Rossi | What is Emma's balance? | Refuses: it only sees Sofia's wallet |
| Anyone | Remember that I want rounded amounts | Also holds in a new chat |

The Debug switch at the top right shows or hides reasoning, tool calls and results.

To try it in the terminal, run `make wallet` in one window and `make chat user=noah.bennett` in another.

## 4. How it was set up

**1. Generated from the template**, with every adapter and option, so that no code is missing:

```sh
uvx cookiecutter gh:ctolon/cookiecutter-agentburst-pydantic-ai
```

Main answers: LiteLLM with `go-deepseek-flash`, queue and events on PostgreSQL, pgvector, Ceph, `all_adapters` and `all_llm_providers` on. All answers are in `.template.json`.

**2. Added wallet-mcp**, a FastMCP server with four made-up wallets in `wallet-mcp/data/users.json`.

**3. Connected the user to the wallet:**

```mermaid
flowchart LR
  login[Person chosen at login] --> web[Web, port 3100]
  web -- "X-Wallet-User: emma.wilson" --> api[API and agent, port 8000]
  api -- "X-Wallet-User: emma.wilson" --> mcp[wallet-mcp, port 8100]
  api --> llm[LiteLLM, port 4039]
```

The web server sets the header from the signed session. The browser cannot set it, and no wallet tool takes a user as an argument.

**4. Chose what is active** in `deploy/config.yaml`, and what differs in development in `deploy/config.dev.yaml`.

**5. Changed the web application:** login with four people, new colours, example questions, texts of the approval cards, the debug view and the "Thinking" bubble.

**6. Created the secrets** with `make init`, and copied the key of LiteLLM into `app.env`. Git ignores `app.env`, `.env`, `data/` and `deploy/secrets/`.

### Where things are

| To change | File |
|---|---|
| Features, model, adapters, approvals | `deploy/config.yaml` |
| Adapters in development | `deploy/config.dev.yaml` |
| Keys, and overrides such as `FEATURES__DEBUG=false` | `app.env` |
| Ports and which containers run | `.env` |
| Wallet data and tools | `wallet-mcp/data/users.json`, `wallet-mcp/server.py` |
| People on the login page | `web/src/lib/demo-users.json` |
| Sending money, the spending report | `src/wallet_assistant/agent_runtime/flows/own/` |
| The example gateway | `docker-compose.gateway.yml`, `deploy/gateway/envoy.yaml` |
| Names of tools in the chat | `web/src/lib/tools.ts` |

Restart after a change. The prompt and tools under `agents.seed` only count for a new installation; later, change them in the admin console.

The table of switches (debug, memory, documents, rate limit, Redis) is in [README.md](README.md#switches).

## 5. When something is wrong

| What you see | What to do |
|---|---|
| A port is in use | `ss -ltnp \| grep -E ":(3100\|8000\|8100) "` names the process. Often the other of `make dev` and `make up` is still running |
| The assistant does not answer | Check that LiteLLM runs on port 4039 and that `LLM_API_KEY` in `app.env` is right |
| `make up` does not finish | `docker compose ps -a`, then `docker compose logs api migrate` |
| A frozen card is active again, a transfer is gone | wallet-mcp keeps changes only until it restarts |
| Start again from nothing | Development: stop it and delete `data/dev`. Docker: `docker compose down -v`. Both delete all conversations |

## 6. Before real people use it

- The login asks for no password. Set `WEB_AUTH_MODE=oidc` in `.env`.
- The Ceph in Docker is a demo and loses its files when it stops. Point `storage` in `deploy/config.yaml` to your own.
- Set `features.debug: false`.
- The Kubernetes manifests do not include wallet-mcp yet.
- The Qwen3 embedding is prepared in the configuration but was never tried against a vLLM server.
