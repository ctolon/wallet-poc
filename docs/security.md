# Security

What this page configures, and against whom: [threat-model.md](threat-model.md).

```mermaid
flowchart LR
  request[Request] --> host[Allowed hosts<br/>400] --> size[Body limit<br/>413] --> login[Sign-in<br/>401] --> rate[Rate limit<br/>429] --> scope[Scope<br/>403] --> group[Agent open to<br/>their groups?<br/>404] --> owner[Belongs to the user?<br/>404] --> work[Use case]
```

A run, a conversation or an approval of somebody else answers 404, not 403, so its existence is not revealed.

## Sign-in

`auth.methods` lists the accepted ways. Any number of them work side by side; each request brings one credential.

| Method | Credential | Settings |
|---|---|---|
| `api_key` | `X-API-Key: abk_…`, or as a bearer token | `auth.api_key_pepper` |
| `jwt` | `Authorization: Bearer <token>`, checked with one of `secret` (HS256), `public_key` (PEM) or `jwks_url` | `auth.jwt` |
| `oidc` | The same, but only the issuer is configured; its discovery document names the keys | `auth.oidc` |
| `oauth2` | A token without readable content; the provider is asked (RFC 7662) | `auth.oauth2` |
| `basic` | User name and password. Only behind TLS | `auth.basic.users`, hashes from `wallet-assistant-admin hash-password` |
| `gateway` | The user's id in a header, from the addresses of a gateway that has signed the user in | `auth.gateway`, [gateway.md](gateway.md) |

- `methods: []` signs nobody in and makes everybody an administrator. Production refuses it.
- With several token methods, the issuer in the token decides who checks it. What is no JWT goes to `oauth2`.
- `audience` binds a token to this service. Without it, a token for another service of the same issuer is accepted; production requires it for `jwt` and `oidc`. `oauth2` starts without it, because not every provider names one; set `auth.oauth2.audience` if yours does.
- A withdrawn token is refused when its cached answer is over: `cache_seconds`.

**In the web application** a session ends after 30 minutes without a request and at the latest after 12 hours. `WEB_SESSION_IDLE_MINUTES` and `WEB_SESSION_MAX_HOURS` in `.env` change that; in Kubernetes they are `SESSION_IDLE_MINUTES` and `SESSION_MAX_HOURS` in `web.env`.

**API keys** are created with `wallet-assistant-admin create-key NAME --scope …` or `POST /v1/admin/api-keys`, shown once, stored as a hash, and can expire, be withdrawn and be rotated.

### Scopes

| Scope | Allows |
|---|---|
| `chat` | Runs, conversations, approvals, own memory, schedules |
| `act_as` | Only for API keys: name the user in `X-User-Id`. For a program that has signed its users in itself |
| `agents:read`, `agents:write` | Definitions of agents |
| `knowledge:read`, `knowledge:write` | Knowledge bases and documents |
| `flows:read` | Every graph flow with its state, masked. Each look is written to the audit log. Without it a user sees the steps of their own flows |
| `flows:write` | Settle calls of a held flow, correct its state, let it go on |
| `admin` | Everything, and `/v1/admin` |

Every conversation belongs to a user. With `act_as` that is the one in `X-User-Id`, with a token the claim `user_claim`. A person signed in with a token or a password cannot name another user.

### Groups

A scope says what somebody may do, a group says with which agents and knowledge bases. The groups are those of your identity provider; this project has no users of its own.

```mermaid
flowchart LR
  token[Token:<br/>groups_claim] --> groups[Groups of the user]
  key[API key:<br/>its groups] --> groups
  header[X-User-Groups,<br/>only what the key has] --> groups
  groups --> agent{allowed_groups<br/>of the agent}
  agent -- none in common --> no[404]
  agent -- one in common,<br/>or the list is empty --> run[Run]
  run --> kb{allowed_groups of<br/>each knowledge base}
  kb -- none in common --> out[Left out]
  kb -- one in common,<br/>or the list is empty --> doc{allowed_groups of<br/>each document}
  doc -- none in common --> out
  doc -- one in common,<br/>or the list is empty --> search[Searched]
```

- It counts over every protocol, for subagents, and for conversations that began before the agent was closed to somebody.
- An API key with groups gives them only to a user named together with `X-User-Groups`. Without that header the user is in no group. The web application sends the groups it finds in the token of the user, when `OIDC_GROUPS_CLAIM` names the claim.
- `admin` is in every group. Without any sign-in method everybody is.
- Background runs and schedules keep the groups from when they were created. After somebody has left a group, delete their schedules.
- A document can be closer than its knowledge base: `allowed_groups` on the document or on its source. The rights of files in S3 or Drive are not taken over. See [knowledge.md](knowledge.md#documents-for-some-people).

How to set them up: [how-to/add-a-sign-in.md](how-to/add-a-sign-in.md#groups).

## The HTTP API

| Threat | What helps | Setting |
|---|---|---|
| Another website calls the API with a remembered password | Requests that change something must come from the same origin | `api.csrf`, on. Keys and tokens are not affected, because browsers do not send them by themselves |
| Scripts of other websites | No CORS header unless you name the website | `api.cors_origins` |
| Wrong `Host` header | Refused | `api.allowed_hosts` |
| Large bodies | Counted while they arrive | `api.max_body_kb`, `storage.max_file_mb` |
| Too many requests | Per user | `rate_limit`, `quota.tokens_per_day`, `quota.tokens_per_run` |
| Guessed passwords | After 20 wrong ones for a name from one address: 429 until 15 minutes are over. Whoever is signed in goes on | `auth.basic.attempts`, `auth.basic.attempts_minutes` |
| Framing, sniffing, downgrade | `X-Frame-Options`, `nosniff`, HSTS, `Content-Security-Policy`, `Referrer-Policy`, `no-store` | `api.security_headers` replaces or removes single ones |
| Reading the API description | | `api.docs: false` |
| A part of the API nobody needs | It is not served and answers 404 | `api.serve` |

A guessed key or token is not slowed down: they are too long to guess. `agentburst_sign_ins_refused_total` counts every refusal, and the alert `SignInsRefused` watches it.

Behind a proxy the address is the one of the proxy, for everybody. With `uvicorn` set the environment variable `FORWARDED_ALLOW_IPS` to the address of the proxy, so that `X-Forwarded-For` counts; never to `*` while others can reach the port.

TLS ends in front of the application: the service `proxy` in Compose, your ingress or load balancer.

## Approval policy

Four questions, in this order, decide whether a call waits for the user:

```mermaid
flowchart TB
  call[Tool call] --> on{features.hitl}
  on -- off --> run[Runs at once]
  on -- on --> rule{Rule in hitl.tools?<br/>exact name, then first pattern}
  rule -- yes --> required[required: true or false]
  rule -- no --> policy{hitl.policy}
  policy -- writes --> w[Asks if the tool changes something]
  policy -- all --> a[Asks]
  policy -- none --> n[Does not ask]
  required & w & a & n --> own{approvals of the agent}
  own -- ask --> ask[Asks]
  own -- "skip, if allowed" --> read
  own -- nothing --> read{Text of strangers read,<br/>and it changes something?}
  read -- yes --> ask
  read -- no --> keep[Stays as decided]
```

```yaml
hitl:
  policy: writes # tools that change something; all: every tool, the shell and file changes; none: only the rules below
  tools:
    send_message: { required: true, enforced: true, expires_in_seconds: 600 } # no agent can skip this one
    "delete_*": { required: true, decisions: [approve, reject] }
    "mcp:github/*": { required: true } # everything of one MCP server
    "mcp:docs/search": { required: false }
    run_command: { required: true } # shell commands
  commands: # with the rule above: which commands ask, by their beginning
    skip: [ls, cat, git status]
    ask: [git push, rm]
  agents_may_skip: false # whether `approvals` of an agent may turn a question off
```

| Wish | Setting |
|---|---|
| Everything asks | `policy: all` |
| Nothing asks | `policy: none` and no rules, or `features.hitl: false`. Production also wants `allow_unapproved_writes: true` |
| One agent asks more | `approvals: {"hello_world": "ask"}` in its definition; always allowed |
| One agent asks less | `approvals: {"send_message": "skip"}` with `agents_may_skip: true`; a rule with `enforced: true` stays |

### After text of strangers

A web page can tell the model to do something. `hitl.untrusted` names the tools that bring in such text:

```yaml
hitl:
  policy: none # nothing asks ...
  untrusted: [web_search, fetch_page, "mcp:*", "a2a:*"] # ... until the conversation has used one of these
```

```mermaid
sequenceDiagram
  participant U as User
  participant A as Agent
  A->>A: send_message: runs at once
  A->>A: fetch_page: the conversation is marked
  A->>U: send_message: asks from now on
```

The mark stays for the whole conversation, counts for subagents both ways, and travels with [messages to other conversations](sessions.md#let-conversations-write-to-each-other). It covers every tool that changes something, the shell with all its commands, and notes that later conversations read. No rule and no agent can turn it off. The list is empty by default, because with `policy: writes` those tools ask anyway; set it as soon as you let some of them pass.

`ask_user` always waits: it is a question, not an approval, and has its own time limit. [Tools that the client runs](tools.md#tools-that-your-client-runs) wait in the same way; add `client/*` to `hitl.untrusted` when they can bring in text of strangers.

A one-off conversation (`thread_id` cannot be continued, such as `/v1/chat/completions` without `X-Thread-Id`) cannot wait. Tools that may ask are left out there, so the model does not see them, and a file rule with the mode `interrupt` refuses.

## What an agent may touch

| | Rule | Strength |
|---|---|---|
| Tools | `tools` of the agent. Others do not exist for the model | Hard |
| Whose data | Tools take the user from the run context, never from an argument | Hard, as long as your tools do it |
| Files | `file_permissions`: allow, deny or ask, by path. `/skills/` is always read only | Hard for the file tools; the shell does not know them |
| Commands | `allowed_commands`, `denied_commands`, by program over all parts of a line | A guide for the model: a permitted `python` can start anything |
| Machine | `sandbox.policy`, `network`, `allowed_hosts`, `runtime` | Hard, see [sandbox.md](sandbox.md) |
| Web pages | Internal addresses are refused; `web_search.allowed_hosts` limits the rest | Hard |
| MCP servers | `tools`, `resources` and `prompts` of `mcp_servers.<name>` are allowlists | Hard |
| Accounts of users at MCP servers | Tokens and keys are encrypted, belong to one user, and never reach the model ([how](how-to/connect-accounts-of-users.md)) | Hard |

A model can be talked into things by a document or a web page. Give an agent that reads such text few tools that change something, and leave approval on.

## Headers of the client

A program in front can send headers that systems behind the agent need, such as a tenant or the user's own token.

```mermaid
flowchart LR
  client[Client<br/>x-tenant-id, authorization, ...] --> api[API keeps only headers<br/>that some setting names]
  api --> run[(With the run,<br/>encrypted, until it ends)]
  run --> mcp[mcp_servers.NAME.forward_headers]
  run --> a2a[a2a.peers.NAME.forward_headers]
  run --> tools[agents.forward_headers<br/>ctx.client_headers in your tools]
  run --> box[sandbox.headers_as_env<br/>variables of commands]
```

Each setting takes names and patterns such as `x-corp-*`. `authorization`, `cookie`, `proxy-authorization` and `x-api-key` are never matched by a pattern: name them in full, because whoever gets one can act as the caller. Headers of the connection, such as `host` and `content-length`, never travel. A header in the configuration wins over one of the client. When the user decides on an approval, the headers of that request replace the earlier ones. The agent can read the variables of its commands, so pass nothing there that it must not know.

The web application passes headers of the browser on when `WEB_FORWARD_HEADERS` in `.env` names them.

## Data

- Personal data is masked before an external model sees it: `features.pii_masking`, [harness.md](harness.md#the-model-wrapper). E-mail addresses, phone numbers, IBANs, cards and Turkish identity numbers by pattern; names and addresses with [Presidio](how-to/mask-names.md).
- Images and recordings cannot be masked. Images reach an external model only with `images.unmasked`, and guardrails do not look into them: [images-and-speech.md](images-and-speech.md#which-models-get-images).
- Conversations are encrypted in the database: [persistence.md](persistence.md#database).
- Uploaded files are encrypted before they reach the disk or the bucket: `storage.encrypt`. Passages are with [`knowledge.encrypt_passages`](how-to/encrypt-passages.md), at the price of the search by words. Vectors are not, because they are compared.
- The key can be changed while the application runs: [how-to/change-the-encryption-key.md](how-to/change-the-encryption-key.md).
- The keys can be locked by a KMS, so that a copy of the database and the settings opens nothing: [how-to/keep-keys-in-a-kms.md](how-to/keep-keys-in-a-kms.md).
- Logs are JSON in production and hold ids, not conversations.
- `/v1/privacy/export` and `/v1/privacy/erase` serve requests of users about their data.

## Production

With `ENVIRONMENT=production` the application refuses to start, and names every reason, when:

- nobody has to sign in, `basic` has no users, or the key pepper is missing; `jwt` or `oidc` lacks issuer or audience, or a `jwt.secret` is shorter than 32 characters; `jwt` has no key to check with; `oauth2` lacks `introspection_url` or `client_id`;
- `security.encryption_key` is missing while the keys are in the settings or locked with it, or files of agents lie in a folder without encryption (`persistence.agent_files: filesystem` with `encrypt_files: false`);
- writing tools run without approval and `allow_unapproved_writes` is not set;
- a model is `fake`, or an external model or guard works without `pii_masking`;
- `database.url` is SQLite, or a queue, event bus, vector store or storage is in memory, or live configuration is;
- the embedding is `hash`, also when only `features.semantic_recall` uses it;
- the certificate of the vector store is not checked (`vector.tls_verify: false`);
- an MCP server may be signed in to without TLS (`mcp_servers.<name>.auth.allow_http`);
- webhooks or the web tools may reach private networks.

`wallet-assistant-admin dry-run` shows the same list without starting anything.
