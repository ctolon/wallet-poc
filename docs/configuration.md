# Configuration

## Where values come from

```mermaid
flowchart LR
  env[Environment variables<br/>A__B=...] --> wins
  dotenv[.env in the working folder] --> wins
  secrets[File in AGENTBURST_SECRETS] --> wins
  config[File in AGENTBURST_CONFIG<br/>deploy/config.yaml] --> wins
  profiles[Profiles in AGENTBURST_PROFILES] --> wins
  default[Default in settings.py] --> wins[Settings]
```

The first source that has a value wins, from top to bottom. Both files may be YAML or JSON and have the same form; keep what is secret in the second one, or name references in the first.

Profiles are ready sets of settings below your own files: [choose-a-setup.md](choose-a-setup.md#profiles).

- The setting `a.b.c` is the environment variable `A__B__C`. Lists and maps are written as JSON: `API__SERVE='["agents","conversations"]'`.
- In Compose, `deploy/config.yaml` is mounted into the containers and `app.env` holds the environment variables. The file `.env` belongs to Compose itself: services, ports, passwords.
- A name that does not exist in a section is ignored, so check a change with `wallet-assistant-admin dry-run`.

### References to secrets

Every setting may hold a reference instead of a value. It is resolved once, at the start:

| Reference | Reads |
|---|---|
| `env:NAME` | An environment variable |
| `file:/run/secrets/name` | A file, without the line break at its end |
| `vault:path#field` | HashiCorp Vault, KV version 2, with the settings in `vault` |
| `aws:name#field` | AWS Secrets Manager |
| `azure:name#field` | Azure Key Vault |
| `gcp:name#field` | Google Secret Manager, newest version |

`#field` picks a field of a secret that is JSON. A changed secret counts after a restart, or for the sections of [live-configuration.md](live-configuration.md) with the next change.

### Common changes

| Goal | Setting |
|---|---|
| Another model | `llm.models`, `llm.default` |
| Trust a company's certificate authority | `tls.ca_file` |
| Other time limits | `llm.models.<name>.timeout`, `runs.timeout_seconds`, `mcp_servers.<name>.timeout`, `sandbox.command_seconds` |
| Replace the rules every agent follows | `agents.ground_rules` |
| Give prompts a variable | `agents.variables`: `{company: Example}`, then `{{ company }}` in a prompt |
| Serve only a part of the API | `api.serve`, see [operations.md](operations.md#serve-only-what-is-needed) |
| Turn approvals on or off | `hitl`, see [security.md](security.md#approval-policy) |
| Change the first agent | `agents.seed`, before `wallet-assistant-admin seed` runs |

## All settings

The tables are written from the code by `docs/tables.py`, and a test compares them. After a change in `settings.py` run `python docs/tables.py`. `<name>` stands for a key of your choice and `[]` for an entry of a list.

<!-- settings: written by docs/tables.py -->

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `environment` | `development` or `test` or `production` | `development` | production refuses unsafe settings, see security.md |
| `allow_unapproved_writes` | true or false | `false` | Accept features.hitl=false in production |
| `allow_agent_code` | true or false | `false` | Accept features.agent_code in production |

### features

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `features.hitl` | true or false | `true` | Tools that change something ask the user first |
| `features.rag` | true or false | `true` | Knowledge bases: upload, indexing, `search_knowledge` |
| `features.semantic_recall` | true or false | `false` | `search_conversations` also finds what means the same, with the model under `embedding` |
| `features.memory` | true or false | `true` | The tools save_memory, forget_memory, search_conversations and read_conversation, and /v1/memories |
| `features.openai_compat` | true or false | `true` | /v1/responses, /v1/chat/completions and /v1/models |
| `features.agui` | true or false | `true` | /v1/agents/{id}/agui |
| `features.a2a` | true or false | `true` | /a2a, and the peers in `a2a.peers` as tools |
| `features.mcp_server` | true or false | `true` | /mcp: the agents as tools of other programs |
| `features.web_search` | true or false | `true` | The tools `web_search` and `fetch_page` |
| `features.mcp` | true or false | `false` | The tools of `mcp_servers` |
| `features.schedules` | true or false | `true` | /v1/schedules: runs by cron expression |
| `features.images` | true or false | `false` | /v1/images, and images in messages, for models that can see, see `images` |
| `features.speech` | true or false | `false` | /v1/audio: speech to text and text to speech, see `speech` |
| `features.guardrails` | true or false | `true` | The checks in `guardrails` |
| `features.pii_masking` | true or false | `true` | External models see `<EMAIL_1>` instead of an address |
| `features.webhooks` | true or false | `true` | /v1/webhooks and their delivery |
| `features.langfuse` | true or false | `false` | Traces and feedback scores in Langfuse |
| `features.rate_limit` | true or false | `true` | The limits in `rate_limit` |
| `features.playground` | true or false | `false` | /playground: a page to try agents and see every step. Operators then get `trace.*` events, which hold prompts and results in full |
| `features.debug` | true or false | `false` | Users may see the reasoning, tool calls and results of their own runs: they get `trace.*` events, which also hold the prompt. For demos and development |
| `features.agent_code` | true or false | `false` | Agents with writes_capabilities or writes_answer_formats write Python that runs in this process, with everything it may do. Only answers for somebody with agents:write offer it, and each piece of code waits for approval |
| `features.harness_info` | true or false | `true` | /v1/admin/harness |
| `features.live_config` | true or false | `false` | /v1/admin/config and /v1/admin/skills: change settings and skills while the application runs, see `live_config` |
| `features.skill_proposals` | true or false | `false` | The tool `propose_skill`: agents write skills that count once an administrator approves them. Needs live_config |
| `features.graph_flows` | true or false | `false` | The flows in agent_runtime/flows/own: steps in an order that code decides, as tools and as agents, see `flows` |
| `features.conversation_messages` | true or false | `false` | The tools `list_conversations` and `send_to_conversation`: conversations of one user write to each other |
| `features.mlflow` | true or false | `false` | Prompts from the MLflow Prompt Registry, see `mlflow` |

### api

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `api.serve` | list of `agents` or `conversations` or `flows` or `admin` or `memories` or `images` or `audio` or `knowledge` or `webhooks` or `openai` or `agui` or `a2a` or `mcp_servers` or `mcp` or `schedules` | empty | Parts of the API this process serves; every part whose feature is on when empty. `features` decides for the whole installation, this for one process |
| `api.host` | text | `0.0.0.0` | Address to listen on |
| `api.port` | number | `8000` | Port to listen on |
| `api.cors_origins` | list of text | empty | Websites whose scripts may call the API |
| `api.cors_methods` | list of text | `["*"]` | What those websites may use |
| `api.cors_headers` | list of text | `["*"]` | What those websites may send |
| `api.cors_credentials` | true or false | `false` | Browsers may send a remembered password along; needs named origins |
| `api.csrf` | true or false | `true` | Refuse changes that another website makes with a remembered password or without sign-in |
| `api.allowed_hosts` | list of text | empty | Accepted Host headers, such as api.example.com or *.example.com; every one when empty. Name the inner ones too: `localhost` for health checks, `api` for the web application |
| `api.security_headers` | map of text | empty | Replace or add response headers; an empty value removes one |
| `api.docs` | true or false | `true` | /docs and /openapi.json |
| `api.ignore_client_tools` | true or false | `false` | /v1/chat/completions: drop the tools and system prompt that coding tools send, instead of refusing them |
| `api.accept_client_tools` | true or false | `false` | /v1/responses: a request may describe functions of its own, which the client then runs. The descriptions reach the model, so whoever may call the API can write into the prompt |
| `api.max_body_kb` | number | `1024` | Uploads have limits of their own. With features.images there is room for one image more |
| `api.health_timeout` | number | `3` | For each dependency in /health/ready |

### server

How processes, threads and connections are used. The defaults suit one process per container.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `server.implementation` | `uvicorn` or `granian` | `uvicorn` | granian needs the extra `granian` |
| `server.processes` | number, at least 1 | `1` | Of the API in this container. In Kubernetes start more pods instead |
| `server.loop` | `auto` or `asyncio` or `uvloop` | `auto` | Event loop of the API and the worker; auto takes uvloop when it is installed |
| `server.threads` | number, at least 1 | empty | For blocking code such as file reading or the Docker client; Python's and AnyIO's own limits when empty |
| `server.max_connections` | number, at least 1 | empty | More are answered with 503. An open stream counts as one |
| `server.backlog` | number, at least 64 | `2048` | Connections that wait to be accepted |
| `server.keep_alive_seconds` | number, at least 1 | `5` | uvicorn only; must be longer than the timeout of a load balancer in front |

### auth

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `auth.methods` | list of `api_key` or `jwt` or `oidc` or `oauth2` or `basic` or `gateway` | `["api_key"]` | Any number, side by side. None at all makes everyone an administrator, which production refuses |
| `auth.api_key_pepper` | secret | empty | Mixed into the stored hashes of API keys; changing it makes every key invalid |
| `auth.jwt.audience` | text | empty | The token must be meant for this service |
| `auth.jwt.user_claim` | text | `sub` | Claim that holds the user's id |
| `auth.jwt.scope_claim` | text | `scope` | Claim that holds the scopes, as a list or separated by spaces |
| `auth.jwt.groups_claim` | text | `groups` | Claim that holds the groups of the user, as a list; `realm_access.roles` finds a claim inside another |
| `auth.jwt.default_scopes` | list of text | `["chat"]` | Used when the token names no scope of this application |
| `auth.jwt.timeout` | number | `5` | For questions to the identity provider |
| `auth.jwt.cache_seconds` | number, at least 0 | `300` | How long its answers are used: a withdrawn key or token works that long |
| `auth.jwt.secret` | secret | empty | HS256 and the like: the issuer signs with the same secret |
| `auth.jwt.public_key` | secret | empty | PEM, for RS256, ES256, EdDSA...: the private key stays with the issuer |
| `auth.jwt.jwks_url` | text | empty | Where the issuer publishes its public keys |
| `auth.jwt.algorithms` | list of text | empty | HS256 with a secret and RS256 and ES256 with public keys when empty |
| `auth.jwt.issuer` | text | empty | Must equal the token's `iss` |
| `auth.jwt.leeway_seconds` | number, at least 0 | `30` | Difference between the clocks that is accepted |
| `auth.oidc.audience` | text | empty | The token must be meant for this service |
| `auth.oidc.user_claim` | text | `sub` | Claim that holds the user's id |
| `auth.oidc.scope_claim` | text | `scope` | Claim that holds the scopes, as a list or separated by spaces |
| `auth.oidc.groups_claim` | text | `groups` | Claim that holds the groups of the user, as a list; `realm_access.roles` finds a claim inside another |
| `auth.oidc.default_scopes` | list of text | `["chat"]` | Used when the token names no scope of this application |
| `auth.oidc.timeout` | number | `5` | For questions to the identity provider |
| `auth.oidc.cache_seconds` | number, at least 0 | `300` | How long its answers are used: a withdrawn key or token works that long |
| `auth.oidc.issuer` | text | empty | As it stands in the tokens, such as https://idp.example.com/realms/main |
| `auth.oidc.algorithms` | list of text | `["RS256", "ES256"]` | Accepted signature algorithms |
| `auth.oidc.leeway_seconds` | number, at least 0 | `30` | Difference between the clocks that is accepted |
| `auth.oauth2.audience` | text | empty | The token must be meant for this service |
| `auth.oauth2.user_claim` | text | `sub` | Claim that holds the user's id |
| `auth.oauth2.scope_claim` | text | `scope` | Claim that holds the scopes, as a list or separated by spaces |
| `auth.oauth2.groups_claim` | text | `groups` | Claim that holds the groups of the user, as a list; `realm_access.roles` finds a claim inside another |
| `auth.oauth2.default_scopes` | list of text | `["chat"]` | Used when the token names no scope of this application |
| `auth.oauth2.timeout` | number | `5` | For questions to the identity provider |
| `auth.oauth2.cache_seconds` | number, at least 0 | `60` | How long an answer is used: a withdrawn token works that long |
| `auth.oauth2.introspection_url` | text | empty | The provider's introspection endpoint |
| `auth.oauth2.client_id` | text | empty | This service's account at the provider |
| `auth.oauth2.client_secret` | secret | empty | Its password |
| `auth.basic.users` | map of BasicUser | empty | By login name |
| `auth.basic.users.<name>.password_hash` | secret | required | From `wallet-assistant-admin hash-password` |
| `auth.basic.users.<name>.scopes` | list of text | `["chat"]` | What this user may do |
| `auth.basic.users.<name>.groups` | list of text | empty | Decides which agents and knowledge bases this user may use |
| `auth.basic.users.<name>.user_id` | text | empty | The login name when empty |
| `auth.basic.attempts` | number, at least 0 | `20` | Wrong passwords for one name from one address in attempts_minutes, before it has to wait. 0: no limit |
| `auth.basic.attempts_minutes` | number, at least 1 | `15` | How long a wrong password counts |
| `auth.gateway.addresses` | list of IPvAnyNetwork | empty | Where the gateway connects from, such as 10.0.3.0/24. Nothing else is believed |
| `auth.gateway.user_header` | text | `X-User-Id` | Holds the id of the user. The gateway has to replace what a client sends in it |
| `auth.gateway.groups_header` | text | empty | Holds the groups of the user, separated by commas |
| `auth.gateway.secret` | secret | empty | When set, the gateway also has to send it in X-Gateway-Secret |

### security

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `security.encryption_key` | secret | empty | Base64 of 32 random bytes |
| `security.old_encryption_keys` | list of secret | empty | Only decrypt. For the time in which the key changes, see how-to/change-the-encryption-key.md |
| `security.keys.store` | `config` or `database` or `mongodb` | `config` | `config`: they are encryption_key and old_encryption_keys. Otherwise the application makes them and keeps them there, locked |
| `security.keys.wrap` | `config` or `aws` or `azure` or `gcp` or `vault` | `config` | What locks the stored keys; `config` is encryption_key |
| `security.keys.wrap_key` | text | empty | Name, id or address of the key in the KMS |
| `security.keys.endpoint_url` | text | empty | aws only, a KMS address other than the usual one |
| `security.keys.url` | secret | empty | mongodb only |
| `security.keys.collection` | text | `encryption_keys` | mongodb only |
| `security.keys.refresh_seconds` | number, more than 0 | `60` | How often a process looks for new keys |
| `security.keys.timeout` | number, more than 0 | `10` | Seconds for one request to a KMS |
| `security.keys.activate_after_seconds` | number, at least 0 | `300` | How long a new key waits, so that every process has it before one uses it |

### tls

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `tls.ca_file` | text | empty | PEM file with certificates to trust besides the public ones, for every outgoing connection. PostgreSQL and Redis take theirs from the URL |

### database

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `database.url` | secret | `postgresql://wallet_assistant:wallet_assistant@localhost:5432/wallet_assistant` | Or sqlite:///path/to/file.db, for one machine and not for production |
| `database.pool_size` | number | `10` | Connections of each process |
| `database.connect_timeout` | number | `10` | Seconds |

### persistence

Where the steps of conversations and the files of agents are kept. Everything else is in `database`.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `persistence.checkpoints` | `database` or `sqlite` or `filesystem` | `database` | What a run continues from after a crash or an approval |
| `persistence.agent_files` | `database` or `sqlite` or `filesystem` | `database` | What agents keep in /memories/, and the other files and plans of agents |
| `persistence.path` | text | `./data/state` | filesystem: the folder, which processes on several machines have to share. sqlite: the folder of `state.db`, on a local disk |
| `persistence.encrypt_files` | true or false | `true` | filesystem only: false keeps the files of agents as plain text that you can read and edit; production refuses that |

### live_config

Changes while the application runs, with `features.live_config`. Everything not named in `sections` needs a restart.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `live_config.backend` | `database` or `filesystem` or `memory` | `database` | Where changes are kept. memory: until the process ends, for one process |
| `live_config.path` | text | `./data/live` | filesystem only. Processes on several machines need a disk that they share |
| `live_config.refresh_seconds` | number, more than 0 | `5` | How often each process looks for changes, also of the configuration files |
| `live_config.sections` | list of `agents` or `hitl` or `guardrails` or `quota` or `rate_limit` or `retention` or `llm` or `knowledge` or `mcp_servers` | `["agents", "guardrails", "quota", "rate_limit", "retention"]` | What the API may change. `llm` and `mcp_servers` decide where conversations and keys go, `hitl` what runs without the user, `knowledge` where documents come from |

### mlflow

Prompts from the MLflow Prompt Registry, with `features.mlflow`. Credentials: the variables of MLflow, such as MLFLOW_TRACKING_TOKEN.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `mlflow.tracking_uri` | text | `http://localhost:5000` | Address of the MLflow server |
| `mlflow.prompts` | map of text | empty | Name of the snippet, and the prompt in MLflow as `name@alias` or `name/version`. Agents take it in with Jinja's `include` |
| `mlflow.refresh_seconds` | number, more than 0 | `60` | How often to ask whether an alias has moved |
| `mlflow.timeout` | number, more than 0 | `30` | Seconds for all prompts together |

### redis

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `redis.url` | secret | `redis://localhost:6379/0` | rediss:// for TLS |
| `redis.max_connections` | number, at least 10 | `1000` | Of one process, for the queue and the rate limit |
| `redis.event_connections` | number, at least 10 | `10000` | Of one process, for the event bus: every open stream holds one |

### llm

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `llm.default` | text | `default` | The model of agents that name none |
| `llm.models` | map of ModelSettings | see below | By the name that agents use |
| `llm.models.<name>.provider` | `openai` or `anthropic` or `azure_openai` or `google_genai` or `bedrock` or `ollama` or `vllm` or `litellm` or `openai_compatible` or `deepseek` or `fireworks` or `groq` or `mistral` or `openrouter` or `together` or `xai` or `fake` | required |  |
| `llm.models.<name>.model` | text | required | Model name; the deployment name for azure_openai |
| `llm.models.<name>.base_url` | text | empty | Address of the service; the endpoint for azure_openai |
| `llm.models.<name>.api_key` | secret | empty | A reference such as env:LLM_API_KEY |
| `llm.models.<name>.api_version` | text | empty | azure_openai only |
| `llm.models.<name>.region` | text | empty | bedrock only |
| `llm.models.<name>.external` | true or false | empty | Text leaves the organisation. Decides PII masking. |
| `llm.models.<name>.prompt_caching` | true or false | `true` | anthropic only; other providers cache by themselves |
| `llm.models.<name>.keep_reasoning` | true or false | `false` | Give the model its own thinking back after each tool call of the same answer, for models that go on from it. Never saved; costs input tokens |
| `llm.models.<name>.responses_api` | true or false | empty | Use the OpenAI Responses API, which new OpenAI models need for tools. Default: only for `openai` |
| `llm.models.<name>.max_tokens` | number | `2048` | Longest answer; thinking counts too |
| `llm.models.<name>.timeout` | number | `60` | Seconds for one request |
| `llm.models.<name>.max_retries` | number | `2` | Of a request that failed for a technical reason |

### embedding

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `embedding.provider` | `openai_compatible` or `azure_openai` or `google_genai` or `bedrock` or `ollama` or `cohere` or `voyageai` or `hash` | `hash` |  |
| `embedding.model` | text | `text-embedding-3-small` | Model name; the deployment name for azure_openai |
| `embedding.base_url` | text | empty | Address of the service |
| `embedding.api_key` | secret | empty | A reference such as env:EMBEDDING_API_KEY |
| `embedding.api_version` | text | empty | azure_openai only |
| `embedding.region` | text | empty | bedrock only |
| `embedding.dimensions` | number | `256` | Length of the vectors. A change needs a new `vector.collection` |
| `embedding.send_dimensions` | true or false | empty | Ask the model for that length, for models that can shorten their vectors. Empty: only where it is known to work, see adapters.md |
| `embedding.batch` | number, at least 1 | `64` | Texts in one request; some services accept fewer |
| `embedding.query_prefix` | text | empty | Put before every question, for models that want it, such as `query: ` for E5 |
| `embedding.document_prefix` | text | empty | Put before every passage, such as `passage: ` for E5. A change needs indexing again |
| `embedding.external` | true or false | `true` | Text leaves the organisation, so personal data is masked |

### queue

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `queue.backend` | `nats` or `postgres` or `kafka` or `rabbitmq` or `redis` or `temporal` or `sqs` or `pubsub` or `service_bus` or `sqlite` or `memory` | `nats` |  |
| `queue.url` | secret | `nats://localhost:4222` | For service_bus the connection string |
| `queue.path` | text | `./data` | sqlite only: folder of `queue.db`, on a local disk |
| `queue.topic` | text | `wallet-assistant-jobs` | Start of the names: each role of the worker has a queue of its own, such as wallet-assistant-jobs-runs |
| `queue.group` | text | `wallet-assistant-workers` | Consumer group of the workers |
| `queue.max_deliveries` | number | `5` | After that many failures a job goes to the dead letters |
| `queue.api_key` | secret | empty | Temporal Cloud only |
| `queue.tls` | true or false | `false` | temporal only, for a server of your own; with `api_key` it is always on |
| `queue.namespace` | text | `default` | temporal only |
| `queue.temporal_mode` | `job` or `steps` or `workflow` | `job` | temporal only. `job`: one activity executes a run. `steps`: every answer of the model and the tools it calls are activities of their own. `workflow` (experimental): the agent runs inside a workflow, and every request to a model and every tool is an activity, see temporal.md |
| `queue.lost_after_seconds` | number, at least 15 | `45` | temporal only: silence after which a worker counts as dead |
| `queue.contents` | `database` or `storage` | `database` | temporal_mode `workflow` only: where large pieces of a conversation are kept that Temporal gets a reference to. `storage` is the file storage |
| `queue.contents_over_kb` | number, at least 1, at most 1500 | `256` | temporal_mode `workflow` only: what is larger is kept outside of Temporal |
| `queue.contents_days` | number, at least 1 | `7` | temporal_mode `workflow` only: when these pieces are deleted; at least as long as Temporal keeps finished workflows |
| `queue.region` | text | `us-east-1` | sqs only |
| `queue.project` | text | empty | pubsub only |

### eventbus

Carries the events of a run from the worker to whoever listens.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `eventbus.backend` | `redis` or `nats` or `postgres` or `rabbitmq` or `kafka` or `sqlite` or `memory` | `redis` |  |
| `eventbus.url` | secret | `nats://localhost:4222` | nats, rabbitmq and kafka; redis and postgres use the addresses in `redis` and `database` |
| `eventbus.path` | text | `./data` | sqlite only: folder of `events.db`, on a local disk |
| `eventbus.topic` | text | `wallet-assistant-events` | nats, rabbitmq and kafka: name of the stream or topic |
| `eventbus.ttl_seconds` | number, at least 60 | `3600` | How long a client can come back and read what it missed |

### vector

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `vector.backend` | `milvus` or `pgvector` or `qdrant` or `elasticsearch` or `opensearch` or `weaviate` or `chroma` or `redis` or `mongodb` or `pinecone` or `sqlite` or `filesystem` or `memory` | `milvus` |  |
| `vector.url` | secret | `http://localhost:19530` | Address of the store |
| `vector.api_key` | secret | empty | For stores that take a key |
| `vector.username` | text | empty | For stores with a login |
| `vector.password` | secret | empty | For stores with a login |
| `vector.collection` | text | `agentburst_chunks` | Collection, index or table |
| `vector.path` | text | `./data/vectors` | filesystem: the folder. sqlite: the folder of `<collection>.db`, on a local disk |
| `vector.region` | text | `aws/us-east-1` | pinecone only: cloud/region of a new index |
| `vector.timeout` | number, more than 0 | empty | Seconds for one request. Empty: 30 for elasticsearch, opensearch and qdrant, for the others what their client does |
| `vector.pool_size` | number, at least 1 | empty | Connections of one process. Empty: 5 for pgvector, for the others what their client does |
| `vector.cert_file` | text | empty | PEM file with the certificate this client shows. The authority to trust is in `tls.ca_file` |
| `vector.key_file` | text | empty | PEM file with the key, when it is not in `cert_file` |
| `vector.tls_verify` | true or false | `true` | Off accepts every certificate of the server: for tests only |
| `vector.metric` | `cosine` or `dot` or `l2` | `cosine` | How vectors are compared, for a new collection. sqlite, filesystem and memory always use cosine |
| `vector.index_type` | text | empty | Index of a new collection, such as `hnsw`. Empty: what the store takes by itself. This and the next four depend on the store, see vector-stores.md |
| `vector.index_params` | map of any value | empty | How the index of a new collection is built |
| `vector.search_params` | map of any value | empty | How it is searched; may change at any time |
| `vector.collection_params` | map of any value | empty | Shards, replicas, consistency and storage of a new collection |
| `vector.client_options` | map of any value | empty | Further options of the store's Python client; they win over the ones above |

### rerank

Reorders search results with a cross-encoder behind a Cohere-style `/rerank` API (vLLM, LiteLLM, Jina, Cohere).

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `rerank.url` | text | empty | Full address of the endpoint; empty turns reranking off |
| `rerank.model` | text | empty | Name of the model |
| `rerank.api_key` | secret | empty | Sent as a bearer token |
| `rerank.candidates` | number, at least 5, at most 200 | `30` | Passages that are reordered |
| `rerank.timeout` | number | `5` | Seconds; after that the original order counts |
| `rerank.external` | true or false | `true` | Text leaves the organisation, so personal data is masked |

### storage

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `storage.backend` | `s3` or `azure_blob` or `gcs` or `sqlite` or `filesystem` or `memory` | `filesystem` |  |
| `storage.path` | text | `./data/files` | filesystem: the folder. sqlite: the folder of `files.db`, on a local disk |
| `storage.bucket` | text | `wallet-assistant-files` | Bucket, or container for azure_blob |
| `storage.endpoint_url` | text | empty | s3 and gcs: a server other than the cloud's |
| `storage.region` | text | `us-east-1` | s3 only |
| `storage.access_key` | secret | empty | s3 only; empty uses the usual AWS places |
| `storage.secret_key` | secret | empty | s3 only |
| `storage.connection_string` | secret | empty | azure_blob only |
| `storage.encrypt` | true or false | `true` | Uploaded files are encrypted with security.encryption_key before they leave the application |
| `storage.max_file_mb` | number | `20` | Largest upload |
| `storage.timeout` | number | `60` | s3 only |

### knowledge

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `knowledge.search` | `hybrid` or `vector` or `words` | `hybrid` | vector: by meaning. words: by the words of the question, in the database. hybrid: both. Only what a mode needs is stored, so a change can need the documents to be indexed again |
| `knowledge.words_weight` | number, at least 0, at most 1 | `0.5` | hybrid: how much the search by words counts; the search by meaning gets the rest |
| `knowledge.fusion` | `rank` or `score` | `rank` | hybrid: rank adds up places, and needs no tuning. score adds up scores between 0 and 1, so a clear winner of one search stays ahead |
| `knowledge.rank_constant` | number, at least 1, at most 1000 | `60` | fusion rank: a small one makes the first places count much more than the next ones |
| `knowledge.neighbours` | number, at least 0, at most 3 | `0` | Passages before and after a found one that come along. Not with `search: vector`, which stores no passages in the database |
| `knowledge.per_document` | number, at least 1 | empty | Most passages from one document, so that a long one does not push out the others |
| `knowledge.passages` | number, at least 1, at most 50 | `5` | How many an agent gets for a question |
| `knowledge.min_score` | number | empty | Leave out passages whose score in the search by meaning is lower. The right value depends on `vector.metric` and the embedding model |
| `knowledge.encrypt_passages` | true or false | `false` | Passages are encrypted before they reach the vector store, and where an answer quotes them. Needs `search: vector`, because encrypted words cannot be searched. The vectors stay readable, and tell something about the text |
| `knowledge.language` | text | `simple` | For the search by words in PostgreSQL: `simple` takes words as they are, `english`, `german`, `turkish`... also find other forms |
| `knowledge.max_filtered_documents` | number, at least 1, at most 10000 | `2000` | Up to so many document ids are sent to the vector store with a filter. When more fit, more passages are asked for and filtered afterwards |
| `knowledge.chunks.size` | number, at least 200, at most 4000 | `1200` | Most characters in a passage |
| `knowledge.chunks.overlap` | number, at least 0, at most 1000 | `150` | Characters that a passage repeats from the one before, unless a heading separates them |
| `knowledge.chunks.by_headings` | true or false | `true` | End a passage where a new section starts |
| `knowledge.parser.url` | text | empty | Such as http://docling:5001; empty reads only what the application can read itself |
| `knowledge.parser.api_key` | secret | empty | The value of DOCLING_SERVE_API_KEY there |
| `knowledge.parser.use` | `when_needed` or `always` | `when_needed` | always: also for files that the application could read, for better tables and headings in PDFs |
| `knowledge.parser.languages` | list of text | empty | For text recognition, such as `en` or `de`; the server's default when empty |
| `knowledge.parser.timeout` | number, more than 0, at most 540 | `300` | Seconds for one file |
| `knowledge.parser.max_unpacked_mb` | number, at least 1 | `100` | Size of an Office file once unpacked, which protects from files that grow while they are read |
| `knowledge.sources` | map of DocumentSourceSettings | empty | By name |
| `knowledge.sources.<name>.type` | text | required | filesystem, s3, github, gitlab, google_drive, web, or one of your own |
| `knowledge.sources.<name>.knowledge_base` | text, at least 1 long | required | Name of the knowledge base; it is created if there is none |
| `knowledge.sources.<name>.every_minutes` | number, at least 0 | `60` | 0: only when asked |
| `knowledge.sources.<name>.metadata` | map of text | empty | Given to every document, for filters |
| `knowledge.sources.<name>.allowed_groups` | list of text | empty | Who gets to see its documents; everybody who may read the knowledge base when empty |
| `knowledge.sources.<name>.include` | list of text | empty | Shell patterns for paths, such as `*.pdf` or `contracts/*`; everything when empty |
| `knowledge.sources.<name>.exclude` | list of text | empty | Patterns that are left out |
| `knowledge.sources.<name>.path` | text | empty | Folder; for s3 the prefix, for google_drive the id of the folder |
| `knowledge.sources.<name>.url` | text | empty | s3, github, gitlab: a server of your own |
| `knowledge.sources.<name>.bucket` | text | empty | s3 only |
| `knowledge.sources.<name>.region` | text | `us-east-1` | s3 only |
| `knowledge.sources.<name>.access_key` | secret | empty | s3 only; empty uses the usual AWS places |
| `knowledge.sources.<name>.secret_key` | secret | empty | s3 only |
| `knowledge.sources.<name>.repository` | text | empty | github: owner/name; gitlab: group/project or its number |
| `knowledge.sources.<name>.ref` | text | `main` | github and gitlab: branch, tag or commit |
| `knowledge.sources.<name>.token` | secret | empty | github and gitlab: only needs to read the repository |
| `knowledge.sources.<name>.credentials` | secret | empty | google_drive: the JSON key of a service account, such as file:/run/secrets/drive.json |
| `knowledge.sources.<name>.urls` | list of text | empty | web: single pages |
| `knowledge.sources.<name>.sitemaps` | list of text | empty | web: every page that these list |
| `knowledge.sources.<name>.timeout` | number, more than 0 | `60` | Seconds for one request |
| `knowledge.sources.<name>.options` | map of any value | empty | For a type of your own |

### vault

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `vault.url` | text | empty | Address of the server |
| `vault.token` | secret | empty | Token that may read the secrets |
| `vault.mount` | text | `secret` | Mount of the KV engine |
| `vault.transit_mount` | text | `transit` | Mount of the transit engine, for security.keys.wrap |
| `vault.timeout` | number | `10` | Seconds |

### aws_secrets

Credentials come from the usual AWS places: environment, profile or role.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `aws_secrets.region` | text | `us-east-1` | Region of the secrets |
| `aws_secrets.endpoint_url` | text | empty | A server other than AWS |

### azure_secrets

Credentials come from the usual Azure places: environment, managed identity or the az login.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `azure_secrets.url` | text | empty | https://&lt;name>.vault.azure.net |

### gcp_secrets

Uses the application default credentials.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `gcp_secrets.project` | text | empty | Id of the project that holds the secrets |

### agents

What all agents share. Everything else belongs to the agent itself: agent_runtime/config.py.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `agents.ground_rules` | text | `GROUND_RULES` in the code | Follows the prompt of every agent and subagent. The default tells the model to treat tool results as data |
| `agents.variables` | map of any value | empty | Values for the Jinja templates in prompts, besides `date` and `user_id`. Models see them: no secrets |
| `agents.snippets` | map of text | empty | Parts that several prompts share, by name. A prompt takes one in with Jinja's `include` |
| `agents.context.max_tokens` | number, at least 0 | `12000` | For all sources together; what comes last is cut first |
| `agents.context.source_seconds` | number, more than 0 | `5` | A source that takes longer is left out of the answer |
| `agents.context.sources` | map of ContextSource | empty | Other order or limit for a source, by name |
| `agents.context.sources.<name>.order` | number | empty | Lower comes first |
| `agents.context.sources.<name>.max_tokens` | number, at least 1 | empty |  |
| `agents.summary_prompt` | text | empty | How to summarise a long conversation; must contain {messages}. The library's own when empty |
| `agents.summarize_at_tokens` | number, at least 1000 | empty | Length at which a conversation is summarised, for agents that set none; 100000 when empty. Set it below the context of the model |
| `agents.summary_model` | text | empty | Name from llm.models that writes the summaries, such as a cheaper one; the agent's own model when empty. An agent may name another |
| `agents.keep_messages` | number, at least 1 | `10` | Newest messages that a summary leaves alone |
| `agents.keep_tokens` | number, at least 100 | empty | Instead of keep_messages: the newest messages up to this many tokens |
| `agents.keep_percent` | number, at least 1, at most 90 | empty | Instead of keep_messages: the newest messages up to this share of the length at which the summary is made |
| `agents.keep_tool_results` | number, at least 0 | `3` | Newest tool results that clearing leaves alone |
| `agents.max_parallel_delegations` | number, at least 0 | `0` | Subagents of one answer that work at the same time, for agents that set no number of their own; the others wait. 0: no limit |
| `agents.code_seconds` | number, at least 1 | `5` | Time limit of the code interpreter |
| `agents.code_memory_mb` | number, at least 8 | `64` | Memory of one interpreter, which this process gives |
| `agents.code_output` | number, at least 1000 | `20000` | Characters that the code may return |
| `agents.max_file_kb` | number, at least 1 | `1024` | Size of one file that an agent writes, outside of a sandbox |
| `agents.max_files` | number, at least 1 | `1000` | Files of one conversation, and of one user in /memories/ |
| `agents.max_artifact_mb` | number, more than 0 | `10` | Size of one file in /artifacts, for agents with `artifacts` |
| `agents.max_artifacts` | number, at least 1, at most 1000 | `200` | Files of one conversation in /artifacts |
| `agents.forward_headers` | list of text | empty | Headers of the client that your own tools find in ctx.client_headers |
| `agents.max_memories` | number, at least 1 | `100` | Notes that `save_memory` keeps for each user |
| `agents.memory_kinds` | list of `episode` or `procedure` | empty | More kinds of notes: `episode` adds the tool save_episode, for what happened and how it ended. `procedure` adds save_procedure, for how this user wants a task done |
| `agents.max_episodes` | number, at least 1 | `20` | Episodes of each user; the oldest makes room for a new one. All of them are in every request |
| `agents.max_procedures` | number, at least 1 | `20` | Procedures of each user. All of them are in every request |
| `agents.users_switch_memory` | true or false | `false` | Users may switch their memory off and on with PUT /v1/memories/settings. Off: agents neither read nor write any of it |
| `agents.refuse_in_notes` | list of `secrets` or `personal_data` or `amounts` | `["secrets", "personal_data"]` | What `save_memory` refuses, whatever the model decides: passwords and keys, numbers and addresses that name a person, amounts of money |
| `agents.code_folder` | text | `data/agent_code` | Where features.agent_code keeps what agents wrote, one folder for each. All processes need the same one |
| `agents.scan_notes` | true or false | `false` | Notes and skills that look like an attack, such as hidden instructions or a request to send data away, are not kept or used |
| `agents.cache_warnings` | true or false | `false` | Logs when a provider suddenly reads far less from its prompt cache, which makes long conversations expensive |
| `agents.timezone` | text | `UTC` | Where the users are, such as Europe/Istanbul: decides what `date` in a prompt is, and which day an earlier conversation belongs to |
| `agents.max_message_hops` | number, at least 1 | `4` | How many messages in a row conversations may cause among themselves, with features.conversation_messages |
| `agents.recall_this_conversation` | `after_summary` or `always` or `never` | `after_summary` | Whether agents also search and read the original messages of the conversation they are in: once a summary has replaced some of them, always, or never |
| `agents.recall_tools` | `one` or `separate` | `one` | one: `read_conversation` reads everything. separate: agents that have it get get_first_message, get_recent_messages, get_message and get_conversation_history instead, which small models choose more easily |
| `agents.recall_messages` | number, at least 1, at most 500 | `50` | How many exchanges are read at once from a conversation |
| `agents.recall_characters` | number, at least 1000 | `12000` | How long what is read at once may be; a single message gets at most a third of it |
| `agents.recall_results` | number, at least 1, at most 50 | `5` | How many earlier exchanges `search_conversations` returns at most |
| `agents.recall_extract` | number, at least 100 | `400` | Characters of a question and of its answer that `search_conversations` shows |
| `agents.recall_min_score` | number, at least -1, at most 1 | `0.3` | With features.semantic_recall: how alike (cosine) an earlier answer has to be. The right value depends on the embedding model |
| `agents.recall_embedded` | number, at least 200 | `4000` | With features.semantic_recall: characters of a question and of its answer that the embedding service gets. Counts for new answers |
| `agents.recall_seconds` | number, more than 0 | `5` | With features.semantic_recall: how long a search waits for the embedding service before it goes on with words alone |
| `agents.recall_runs` | number, at least 0, at most 2000 | `300` | How many of the user's newest answers `search_conversations` looks through |
| `agents.max_schedules` | number, at least 1 | `20` | Schedules of each user |
| `agents.schedule_days` | number, at least 0 | `0` | A schedule stops after this many days until its user switches it on again, which also takes over their present groups; 0 never stops one |
| `agents.seed` | map of any value | empty | Fields of the first agent that `wallet-assistant-admin seed` sets differently |

### flows

What happens to a graph flow when it waits for the user, or when its process dies.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `flows.save` | `steps` or `restart` | `steps` | steps: each step is saved before the next one, and the flow goes on where it was. restart: only the user's decisions are kept, and it starts again |
| `flows.save_by_name` | map of `steps` or `restart` | empty | The same for single flows |
| `flows.changed_arguments` | `stop` or `ask_user` or `first_wins` | `stop` | When a step runs again after a crash and asks for something else, and the first call certainly failed. stop: wait for an operator. ask_user: ask for an approval of the new call. first_wins: send nothing and give the step the first result. If the first call succeeded or its result is not known, the flow always stops |
| `flows.operator.edit` | `off` or `one` or `two` | `one` | Correct fields of its state, those that the flow names in `editable` |
| `flows.operator.resume` | `off` or `one` or `two` | `one` | Let it go on from its last saved step, once the result of every call is settled |
| `flows.parallel_approvals` | true or false | `false` | LangGraph: steps that run at the same time may ask for approvals. The flow goes on once all of them are decided |
| `flows.checkpoint_schema` | text | `langgraph` | LangGraph: schema for the state of flows in PostgreSQL, made by `wallet-assistant-admin migrate`. Not one that has other tables |
| `flows.experimental_temporal_workflow` | true or false | `false` | LangGraph with queue.temporal_mode workflow: a flow is one activity, and after a crash it goes on from its last saved step |

### actions

The ledger of operations that change other systems.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `actions.require_for_mcp_writes` | true or false | `false` | Refuse to start when a tool of an MCP server changes something and is not described under `actions` there |
| `actions.require_key` | true or false | `false` | Refuse to start when such a tool takes no idempotency key |

### hitl

Which calls wait for the user. The rule with the exact name decides, then the first fitting pattern, then `policy`.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `hitl.policy` | `writes` or `all` or `none` | `writes` | writes: tools that change something. all: every tool, the shell and changes to files. none: only what the rules name |
| `hitl.tools` | map of HitlTool | empty | By tool name or pattern: send_message, delete_*, mcp:github/* (a server), mcp:*, a2a:*, run_command, write_file |
| `hitl.tools.<name>.required` | true or false | `true` | Whether the call waits for the user |
| `hitl.tools.<name>.enforced` | true or false | `false` | An agent cannot skip it, whatever agents_may_skip says |
| `hitl.tools.<name>.decisions` | list of `approve` or `reject` | `["approve", "reject"]` | What the user may choose |
| `hitl.tools.<name>.expires_in_seconds` | number, more than 0 | `600` | Time to decide |
| `hitl.untrusted` | list of text | empty | Tools that bring in text of strangers, such as web_search, fetch_page, mcp:*, a2a:*. Once a conversation has used one, every tool that changes something asks, whatever the other rules say |
| `hitl.commands.ask` | list of text | empty | These wait for the user even if run_command does not |
| `hitl.commands.skip` | list of text | empty | These do not wait, if every command of the line is listed and nothing is redirected |
| `hitl.agents_may_skip` | true or false | `false` | Whether `approvals` of an agent may skip what `policy` and `tools` ask for |
| `hitl.question_expires_in_seconds` | number, more than 0 | `86400` | How long ask_user waits for the user |

### client_tools

A tool that the program in front of this API runs, such as one that opens a map or reads the position of a phone.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `client_tools.<name>.description` | text, at least 1 long, at most 1000 long | required | Tells the model when to use it |
| `client_tools.<name>.parameters` | map of any value | see below | JSON Schema of the arguments |

### skills

Skills besides the ones in src/wallet_assistant/skills. A name may exist only once.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `skills.sources` | list of SkillSourceSettings | empty | Read at the start, in this order |
| `skills.sources[].type` | `filesystem` or `github` or `gitlab` or `s3` or `postgres` | required |  |
| `skills.sources[].repository` | text | empty | github: owner/name; gitlab: group/project or its number |
| `skills.sources[].ref` | text | `main` | github and gitlab: branch, tag or commit |
| `skills.sources[].path` | text | empty | Folder that holds the skills, or the prefix in the bucket. filesystem also takes the folder of a single skill, or its SKILL.md |
| `skills.sources[].url` | text | empty | A server of your own: https://github.example.com/api/v3, https://gitlab.example.com or an S3 endpoint |
| `skills.sources[].token` | secret | empty | github and gitlab: only needs to read the repository |
| `skills.sources[].bucket` | text | empty | s3 only |
| `skills.sources[].region` | text | `us-east-1` | s3 only |
| `skills.sources[].access_key` | secret | empty | s3 only; empty uses the usual AWS places |
| `skills.sources[].secret_key` | secret | empty | s3 only |
| `skills.refresh_seconds` | number, at least 0 | `300` | How often to look for changes; 0 means only at the start |
| `skills.timeout` | number | `30` | Seconds for one request |
| `skills.max_mb` | number, at least 1 | `20` | All skills together |
| `skills.folder` | text | empty | Where skills of `sources` are kept while the application runs, each process in a folder of its own; the temporary folder of the system when empty |

### images

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `images.max_mb` | number, more than 0 | `5` | Largest image |
| `images.per_request` | number, at least 1 | `8` | Images a model is sent at once, the newest ones; earlier ones are only mentioned |
| `images.unmasked` | true or false | `false` | Send images to external models although personal data in them cannot be masked |

### speech

Each half works when it has an address.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `speech.transcription.base_url` | text | empty | Service with `/audio/transcriptions`, such as https://api.openai.com/v1 |
| `speech.transcription.api_key` | secret | empty | Sent as a bearer token |
| `speech.transcription.model` | text | empty | Name of the model |
| `speech.transcription.language` | text | empty | What people speak, such as `en`; the model finds out when empty |
| `speech.transcription.max_mb` | number, more than 0 | `25` | Largest recording |
| `speech.transcription.timeout` | number | `60` | Seconds for one recording |
| `speech.synthesis.base_url` | text | empty | Service with `/audio/speech` |
| `speech.synthesis.api_key` | secret | empty | Sent as a bearer token |
| `speech.synthesis.model` | text | empty | Name of the model |
| `speech.synthesis.voice` | text | empty | Voice when the client names none |
| `speech.synthesis.format` | `mp3` or `opus` or `aac` or `flac` or `wav` | `mp3` | Format when the client names none |
| `speech.synthesis.max_chars` | number, at least 1 | `4096` | Longest text |
| `speech.synthesis.timeout` | number | `60` | Seconds until the audio begins, and between its pieces |
| `speech.synthesis.external` | true or false | `true` | Text leaves the organisation, so personal data is removed from it |

### names

Finds names, addresses and more with an analyzer of Presidio, so that they are masked and put back like the rest. Off without `url`.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `names.url` | text | empty | Address of presidio-analyzer, such as http://presidio-analyzer:3000 |
| `names.language` | text | `en` | Language of the texts. The analyzer needs a model for it |
| `names.entities` | list of text | `["PERSON", "LOCATION"]` | What it looks for, by the names of Presidio. Empty: everything it knows |
| `names.min_score` | number, at least 0, at most 1 | `0.5` | How sure it must be |
| `names.ignore` | list of text | empty | Words that are never masked, such as the name of your company |
| `names.when_it_fails` | `refuse` or `allow` | `refuse` | refuse: no text goes to an external model without this check |
| `names.timeout` | number, more than 0 | `10` | Seconds for one text |
| `names.max_chars` | number, at least 1000 | `20000` | A longer text is looked at in parts that overlap |

### guardrails

Checks around the model. They complement hitl and the ledger, which do not depend on recognising text.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `guardrails.blocked_input` | list of text | `["(?i)ignore (all\|any\|the)? ?(previous\|prior\|above) instructions"]` | Regular expressions; a matching message is refused before the model sees it |
| `guardrails.blocked_output` | list of text | empty | Regular expressions; an answer that matches is stopped there and ends with blocked_answer |
| `guardrails.blocked_answer` | text | `I cannot help with that request.` | What the user reads instead of a refused text |
| `guardrails.redact_secrets` | true or false | `true` | Remove keys and tokens from tool results and answers |
| `guardrails.redact` | list of Redaction | empty | Other parts to remove |
| `guardrails.redact[].pattern` | text | required | Regular expression |
| `guardrails.redact[].replacement` | text | `[REMOVED]` |  |
| `guardrails.redact[].places` | list of `input` or `tools` or `output` | `["input", "tools", "output"]` |  |
| `guardrails.checks` | list of text | empty | Names of your own guards in agent_runtime/guards/own/, in this order |
| `guardrails.check_seconds` | number, more than 0 | `10` | Time limit of one of your own guards |
| `guardrails.when_a_check_fails` | `refuse` or `allow` | `refuse` | When a guard of your own raises an error or takes too long |
| `guardrails.models` | map of ModelGuard | empty | Models that judge texts, by a name of your choice |
| `guardrails.models.<name>.type` | `decision` or `safety` or `classifier` | required | decision: a chat model judges by `policy`. safety: a model trained for it that answers `safe` or `unsafe`, such as Llama Guard. classifier: a service that gives labels a score |
| `guardrails.models.<name>.places` | list of `input` or `tools` or `output`, at least 1 long | `["input"]` | Where it looks |
| `guardrails.models.<name>.action` | `refuse` or `flag` or `change` | `refuse` | refuse: what it blocks or wants to change is refused. flag: only count and log it, to try a guard out. change: go on with the text it returns, and refuse what it blocks; for the apis `guardrail` and `litellm` |
| `guardrails.models.<name>.when_it_fails` | `refuse` or `allow` | `refuse` | When it does not answer in time, or not in the expected form |
| `guardrails.models.<name>.for_all` | true or false | `true` | Every agent. Otherwise only those that name it in `guards` |
| `guardrails.models.<name>.model` | text | empty | decision and safety: a name from llm.models. classifier: what the service calls the model, if it asks |
| `guardrails.models.<name>.policy` | text | empty | decision: what to block, in words. May be a Jinja template and take in a snippet; a general policy when empty |
| `guardrails.models.<name>.ignore` | list of text | empty | Categories that do not count, such as S6 of Llama Guard |
| `guardrails.models.<name>.url` | text | empty | classifier: full address of the endpoint |
| `guardrails.models.<name>.api` | `tei` or `vllm` or `moderations` or `guardrail` or `litellm` | `tei` | classifier: `/predict` of Text Embeddings Inference, `/classify` of vLLM, `/moderations` as OpenAI has it, a service with the generic guardrail API of LiteLLM, or `/guardrails/apply_guardrail` of a LiteLLM proxy with `model` as the name of the guardrail |
| `guardrails.models.<name>.params` | map of any value | empty | guardrail: sent as `additional_provider_specific_params`. litellm: more fields of the request, such as `language` or `entities` |
| `guardrails.models.<name>.api_key` | secret | empty | classifier: sent as a bearer token |
| `guardrails.models.<name>.external` | true or false | `true` | classifier: text leaves the organisation, so personal data is masked |
| `guardrails.models.<name>.labels` | map of number | empty | classifier: from which score on a label counts. vllm: numbers of the classes, such as `1`. moderations: empty means what the service flags |
| `guardrails.models.<name>.answer` | text | empty | What the user reads; blocked_answer when empty |
| `guardrails.models.<name>.timeout` | number, more than 0 | `10` | Seconds for one text |
| `guardrails.models.<name>.max_chars` | number, at least 500 | `8000` | A longer text is judged in parts that overlap |
| `guardrails.judge_chars` | number, at least 80, at most 10000 | `400` | How much of a streamed answer the models get at a time; a larger value costs less and makes readers wait longer |
| `guardrails.output` | `stream` or `whole` | `stream` | stream: check the answer while it is sent. whole: send nothing before all of it has passed; needed for guards that must see the full answer |
| `guardrails.hold_chars` | number, at least 40, at most 5000 | `80` | What a streamed answer stays behind. Must be longer than anything blocked_output matches |

### quota

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `quota.tokens_per_day` | number, at least 0 | `0` | Per user over the last 24 hours; 0 means no limit |
| `quota.tokens_per_run` | number, at least 0 | `0` | Most tokens of one run, set aside when it starts, so that runs at the same time cannot pass the limit of the day together; 0 only looks at what was used before |

### sandbox

Where agents with `sandbox: true` run commands. Conversations never share a sandbox.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `sandbox.provider` | `docker` or `pod` or `opensandbox` or `openshell` or `kubernetes` or `microvm` or `microsandbox` or `e2b` or `daytona` or `modal` | `docker` |  |
| `sandbox.image` | text | empty | Container image or template; the provider's own when empty |
| `sandbox.work_dir` | text | `_WORK` in the code | Where commands start and files are kept. docker, pod, opensandbox and microsandbox; the others have a folder of their own |
| `sandbox.temp_dir` | text | `_TEMPORARY` in the code | Temporary files, TMPDIR of the commands. For the same providers. Programs that write to /tmp by name fail when it is elsewhere and policy.read_only is on |
| `sandbox.skills_dir` | text | empty | Where the files of an agent's skills are put; `skills` in temp_dir when empty |
| `sandbox.max_output` | number, at least 100000 | `200000` | Characters of an output that a command returns; the rest is cut. Files are read in pieces through it, so it cannot be smaller |
| `sandbox.max_transfer_mb` | number, at least 1 | `64` | What one command may send back, also as the content of a file. This process holds it in memory. e2b, kubernetes and microvm have a fixed limit of 10 MB |
| `sandbox.api_key` | secret | empty | For opensandbox, openshell and the providers with a server or cloud |
| `sandbox.url` | text | empty | Address of the server: opensandbox, openshell, and e2b or daytona that you run yourself |
| `sandbox.keep` | `run` or `conversation` or `persistent` | `conversation` | run: a new machine for every answer. conversation: one machine until lifetime_seconds are over. persistent: the work folder also outlives the machine, until the conversation is deleted (docker and pod) |
| `sandbox.lifetime_seconds` | number, at least 60 | `1800` | A machine ends after this time in every case |
| `sandbox.headers_as_env` | map of text | empty | Headers of the client as variables of every command, such as x-tenant-id: TENANT_ID. The agent can read them |
| `sandbox.command_seconds` | number, at least 1 | `60` | Longest command |
| `sandbox.start_seconds` | number, at least 1 | `120` | pod, opensandbox and openshell: how long a new sandbox may take |
| `sandbox.memory_mb` | number | `512` | Not used by the cloud providers and kubernetes |
| `sandbox.cpus` | number | `1` | Not used by the cloud providers and kubernetes |
| `sandbox.network` | true or false | `false` | Let commands reach the network |
| `sandbox.allowed_hosts` | list of text | empty | With network: only these hosts. opensandbox, openshell, microvm and microsandbox |
| `sandbox.runtime` | text | empty | docker: runsc (gVisor) or kata-runtime; pod: name of a RuntimeClass |
| `sandbox.policy.user` | text | `10001:10001` | Numbers of the user and the group; 0 is root. Also for opensandbox |
| `sandbox.policy.read_only` | true or false | `true` | Only the work folder and the temporary one can be written. Off lets commands install packages as root |
| `sandbox.policy.privilege_escalation` | true or false | `false` | Allows sudo and the like |
| `sandbox.policy.capabilities` | list of text | empty | Linux capabilities to keep, such as NET_RAW |
| `sandbox.policy.workspace_mb` | number, at least 1 | `256` | Size of the work folder |
| `sandbox.policy.tmp_mb` | number, at least 1 | `64` | Size of the temporary folder |
| `sandbox.policy.pids` | number, at least 16 | `256` | docker only; in Kubernetes the node sets it |
| `sandbox.policy.mounts` | list of text | empty | docker only: folders of the host as /host/path:/inside or /host/path:/inside:ro |
| `sandbox.policy.environment` | map of text | empty | Agents can read these: no secrets |
| `sandbox.policy.node_selector` | map of text | empty | pod only |
| `sandbox.policy.storage_class` | text | empty | pod with keep: persistent; the cluster's default when empty |
| `sandbox.jailer` | true or false | `true` | microvm only: confine the process of the virtual machine once more. Off inside a container, which does that itself and in which it cannot start |
| `sandbox.namespace` | text | `default` | kubernetes and pod |
| `sandbox.pool` | text | `sandboxes` | kubernetes only: the SandboxWarmPool; its template sets image, limits and network |
| `sandbox.connection` | `port-forward` or `in-cluster-pod-ip` | `port-forward` | kubernetes only: in-cluster-pod-ip when the application runs in the same cluster |

### a2a

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `a2a.public_url` | text | `http://localhost:8000` | Address written into agent cards |
| `a2a.peers` | map of A2APeer | empty | By name |
| `a2a.peers.<name>.url` | text | required | Address under which the agent card is found |
| `a2a.peers.<name>.description` | text | required | Tells the agent when to use it |
| `a2a.peers.<name>.headers` | map of secret | empty | Sent with every request |
| `a2a.peers.<name>.forward_headers` | list of text | empty | Headers of the client that travel on, such as x-tenant-id or x-corp-*; authorization, cookie and x-api-key only when named in full |
| `a2a.peers.<name>.read_only` | true or false | `false` | False means every call needs approval, unless `hitl` says otherwise |
| `a2a.timeout` | number | `120` | For the answer of a peer |

### mcp_server

`/mcp`: the agents as tools of other programs.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `mcp_server.approvals` | true or false | `false` | Lets the other program pass on the user's approval; otherwise the user decides in the application |

### web_search

The tools `web_search` and `fetch_page`.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `web_search.provider` | `searxng` or `tavily` or `brave` | `searxng` | Search service |
| `web_search.url` | text | empty | Required for searxng; the others have an address of their own |
| `web_search.api_key` | secret | empty | tavily and brave |
| `web_search.timeout` | number | `15` | Seconds for one request |
| `web_search.allowed_hosts` | list of text | empty | Pages the agent may open, with subdomains; all public ones when empty |
| `web_search.max_page_kb` | number | `2048` | The rest of a longer page is left out |
| `web_search.max_page_chars` | number | `20000` | Text of a page that the model gets |
| `web_search.results` | number, at least 1, at most 50 | `8` | How many pages `web_search` returns |
| `web_search.allow_private_networks` | true or false | `false` | For development: lets the agent open internal addresses |

### mcp_servers

Extra tools offered to agents. They know the user only through forward_headers: list no user-data tools without them.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `mcp_servers.<name>.url` | text | required | Address of the server, streamable HTTP |
| `mcp_servers.<name>.headers` | map of secret | empty | Sent with every request |
| `mcp_servers.<name>.tools` | list of text | empty | Allowlist of tool names |
| `mcp_servers.<name>.resources` | list of text | empty | Addresses agents may read, with patterns such as docs://*. Adds the tools &lt;server>_list_resources and &lt;server>_read_resource |
| `mcp_servers.<name>.prompts` | list of text | empty | Prompts offered to users through /v1/mcp, with patterns |
| `mcp_servers.<name>.elicitation` | true or false | `false` | The server may ask the user something during a call. The run waits for the answer |
| `mcp_servers.<name>.max_questions` | number, at least 1 | `10` | With elicitation: how often it may ask within one call |
| `mcp_servers.<name>.auth` | McpAuth | empty | How users or the application sign in there |
| `mcp_servers.<name>.definitions` | text | empty | JSON file with the tools, written by `wallet-assistant-admin mcp-tools`. Pins them, and is needed when the list cannot be read without a user |
| `mcp_servers.<name>.timeout` | number | `300` | For one call |
| `mcp_servers.<name>.forward_headers` | list of text | empty | Headers of the client that travel on, such as x-tenant-id or x-corp-*; authorization, cookie and x-api-key only when named in full |
| `mcp_servers.<name>.read_only` | true or false | `false` | False means every call needs approval, unless `hitl` says otherwise |
| `mcp_servers.<name>.reads` | list of text | empty | Tools of a server that is not read_only which change nothing: they need no approval and are not on the ledger |
| `mcp_servers.<name>.actions` | map of McpAction | empty | The tools that change something, by name |
| `mcp_servers.<name>.actions.<name>.target` | list of text | empty | The arguments that say whom or what it is aimed at. While the result of a call is not known, no other one with the same target is sent. Empty: no other call of this tool |
| `mcp_servers.<name>.actions.<name>.operation` | text | empty | A name that tools which do the same thing share |
| `mcp_servers.<name>.actions.<name>.key` | text | empty | The argument that takes the idempotency key. The model does not see it. Empty: a call whose answer is lost stays unknown |
| `mcp_servers.<name>.actions.<name>.key_prefix` | text | empty | What the key begins with; 40 hexadecimal digits follow |
| `mcp_servers.<name>.actions.<name>.lookup` | text | empty | A tool of this server that only reads and finds an operation by its key, given in the same argument. An error or an empty answer means that it does not know it |
| `mcp_servers.<name>.actions.<name>.errors_are_final` | true or false | `false` | An error of this tool means that nothing was done. Otherwise its result counts as unknown |

### runs

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `runs.lease_seconds` | number | `30` | A run whose process is silent for this long goes to another one |
| `runs.poll_seconds` | number | `1.0` | How often a run looks for a request to stop |
| `runs.timeout_seconds` | number | `300` | Longest run, without the time it waits for the user |
| `runs.max_attempts` | number | `3` | Processes that may die over one run before it fails |
| `runs.worker_concurrency` | number | `16` | Jobs of one worker at the same time |
| `runs.max_input_chars` | number | `16000` | Longest message |
| `runs.shutdown_seconds` | number | `25` | What a stopping process gives its open requests and jobs |

### worker

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `worker.roles` | list of `runs` or `documents` or `webhooks` or `scheduler` | empty | What this worker does; everything when empty. `wallet-assistant-worker runs documents` sets it as well. Each role must run somewhere: `scheduler` hands jobs to the queue and starts what repeats |
| `worker.jobs` | map of number | empty | When the jobs in worker/periodic.py run: seconds, or a cron expression in UTC such as `0 3 * * *` |

### retention

Automatic deletion. Empty means kept until somebody deletes it. The action ledger is never touched.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `retention.conversation_days` | number, at least 1 | empty | Days since the last message |
| `retention.note_days` | map of number | empty | Days since a note was written, for each kind: `{ episode: 90 }`. `fact` stands for the notes of `save_memory` |
| `retention.memory_file_days` | number, at least 1 | empty | Days since the last change of a file under /memories/ |
| `retention.flow_state_days` | number, at least 1 | `90` | Days since a graph flow ended. One that waits for the user or for an operator is kept |

### audit

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `audit.chains` | number, at least 1, at most 256 | `1` | Entries of one chain are written one after the other. More chains let more changes happen at the same time; may be changed at any time |
| `audit.copy_to.backend` | `none` or `s3` or `postgres` or `kafka` | `none` |  |
| `audit.copy_to.url` | secret | empty | postgres: the address of the other database. kafka: its servers, such as kafka:9092 |
| `audit.copy_to.table` | text | `agentburst_audit` | postgres only; docs/operations.md has its definition |
| `audit.copy_to.topic` | text | `wallet-assistant-audit` | kafka only; it must exist |
| `audit.copy_to.bucket` | text | `wallet-assistant-audit` | s3 only; it must exist |
| `audit.copy_to.prefix` | text | `audit` | s3 only: the folder in the bucket |
| `audit.copy_to.retain_days` | number, at least 0 | `0` | s3 only: Object Lock in compliance mode, so that nobody can delete a copy for this long. 0 leaves it to the bucket |
| `audit.copy_to.endpoint_url` | text | empty | s3 only: a server other than AWS |
| `audit.copy_to.region` | text | `us-east-1` | s3 only |
| `audit.copy_to.access_key` | secret | empty | s3 only; empty uses the usual AWS places |
| `audit.copy_to.secret_key` | secret | empty | s3 only |
| `audit.copy_to.batch` | number, at least 1, at most 10000 | `500` | Most entries in one go |

### rate_limit

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `rate_limit.backend` | `redis` or `sqlite` or `memory` | `redis` | sqlite: shared by the processes of one machine. memory: every process counts for itself |
| `rate_limit.path` | text | `./data` | sqlite only: folder of `limits.db`, on a local disk |
| `rate_limit.requests_per_minute` | number | `120` | Per user |
| `rate_limit.runs_per_minute` | number | `20` | Per user |
| `rate_limit.concurrent_streams` | number | `10` | Per user and API process |

### telemetry

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `telemetry.log_level` | text | `INFO` | DEBUG, INFO, WARNING or ERROR |
| `telemetry.banner` | true or false | `true` | Say at the start what is running; in production as one log record |
| `telemetry.metrics_port` | number | `9464` | 0 turns the metrics server off |
| `telemetry.otlp_endpoint` | text | empty | OpenTelemetry collector, OTLP over HTTP; empty sends nothing |
| `telemetry.langfuse.host` | text | empty | Address of the server |
| `telemetry.langfuse.public_key` | text | empty | Of the Langfuse project |
| `telemetry.langfuse.secret_key` | secret | empty | Of the Langfuse project |

### webhooks

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `webhooks.allow_private_networks` | true or false | `false` | For development: deliver to internal addresses |
| `webhooks.timeout` | number | `10` | Seconds for one delivery |
| `webhooks.max_attempts` | number | `5` | Deliveries before it counts as failed |

### retries

Waiting times. How often something is tried stands with the thing itself: `llm.models.<name>.max_retries`, `tool_retries` of the agent, `runs.max_attempts`, `webhooks.max_attempts`.

| Setting | Values | Default | Meaning |
|---|---|---|---|
| `retries.model.first_seconds` | number, more than 0 | required | After the first attempt |
| `retries.model.max_seconds` | number, more than 0 | required | Never longer than this |
| `retries.model.jitter` | number, at least 0, at most 1 | `0.2` | Share of the wait left to chance, so that not everybody comes back at the same moment |
| `retries.tools.first_seconds` | number, more than 0 | required | After the first attempt |
| `retries.tools.max_seconds` | number, more than 0 | required | Never longer than this |
| `retries.tools.jitter` | number, at least 0, at most 1 | `0.2` | Share of the wait left to chance, so that not everybody comes back at the same moment |
| `retries.documents.first_seconds` | number, more than 0 | required | After the first attempt |
| `retries.documents.max_seconds` | number, more than 0 | required | Never longer than this |
| `retries.documents.jitter` | number, at least 0, at most 1 | `0.2` | Share of the wait left to chance, so that not everybody comes back at the same moment |
| `retries.webhooks.first_seconds` | number, more than 0 | required | After the first attempt |
| `retries.webhooks.max_seconds` | number, more than 0 | required | Never longer than this |
| `retries.webhooks.jitter` | number, at least 0, at most 1 | `0.2` | Share of the wait left to chance, so that not everybody comes back at the same moment |

<!-- end of settings -->

## All fields of an agent

This is the body of `POST /v1/agents` under `config`. [agents.md](agents.md) explains the fields by topic.

<!-- agent: written by docs/tables.py -->

| Field | Values | Default | Meaning |
|---|---|---|---|
| `system_prompt` | text, at least 1 long, at most 20000 long | required | May be a Jinja template, see harness.md |
| `model` | text | empty | Model alias from llm.models; the default model when empty |
| `fallback_models` | list of text | empty | Tried in this order when a model does not answer |
| `temperature` | number, at least 0, at most 2 | empty | Not together with `thinking` |
| `thinking` | `low` or `medium` or `high` | empty | How much `model` and `fallback_models` think before they answer. They must support it, and max_tokens must leave room |
| `tools` | list of text | empty | Names of tools |
| `flow` | text | empty | Name of a graph flow that answers in place of the model. system_prompt and the model settings then count for the steps that ask the model |
| `knowledge_base_ids` | list of text | empty | Where `search_knowledge` looks |
| `knowledge.search` | `hybrid` or `vector` or `words` | empty | Within what the knowledge base is indexed for |
| `knowledge.words_weight` | number, at least 0, at most 1 | empty | Replaces `knowledge.words_weight` |
| `knowledge.fusion` | `rank` or `score` | empty | Replaces `knowledge.fusion` |
| `knowledge.rank_constant` | number, at least 1, at most 1000 | empty | Replaces `knowledge.rank_constant` |
| `knowledge.min_score` | number | empty | Replaces `knowledge.min_score` |
| `knowledge.neighbours` | number, at least 0, at most 3 | empty | Replaces `knowledge.neighbours` |
| `knowledge.passages` | number, at least 1, at most 50 | empty | Replaces `knowledge.passages` |
| `knowledge.per_document` | number, at least 1 | empty | Replaces `knowledge.per_document` |
| `knowledge.filter` | map of any value | empty | Only documents that fit, such as `{"team": "sales", "year": {"gte": 2025}}` |
| `knowledge.filter_fields` | list of text | empty | Fields of the metadata by which the model may narrow a search further |
| `subagents` | list of SubagentConfig | empty | Specialists the agent can hand work to |
| `subagents[].name` | text | required | What the main agent calls it |
| `subagents[].description` | text, at least 1 long, at most 1000 long | required | Tells the main agent when to delegate |
| `subagents[].system_prompt` | text, at least 1 long, at most 20000 long | required | Its own prompt |
| `subagents[].tools` | list of text | empty | Names of tools |
| `subagents[].model` | text | empty | Model alias; the main agent's model when empty |
| `subagents[].skills` | list of text | empty | Names of skills |
| `general_purpose_subagent` | true or false | `false` | Adds a copy of the agent for long side tasks, with a context of its own |
| `max_delegations` | number, at least 1, at most 100 | `10` | Tasks for subagents in one run |
| `max_parallel_delegations` | number, at least 1, at most 100 | empty | How many of them work at the same time; agents.max_parallel_delegations when empty |
| `delegation_scripts` | true or false | `false` | The agent may also write a script that starts many subagents and combines what they find. Only with subagents that read and never ask the user |
| `planning` | true or false | `false` | Lets the agent keep a to-do list for the conversation |
| `files` | `none` or `scratch` or `persistent` | `none` | scratch: files that live with the conversation. persistent: also /memories/, kept per user |
| `artifacts` | true or false | `false` | Adds /artifacts, for files that are results: they are in the file storage, and the user can list and download them. Needs files or the sandbox |
| `knowledge_files` | true or false | `false` | Adds /knowledge, which holds the documents of knowledge_base_ids as text that can only be read. Needs files or the sandbox |
| `file_permissions` | list of FilePermission | empty | Which paths may be read and written |
| `file_permissions[].operations` | list of `read` or `write`, at least 1 long | required | What the rule is about |
| `file_permissions[].paths` | list of text, at least 1 long | required | Such as /memories/** |
| `file_permissions[].mode` | `allow` or `deny` or `interrupt` | `allow` | What happens then |
| `approvals` | map of `ask` or `skip` | empty | By tool name or pattern, as in hitl.tools: ask for more calls, or skip some if hitl.agents_may_skip allows it |
| `long_term_memory` | true or false | `false` | Loads /memories/AGENTS.md into every conversation; the agent keeps it up to date itself |
| `skills` | list of text | empty | Folders in src/wallet_assistant/skills |
| `code_interpreter` | list of `python` or `javascript` | empty | Languages the agent may write for calculations; its code has no network and no files |
| `code_tools` | list of text | empty | Tools that only read; the agent calls them from code, many in one step, instead of directly |
| `sandbox` | true or false | `false` | Shell commands in an isolated machine per conversation |
| `allowed_commands` | list of text | empty | Programs the agent may start in the sandbox; every one when empty |
| `denied_commands` | list of text | empty | Programs the agent may not start in the sandbox |
| `guards` | list of text | empty | Names from guardrails.models that also judge this agent, besides those for all |
| `response_schema` | map of any value | empty | JSON Schema with a `title`; the output is then JSON that follows it |
| `rubric` | text, at most 5000 long | empty | A second model call checks the answer against this and asks for a revision |
| `max_revisions` | number, at least 1, at most 10 | `2` | With `rubric` |
| `context` | list of text | empty | Sources in agent_runtime/context/own/ that the model is told about |
| `summarize_at_tokens` | number, at least 1000 | empty | Summarise the conversation at this length; `agents.summarize_at_tokens` when empty |
| `summary_model` | text | empty | Name from llm.models that writes the summaries; `agents.summary_model` when empty |
| `compact_tool` | true or false | `false` | Lets the agent summarise the conversation when it sees fit |
| `clear_tool_results_at_tokens` | number, at least 1000 | empty | Drop old tool results from the context at this length, before summarising |
| `tool_search` | true or false | `false` | For many tools: the agent looks up the ones it needs |
| `judge_model` | text | empty | Name from llm.models for the judges and the router below; the agent's own model when empty |
| `scan_tool_results` | true or false | `false` | Withholds tool results that look like instructions to the agent |
| `judge_calls` | list of text | empty | Tools whose calls a second model checks first; it blocks the risky ones. Comes before the user's approval and does not replace it |
| `judge_question` | text, at most 2000 long | empty | What the second model is asked, so that yes means block; a general question about harm when empty |
| `routes` | map of text | empty | Models to choose from for each answer: name from llm.models and when to take it. The first is used when the choice fails |
| `advisor` | text | empty | Name from llm.models of a stronger model that the agent may ask for advice |
| `adaptive_thinking` | true or false | `false` | Thinks harder after a question or a failure than after a tool that simply worked |
| `tell_budget` | true or false | `false` | Tells the model how many calls and tokens are left |
| `repair_calls` | true or false | `false` | Repairs broken JSON in tool calls, which small models produce |
| `watch_every` | number, at least 1, at most 100 | empty | After so many model calls a second model looks at the work and corrects the course |
| `watch_instructions` | text, at most 5000 long | empty | What it pays attention to |
| `reminders` | list of text | empty | Said again to the model during long work |
| `remind_every` | number, at least 1, at most 100 | `10` | Model calls between two reminders |
| `work_log` | true or false | `false` | Records every tool result in full, also after a summary, and lets the agent search the record |
| `stale_files` | true or false | `false` | Tells the agent when a file it has read was changed since |
| `plan_mode` | true or false | `false` | The agent first plans without changing anything, and begins once the user has approved the plan |
| `background_tools` | list of text | empty | Slow tools that only read; the agent goes on while they run |
| `writes_capabilities` | true or false | `false` | The agent writes parts of itself in Python, which run in this process from the next answer on. Needs features.agent_code, files: none and no sandbox |
| `writes_answer_formats` | true or false | `false` | The agent writes a data model for its answer and answers with it. Needs the same as writes_capabilities |
| `verify_commands` | list of text | empty | Patterns of commands such as `pytest*`; after changing files the agent may not finish before one of them has passed. Needs the sandbox |
| `smart_search` | true or false | `false` | Finds code by what it does. Needs the sandbox with `rg` in its image |
| `max_model_calls` | number, at least 1, at most 100 | `25` | In one run |
| `max_tool_calls` | number, at least 1, at most 100 | `25` | In one run |
| `max_same_calls` | number, at least 1, at most 100 | `5` | The same tool with the same arguments; after that the agent is told to change its approach |
| `tool_retries` | number, at least 0, at most 5 | `2` | Only for tools that do not write |
| `plugins` | list of text | empty | Capabilities registered in agent_runtime/plugins.py |

<!-- end of agent -->
