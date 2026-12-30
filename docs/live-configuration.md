# Live configuration

Some things can always change while agents run: their definitions, notes, knowledge bases, schedules, webhooks and API keys are data, and the next run sees the change. Settings are read once at the start. With `features.live_config`, which is off by default, chosen settings and skills change without a restart as well, and the changes are kept.

```yaml
features: { live_config: true }
live_config:
  backend: database # or filesystem, memory
  sections: [agents, guardrails, quota, rate_limit, retention]
```

## What can change when

| | How | Counts from |
|---|---|---|
| Prompt, model, tools, skills of an agent | `PATCH /v1/agents/{id}`, always there | the next run |
| Shared snippets, variables, ground rules, context, limits for notes | section `agents` | the next run |
| Guardrails; their `models` only when `llm` is open too, because they decide where texts are sent | section `guardrails` | the next run |
| Tokens for each user and day, requests per minute, days conversations are kept | sections `quota`, `rate_limit`, `retention` | the next request or job |
| Skills | `PUT /v1/admin/skills/{name}` | the next run |
| Skills in Git, S3, a folder | their source, see [Add a skill](how-to/add-a-skill.md) | `skills.refresh_seconds`, without this feature too |
| Which calls ask the user | section `hitl`, not open by default | the next run |
| Models, their addresses and keys | section `llm`, not open by default | the next run |
| Search, chunks and where documents may come from | section `knowledge`, not open by default | the next search or document |
| MCP servers | section `mcp_servers`, not open by default | the next run |
| Everything else: features, queue, database, ways to sign in, sandbox, and `rate_limit.backend`, `knowledge.encrypt_passages` and `agents.recall_embedded` | the configuration | a restart |

The sections that are not open by default have one thing in common: whoever changes them decides where conversations and keys are sent, or what runs without a user. Add them to `live_config.sections` when the holders of the scope `admin` may decide that.

## Change a setting

A change is a [JSON Merge Patch](https://www.rfc-editor.org/rfc/rfc7396): maps are merged, `null` takes a change back, everything else replaces the old value.

```bash
curl -X PATCH localhost:8000/v1/admin/config -H "X-API-Key: $KEY" -H "Content-Type: application/json" -H 'If-Match: "3"' -d '{
  "agents": {"snippets": {"tone": "Short sentences. No jargon."}},
  "quota": {"tokens_per_day": 200000}
}'
```

| | |
|---|---|
| `GET /v1/admin/config` | `changes`: what was changed here. `in_use`: the result for the open sections, with secrets masked. The `ETag` is the version |
| `PATCH /v1/admin/config` | All or nothing. With `If-Match`, 412 when somebody else was faster |
| `GET /v1/admin/config/history` | Who changed what, newest first |
| `POST /v1/admin/config/rollback` | `{"version": 2}` makes version 2 the newest one again; version 0 is the state without changes |
| `POST /v1/admin/config/reload` | Look for changes now. Only the process that answers does |
| `GET`, `PUT`, `DELETE /v1/admin/skills/{name}` | A skill as `{"files": {"SKILL.md": "..."}}` |

## What happens to a change

```mermaid
sequenceDiagram
  participant A as Administrator
  participant P1 as This process
  participant S as Store
  participant P2 as Every other process
  A->>P1: PATCH /v1/admin/config
  P1->>P1: merge, check values, check for production
  P1->>P1: build tools, guards and rules anew
  P1->>P1: would every agent still work?
  alt no
    P1-->>A: 422 with the reason, nothing changed
  else yes
    P1->>S: version 4
    P1->>P1: swap in one step
    P1-->>A: the new state
    loop every live_config.refresh_seconds
      P2->>S: newest versions?
      S-->>P2: 4
      P2->>P2: same steps, then swap
    end
  end
```

A run that is under way ends with the settings, tools and rules it began with. A run that waits for an approval still waits, and continues with the ones in use when the user has decided.

The configuration files count too: when a file named in `AGENTBURST_CONFIG` or `AGENTBURST_SECRETS` changes, the sections above are read from it again. What was changed through the API stays on top. That allows both styles: files that a deployment delivers, or the API.

```mermaid
flowchart LR
  defaults[Defaults, profiles] --> files[Configuration files] --> env[Environment variables] --> api[Changes through the API]
  api --> ml[Prompts from MLflow] --> use([In use])
```

## Where changes are kept

| `live_config.backend` | Kept | Processes | Choose it when |
|---|---|---|---|
| `database` | table `live_config`, encrypted | any | you have more than one process. The default |
| `filesystem` | `<path>/<name>/<version>.json`, readable | all that share the folder | you want to read, compare or back up the changes as files |
| `memory` | until the process ends | one; refused in production and with several processes | you try something out |

Every change is a new version, and versions are never overwritten. Two changes at the same moment: one wins, the other gets 409 or 412.

A secret is never part of a change. A field that holds one takes a reference, such as `env:NAME` or `file:/path`, and refuses anything else. All forms: [configuration.md](configuration.md#references-to-secrets).

## When something is wrong

| | |
|---|---|
| A change that does not fit | 422; the old state stays |
| The store does not answer | The processes go on with what they have and log one error |
| A stored change no longer fits after an update of the application | The process does not start and says why. `wallet-assistant-admin config` lists the versions, `wallet-assistant-admin config --rollback 0` goes back; both work while the application does not |

Every change is in the [audit log](security.md) as `config.changed`, `config.rolled_back`, `skill.saved` or `skill.deleted`.
## Skills

```bash
jq -Rs '{files: {"SKILL.md": .}}' SKILL.md | curl -X PUT localhost:8000/v1/admin/skills/release-notes -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d @-
```

The skill has the same form as in a folder: a `SKILL.md` that begins with `name` and `description`, and further text files beside it. Then add its name to `skills` of an agent. A skill that an agent uses cannot be deleted, and a skill from another source cannot be replaced here. Binary files and very large skills belong in S3 or Git.
