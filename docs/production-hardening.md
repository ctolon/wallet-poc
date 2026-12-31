# Hardening for production

What to choose before real users arrive, and why. With `environment: production` the application refuses to start while something in the first list is missing. The second list is for you to decide.

## What the application insists on

| Rule | Setting |
|---|---|
| Somebody has to sign in | `auth.methods` is not empty |
| Hashes of keys cannot be guessed from the database | `auth.api_key_pepper` |
| Tokens are meant for this service | `auth.jwt.issuer` and `audience`, `auth.oidc.issuer` and `audience`; a shared secret has 32 characters or more |
| A gateway is a place, not the whole world | `auth.gateway.addresses` |
| Conversations are encrypted | `security.encryption_key`, or keys in a KMS |
| Changes wait for the user | `features.hitl`, `hitl.policy`; `allow_unapproved_writes` accepts the risk |
| No scripted model | `llm.models` |
| External models see no personal data | `features.pii_masking` |
| Agents write no code for this process | `features.agent_code`; `allow_agent_code` accepts the risk |

`wallet-assistant-admin dry-run` checks all of it against your configuration and asks every service whether it answers.

## What you decide

### Sign-in

| Choose | When | Because |
|---|---|---|
| `oidc` | You have an identity provider | Keys rotate by themselves, and people who leave lose access |
| `api_key` with `act_as` | A backend or a gateway of yours calls | One secret to rotate: `POST /v1/admin/api-keys/{id}/rotate` |
| `gateway` | The gateway can only send identity headers | [gateway.md](gateway.md): close the network around it |
| not `basic` | | Passwords in a configuration file are for small teams |

Give each program its own key with the smallest scopes. `admin` is for people, from the internal network: serve it with a deployment of its own and `api.serve`.

### Keys and secrets

- Keep secrets out of files: a [reference](configuration.md#references-to-secrets) to your secret manager.
- Keep the encryption key in a KMS ([keep-keys-in-a-kms.md](how-to/keep-keys-in-a-kms.md)): then a copy of the database and of the configuration together still open nothing.
- Back the key up apart from the database. Without it nothing can be read again.

### Database, queue and events

- PostgreSQL with TLS (`sslmode=verify-full`), a user of its own, and point-in-time recovery. Not SQLite.
- The connections of all processes together have to stay below `max_connections`: [how to count them](choose-a-setup.md#how-many-database-connections).
- The queue and the event bus carry ids and encrypted events, so both may be shared, but give them a user and TLS.
- The queue `memory` and the event bus `memory` lose work with the process.

### Models

- Name a `fallback_models` with another provider, so that an outage there is not yours.
- Set `quota.tokens_per_day` and `quota.tokens_per_run`. A loop then costs a known amount.
- Mark models in your own network as internal only if they are: masking is left out for them.

### Agents

| Setting | Recommended | Because |
|---|---|---|
| `hitl.untrusted` | `["web_search", "fetch_page", "mcp:*", "search_knowledge"]`, whichever you have | Text of strangers may contain instructions; from then on every change asks |
| `features.guardrails` with a model of your own | For open user groups | Patterns find secrets, not intentions |
| `agents_may_skip` | off | An agent's definition should not weaken a rule |
| `sandbox.network` | off, or an allow list | A command that reads secrets cannot send them away |
| Sandbox | `kubernetes`, `microvm` or a hosted one rather than `docker` | Containers share the kernel of the host |
| `features.debug`, `features.playground` | off | Both show prompts and tool results |
| `api.accept_client_tools` | off, unless you need it | Descriptions of tools from a request reach the model |

The threats behind these: [threat-model.md](threat-model.md).

### Network

- TLS ends at your proxy. Only the proxy reaches port 8000; the metrics on 9464 are for Prometheus alone.
- `api.allowed_hosts` names your host, `api.docs` is off, `api.cors_origins` names websites and never `*` together with credentials.
- `kubernetes/base` closes what comes in. `kubernetes/egress` closes what goes out: put your addresses in first, see [kubernetes.md](kubernetes.md#what-may-leave-the-pods).
- Webhooks go to public addresses only; the metadata service of a cloud cannot be reached through them.

### Data

- `retention.conversation_days`: what is gone cannot leak. `retention.note_days` does the same for notes.
- `audit.copy_to`: a second copy of the audit log where the administrators of the database cannot change it.
- Practise a restore. A backup that nobody has restored is a hope.

### Scaling

- Two or more pods of everything, with a disruption budget. A run whose process dies goes on elsewhere after `runs.lease_seconds`.
- Workers wait for models, so CPU says little about them: scale by jobs, see [kubernetes.md](kubernetes.md#as-many-workers-as-there-are-jobs).
- Give the shutdown time: the grace period of the pods has to be longer than `runs.shutdown_seconds`.

## A complete example

```yaml
environment: production
auth:
  methods: [oidc, api_key]
  api_key_pepper: file:/run/secrets/api_key_pepper
  oidc: { issuer: https://login.example.com/, audience: wallet_assistant, user_claim: sub, groups_claim: groups }
security:
  encryption_key: file:/run/secrets/encryption_key   # or keys.wrap with a KMS
database: { url: file:/run/secrets/database_url, pool_size: 10 }
api:
  docs: false
  allowed_hosts: [chat.example.com]
llm:
  default: main
  models:
    main: { provider: openai, model: your-model, api_key: env:OPENAI_API_KEY }
embedding: { provider: openai_compatible, base_url: https://embeddings.example.com/v1, model: your-embedding-model, dimensions: 1024, api_key: env:EMBEDDING_API_KEY }
features: { hitl: true, guardrails: true, pii_masking: true, rate_limit: true, debug: false, playground: false }
hitl:
  policy: writes
  agents_may_skip: false
  untrusted: [search_knowledge, web_search, fetch_page, "mcp:*"]
quota: { tokens_per_day: 200000, tokens_per_run: 100000 }
rate_limit: { requests_per_minute: 120, runs_per_minute: 20 }
retention: { conversation_days: 365 }
```

## Before the first user

- [ ] `wallet-assistant-admin dry-run` reports no problem with the production configuration
- [ ] A request without credentials gets 401, one for a conversation of somebody else 404
- [ ] The database cannot be reached from the internet, and neither can port 8000 without the proxy
- [ ] The example tool `send_message` and the agents you do not need are gone
- [ ] A write tool shows the user exactly what will be sent
- [ ] Alerts arrive: name a receiver in `deploy/alertmanager/alertmanager.yml`, stop all workers and wait for the message ([operations.md](operations.md#observability))
- [ ] The backup was restored once, with its key
- [ ] Somebody has read [how-to/react-to-an-incident.md](how-to/react-to-an-incident.md) and tried to revoke a key and to switch an agent off
- [ ] `make evals` passes with the real model
