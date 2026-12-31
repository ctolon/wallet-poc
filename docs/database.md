# Database

Every table and column, what it holds, and what belongs to what. [persistence.md](persistence.md) explains how it is used, how long it stays and how it is encrypted.

The application's own tables come first, with the checkpoints and files of agents, then the vector store and the files of SQLite.

```mermaid
flowchart LR
  user([user_id]) --> threads
  agents --> agent_versions
  agents --> threads --> runs --> approvals & feedback & run_vectors
  threads --> images & state[state of agents]
  runs -.-> tool_executions
  user --> memories & schedules
  knowledge_bases --> documents --> passages
  files --> documents -.-> vectors[(Vector store)]
  every[every change] -.-> audit_logs
```

A solid line is a foreign key or belongs to the same user; a dotted one is a reference that the database does not enforce, because one side may be deleted first or is elsewhere. There is no table of users: `user_id` comes from the sign-in.

- **Encrypted** columns hold `e:<name of the key>:<data>`, or `p:<data>` in development without a key; see [persistence.md](persistence.md#database).
- Types are those of PostgreSQL. In SQLite, which is for development, `jsonb` and `text[]` are JSON in a text, and times are text in UTC.
- All tables are there in every project, also those of functions that were not chosen; they stay empty.

After a change in `src/wallet_assistant/adapters/persistence/tables.py`, describe the column in `docs/database.py` and run `uv run python docs/database.py`. A test compares this page with a real database.

## Tables of the application

<!-- tables: written by docs/database.py -->

### Agents

```mermaid
erDiagram
  agents ||--o{ agent_versions : agent_id
```

#### agents

One row for each agent. What it does is in its versions.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `slug` | text | no | Short name in addresses and as `model`. Unique among agents that are not deleted. |
| `name` | text | no | Name for people. |
| `description` | text | no | What it is for, also shown to the model of an agent that has it as a helper. |
| `version` | integer | no | The version new conversations use, a number from `agent_versions`. |
| `allowed_groups` | text[] | no | Groups that may use it. Empty: everybody. |
| `updated_at` | timestamp with time zone | no | Last change. |
| `deleted_at` | timestamp with time zone | yes | Set instead of deleting the row, because conversations still name it. |

Unique: `slug` where `agents.deleted_at IS NULL`.

#### agent_versions

Every definition an agent ever had. Rows are never changed; a rollback writes a new one.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `agent_id` | text | no | The agent → `agents.id`. |
| `version` | integer | no | 1, 2, 3 and so on for each agent. |
| `config` | jsonb | no | The definition: prompt, model, tools and the other fields of [agents.md](agents.md). |
| `created_by` | text | no | Who saved it. |

Unique: `agent_id`, `version`.

### Conversations

```mermaid
erDiagram
  agents ||--o{ threads : agent_id
  threads ||--o{ runs : thread_id
  agents ||--o{ runs : agent_id
  runs ||--o{ approvals : run_id
  threads ||--o{ flows : thread_id
  flows ||--o{ flow_proposals : flow_id
  runs ||--o{ feedback : run_id
  threads |o--o{ images : thread_id
  threads ||--o{ conversation_messages : to_thread
  agents ||--o{ schedules : agent_id
```

#### threads

A conversation.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `agent_id` | text | no | The agent it was started with → `agents.id`. |
| `title` | text | yes | Title for lists. **Encrypted.** |
| `metadata` | jsonb | no | What the client wants to keep with it. |
| `ephemeral` | boolean | no | One-off: deleted after the answer. |
| `exposed` | boolean | no | It has read text of strangers, so `hitl.untrusted` applies. |
| `branched_from` | text | yes | The conversation it is a copy of, a row of `threads`. |
| `updated_at` | timestamp with time zone | no | Last message; `retention.conversation_days` counts from here. |

Indexes: `branched_from`; `updated_at`; `user_id`, `created_at`.

#### runs

One answer: from the message of the user to the end of the agent's work. At most one run of a conversation is active, which a partial unique index enforces.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `thread_id` | text | no | The conversation → `threads.id`, deleted with it. |
| `agent_id` | text | no | The agent that answers → `agents.id`. |
| `agent_version` | integer | no | Its version when the run started; with `agent_id` a row of `agent_versions`. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. The same as in the conversation, kept here for lists and quotas. |
| `status` | text | no | `queued`, `running`, `interrupted` (waits for the user), `succeeded`, `failed`, `cancelled` or `expired`. |
| `input` | text | no | The messages of the user, as JSON. **Encrypted.** |
| `output` | text | yes | The answer. **Encrypted.** |
| `client_headers` | text | yes | Headers that tools may pass on. Emptied when the run ends. **Encrypted.** |
| `system_prompt` | text | yes | Replaces the agent's own prompt for this answer. **Encrypted.** |
| `request` | text | yes | What the request asked for besides: a schema for the answer, tools of the client, and what the response repeats. **Encrypted.** |
| `groups` | text[] | no | Groups of the user when the run started. |
| `error` | jsonb | yes | `code` and `message` of a failed run. |
| `usage` | jsonb | no | Tokens and requests, by name. |
| `sources` | jsonb | no | Passages the answer is based on. Encrypted with `knowledge.encrypt_passages`. |
| `metadata` | jsonb | no | What the client wants to keep with it. |
| `ephemeral` | boolean | no | Belongs to a one-off conversation. |
| `cancel_requested` | boolean | no | Somebody asked to stop it; the process that runs it looks at this. |
| `attempt` | integer | no | How often it was started. |
| `lease_owner` | text | yes | Process that works on it. |
| `lease_until` | timestamp with time zone | yes | Until when that process counts as alive. Later than this, another one takes over. |
| `started_at` | timestamp with time zone | yes | First start. |
| `finished_at` | timestamp with time zone | yes | End, whatever the status. |
| `token_limit` | integer | yes | Tokens set aside for it, with `quota.tokens_per_run`. |

Unique: `thread_id` where `status IN ('queued','running','interrupted')`.

Indexes: `status`, `lease_until`; `thread_id`, `created_at`; `user_id`, `created_at`.

#### approvals

A call that waits or waited for the user: an approval, a question of the agent, or a tool that the client runs.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `run_id` | text | no | The run that waits → `runs.id`, deleted with it. |
| `thread_id` | text | no | Its conversation, a row of `threads`. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `interrupt_id` | text | no | The stop this call belongs to. Several calls can wait at one stop. |
| `position` | integer | no | Place among the calls of that stop. |
| `tool` | text | no | Name of the tool. |
| `args` | text | no | Its arguments, as JSON. **Encrypted.** |
| `args_hash` | text | no | Fingerprint of tool and arguments: only exactly this call may run. |
| `summary` | text | no | One line for the user, made from the arguments and not by the model. **Encrypted.** |
| `allowed_decisions` | text[] | no | Such as `approve`, `reject` or `answer`. |
| `expires_at` | timestamp with time zone | no | Until when it can be decided. |
| `status` | text | no | `pending`, `approved`, `rejected`, `consumed` (the call has run), `expired` or `cancelled`. |
| `message` | text | yes | What the user wrote: a reason, an answer or the result of a tool of the client. **Encrypted.** |
| `decided_by` | text | yes | Who decided. |
| `decided_at` | timestamp with time zone | yes | When. |

Unique: `run_id`, `interrupt_id`, `position`.

Indexes: `run_id`; `status`, `expires_at`; `user_id`, `created_at`.

#### tool_executions

The ledger of actions: one row for each call that changes something, written before it leaves. It has no foreign keys, so it outlives the conversation.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Idempotency key that the other system gets, made from the run and the call. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `run_id` | text | no | The run, which may be deleted by now. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `tool` | text | no | Name of the tool. |
| `args_hash` | text | no | Fingerprint of tool and arguments. |
| `status` | text | no | `pending`, `succeeded`, `failed`, `unknown` when the other system did not confirm, or `waiting` when an MCP server asked the user something before it did anything. |
| `result` | text | yes | What the other system said. **Encrypted.** |
| `finished_at` | timestamp with time zone | yes | When the outcome was known. |
| `operation` | text | yes | What the call does. Tools that do the same in different ways share it. |
| `target_hash` | text | yes | Fingerprint of whom or what it is aimed at. While a call is `pending` or `unknown`, no other one of this user with the same operation and target is sent. Empty: no other call of the operation at all. |
| `flow_id` | text | yes | The graph flow whose step made the call, a row of `flows`. |

Indexes: `created_at` where `status IN ('pending','unknown')`; `flow_id`; `run_id`; `user_id` where `status IN ('pending','unknown')`; `user_id`, `created_at`.

#### flows

A graph flow from its start to its end, which may be in another run than the one it began in. See [graph-flows.md](graph-flows.md).

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Fingerprint of the run and the call that started it, or of the conversation and the flow with `keeps="conversation"`. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `thread_id` | text | no | The conversation → `threads.id`, deleted with it. |
| `run_id` | text | no | The newest run that worked on it. |
| `call` | text | no | The tool call in that run. |
| `name` | text | no | Name of the flow. |
| `engine` | text | no | `pydantic_graph` or `langgraph`. |
| `data` | text | no | The request, what the user decided, what the model answered, and what it waits for, as JSON. With pydantic-graph also the step and the state. **Encrypted.** |
| `status` | text | no | `running`, `waiting` for the user, `held` for an operator, `completed`, `failed` or `cancelled`. |
| `reason` | text | yes | Why it is held: `outcome_unknown`, `arguments_changed`, `action_unresolved` or `run_failed`. |
| `edits` | integer | no | How often an operator has changed its state. |
| `updated_at` | timestamp with time zone | no | Last change. |
| `finished_at` | timestamp with time zone | yes | When it ended; `retention.flow_state_days` counts from here. |

Indexes: `run_id`; `status`, `created_at`; `thread_id`; `user_id`.

#### flow_proposals

What an operator wants to do with a held flow, where the settings ask for a second person.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `flow_id` | text | no | The flow → `flows.id`, deleted with it. |
| `kind` | text | no | `edit` or `resume`. |
| `data` | text | no | The new values and the reason, as JSON. **Encrypted.** |
| `version` | text | no | Fingerprint of the flow at that moment. After any change to the flow the proposal is void. |
| `proposed_by` | text | no | Who proposed it, and so may not approve it. |
| `status` | text | no | `pending`, `approved` or `rejected`. |
| `decided_by` | text | yes | Who decided. |
| `decided_at` | timestamp with time zone | yes | When. |

Indexes: `flow_id`.

#### feedback

What a user thought of an answer. One row for each run and user.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `run_id` | text | no | The answer → `runs.id`, deleted with it. |
| `user_id` | text | no | Who rated it. |
| `score` | integer | no | 1 for good, 0, or -1 for bad. |
| `comment` | text | yes | Free text. **Encrypted.** |

Unique: `run_id`, `user_id`.

#### images

Pictures in messages.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | Who sent it. |
| `thread_id` | text | yes | The conversation; empty until a message names the picture, and then deleted with it → `threads.id`, deleted with it. |
| `content_type` | text | no | Such as `image/png`. |
| `size` | integer | no | Bytes of the picture. |
| `data` | text | no | The picture, in Base64. **Encrypted.** |

Indexes: `thread_id`; `user_id`.

#### conversation_messages

What one conversation of a user wrote to another, with `features.conversation_messages`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | Whose conversations they are. |
| `from_thread` | text | no | The conversation that wrote, a row of `threads`. |
| `to_thread` | text | no | The conversation that gets it → `threads.id`, deleted with it. |
| `text` | text | no | The message. **Encrypted.** |
| `hops` | integer | no | How many messages led to this one, itself included. |
| `delivered_at` | timestamp with time zone | yes | When it was handed over; empty while it waits. |
| `run_id` | text | yes | The run that got it, a row of `runs`. |
| `groups` | text[] | no | Groups of the user when it was written. |

Indexes: `run_id`; `to_thread`; `user_id`.

#### schedules

Runs that start by the clock.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `agent_id` | text | no | The agent that is asked → `agents.id`. |
| `cron` | text | no | When, as a cron expression. |
| `timezone` | text | no | The zone of that expression, such as `Europe/Berlin`. |
| `input` | text | no | The message. **Encrypted.** |
| `next_run_at` | timestamp with time zone | no | When it is due next. |
| `enabled` | boolean | no | Whether it runs. |
| `last_run_id` | text | yes | Its newest run, a row of `runs`. |
| `last_error` | text | yes | Why the last start failed. |
| `groups` | text[] | no | Groups of the user when it was made or confirmed. |
| `confirmed_at` | timestamp with time zone | no | When the user made it or switched it on again; `agents.schedule_days` counts from here. |

Indexes: `next_run_at` where `enabled`; `user_id`.

### State of agents

#### checkpoints

The conversation after every step of the agent, to go on after a crash or an approval. The newest run keeps all its steps until the next one ends; of older runs only the last step is kept. Can be moved out with `persistence.checkpoints`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `seq` | bigint | no | Order of the steps, given by the database. |
| `thread_id` | text | no | The conversation, a row of `threads`. No foreign key, because this table can be in another place. |
| `run_id` | text | no | The run, a row of `runs`. |
| `scope` | text | no | Empty for the agent itself; for a subagent the call that started it. |
| `content` | text | no | All messages so far and the calls that wait, as JSON. **Encrypted.** |

Indexes: `thread_id`, `scope`, `seq`.

#### subagent_states

Subagents that wait for an approval. Deleted when the run ends.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | The call that started the subagent. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `thread_id` | text | no | The conversation, a row of `threads`. |
| `content` | text | no | Its messages and waiting calls. **Encrypted.** |

Indexes: `thread_id`.

#### agent_files

Files that agents write, and their plans. Can be moved out with `persistence.agent_files`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | Last change. |
| `owner` | text | no | `thread/<id>` for the files of a conversation, `plan/<id>` for its plan, `user/<hash of the user>` for `/memories/` and other lasting files. |
| `path` | text | no | The path the agent sees. Not encrypted. |
| `size` | bigint | no | Bytes. |
| `content` | text | no | The file, in Base64. **Encrypted.** |

Unique: `owner`, `path`.

### Memory

```mermaid
erDiagram
  runs ||--o{ run_vectors : run_id
```

#### memories

Notes about a user, from `save_memory`, `save_episode` and `save_procedure`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `text` | text | no | The note. **Encrypted.** |
| `kind` | text | no | `fact`, `episode` or `procedure`. |

Indexes: `user_id`.

#### memory_off

Users who switched their memory off. A row means off.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | The user. |
| `created_at` | timestamp with time zone | no | When the row was written. |

#### run_vectors

The meaning of a question and its answer, for the search in earlier conversations with `features.semantic_recall`. The database only stores it; the comparison happens in the application.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `run_id` | text | no | The answer → `runs.id`, deleted with it. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `model` | text | no | Embedding model that made it. Vectors of another model are not compared. |
| `vector` | text | no | The numbers, as 32-bit floats in Base64. **Encrypted.** |

Unique: `run_id`.

Indexes: `user_id`.

### Knowledge

```mermaid
erDiagram
  threads ||--o{ artifacts : thread_id
  knowledge_bases ||--o{ documents : knowledge_base_id
  files ||--o{ documents : file_id
  documents ||--o{ passages : document_id
```

#### knowledge_bases

A collection of documents.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `name` | text | no | Name for people, and for `knowledge.sources`. |
| `description` | text | no | What is in it. |
| `allowed_groups` | text[] | no | Groups that may read it. Empty: everybody who may use an agent that has it. |
| `chunks` | jsonb | no | How its documents are cut, where that differs from `knowledge.chunks`. |
| `search` | jsonb | no | How it is searched, where that differs from `knowledge`. |

#### files

An uploaded file. The content is in the file storage under `files/<id>`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `owner` | text | no | Who uploaded it. |
| `filename` | text | no | Its name. |
| `content_type` | text | no | Such as `application/pdf`. |
| `size` | bigint | no | Bytes. |
| `sha256` | text | no | Fingerprint of the content. |

Indexes: `owner`.

#### artifacts

A file that an agent made as a result. The content is in the file storage.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `thread_id` | text | no | The conversation it was made in → `threads.id`, deleted with it. |
| `path` | text | no | Its path under `/artifacts`. |
| `content_type` | text | no | Such as `text/csv`. |
| `size` | bigint | no | Bytes. |
| `updated_at` | timestamp with time zone | no | Last change. |

Unique: `thread_id`, `path`.

Indexes: `user_id`.

#### documents

A file in a knowledge base, and how far its indexing is. Its passages are in `passages` and in the vector store.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `knowledge_base_id` | text | no | The knowledge base → `knowledge_bases.id`, deleted with it. |
| `file_id` | text | no | The file → `files.id`. |
| `filename` | text | no | Name shown as the source of an answer. |
| `status` | text | no | `queued`, `running`, `ready` or `failed`. |
| `error` | text | yes | Why it failed. |
| `chunks` | integer | no | How many passages it has. |
| `source` | text | yes | The document source that brought it, a name in `knowledge.sources`. Empty for uploads. |
| `path` | text | yes | Where it is in that source. |
| `version` | text | yes | Its version there, to see whether it has changed. |
| `metadata` | jsonb | no | What a search can filter by. |
| `allowed_groups` | text[] | no | Groups that may find it. Empty: everybody who may read the knowledge base. |
| `attempt` | integer | no | How often it was started. |
| `lease_owner` | text | yes | Process that works on it. |
| `lease_until` | timestamp with time zone | yes | Until when that process counts as alive. Later than this, another one takes over. |

Unique: `source`, `knowledge_base_id`, `path`.

Indexes: `file_id`; `knowledge_base_id`.

#### passages

The text of documents in pieces, for the search by words. Empty for knowledge bases that are only searched by meaning.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | bigint | no | Number. |
| `knowledge_base_id` | text | no | The knowledge base, a row of `knowledge_bases`. |
| `document_id` | text | no | The document → `documents.id`, deleted with it. |
| `position` | integer | no | Place in the document. |
| `source` | text | no | File name, page and headings, for people. |
| `text` | text | no | The passage. |
| `words` | tsvector | yes | Its words, prepared for the search in the language of `knowledge.language`. |

Indexes: `document_id`; `knowledge_base_id`; `words`.

#### source_states

What was last seen in a document source.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Name in `knowledge.sources`. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `status` | text | no | `new`, `queued`, `running`, `ready` or `failed`. |
| `error` | text | yes | Why the last sync failed. |
| `counts` | jsonb | no | Added, changed and removed documents of the last sync. |
| `problems` | jsonb | no | Files that were left out, and why. |
| `last_sync_at` | timestamp with time zone | yes | End of the last sync. |
| `knowledge_base_id` | text | yes | The knowledge base it fills, a row of `knowledge_bases`. |
| `lease_owner` | text | yes | Process that works on it. |
| `lease_until` | timestamp with time zone | yes | Until when that process counts as alive. Later than this, another one takes over. |

### Access

#### api_keys

Keys for programs. The key itself is shown once and not stored.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `name` | text | no | What it is for. |
| `prefix` | text | no | The first part, which finds the row. |
| `key_hash` | text | no | HMAC of the key with `auth.api_key_pepper`. |
| `scopes` | text[] | no | What it may do, such as `chat`, `act_as` or `admin`. |
| `groups` | text[] | no | Groups its callers count as members of. |
| `expires_at` | timestamp with time zone | yes | End; empty is never. |
| `revoked_at` | timestamp with time zone | yes | When somebody withdrew it. |

Unique: `prefix`.

#### credentials

What users connected to MCP servers: tokens, keys, and sign-ins that are under way.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Names the user and the server, as hashes, and the kind of secret. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | Whose it is; empty for what belongs to the application. |
| `value` | text | no | The secret, as JSON. **Encrypted.** |
| `expires_at` | timestamp with time zone | yes | When it is deleted. |

Indexes: `expires_at`; `user_id`.

#### encryption_keys

Keys that encrypt the columns marked below, with `security.keys.store: database`. They are locked themselves.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Name of the key, which every encrypted value begins with. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `number` | integer | no | 1, 2, 3 and so on. |
| `wrapped` | text | no | The locked key. |
| `wrapped_by` | text | no | What locked it: `config`, or the address of a key in a KMS. |
| `active_from` | timestamp with time zone | no | From then on it encrypts, until a later one does. |

Unique: `number`.

#### spent_tokens

What deleted conversations had used, so that deleting does not refill `quota.tokens_per_day`. Kept for a day.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When they were used. |
| `user_id` | text | no | Whose it is, as the sign-in or the client names the user. |
| `tokens` | bigint | no | How many. |

Indexes: `user_id`.

### Audit trail

#### audit_logs

Who changed what. The database refuses to change or delete a row. See [operations.md](operations.md#audit-trail).

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `seq` | bigint | no | Number in its chain, without gaps. |
| `chain` | integer | no | Which chain, see `audit.chains`. |
| `actor` | text | no | Who: the subject of the sign-in, or a pseudonym of a user. |
| `action` | text | no | What, such as `agent.updated`. |
| `resource` | text | no | On which thing, such as `agent:<id>`. |
| `detail` | jsonb | no | More about it, without personal data. |
| `prev_hash` | text | no | `hash` of the row before in the same chain. |
| `hash` | text | no | SHA-256 of this row and `prev_hash`. |

Unique: `chain`, `seq`.

#### audit_copied

How much of a chain has a copy in `audit.copy_to`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Number of the chain. |
| `created_at` | timestamp with time zone | no | First copy. |
| `seq` | bigint | no | Last entry that was copied. |

### Jobs and delivery

```mermaid
erDiagram
  webhooks ||--o{ webhook_deliveries : webhook_id
```

#### outbox

Jobs that were decided in a transaction and still have to reach the queue. Usually empty.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `kind` | text | no | What to do, such as `run.execute`. |
| `ref_id` | text | no | On which row: a run, a delivery, a document or a source. |

Indexes: `created_at`.

#### queue_jobs

The queue, with `queue.backend: postgres`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `topic` | text | no | Which queue: one for each role of the worker. |
| `kind` | text | no | As in `outbox`. |
| `ref_id` | text | no | As in `outbox`. |
| `deliveries` | integer | no | How often a worker got it. |
| `visible_at` | timestamp with time zone | no | From when on a worker may take it; moved ahead while one works on it. |
| `dead` | boolean | no | Put aside after `queue.max_deliveries`. |

Indexes: `topic`, `visible_at` where `NOT dead`.

#### run_events

Live events, with `eventbus.backend: postgres`. Deleted after `eventbus.ttl_seconds`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | bigint | no | Number, in the order of the events. |
| `channel` | text | no | The run, or another channel. |
| `type` | text | no | Kind of event. |
| `data` | text | no | Its content. **Encrypted.** |
| `created_at` | timestamp with time zone | no | When the row was written. |

Indexes: `channel`, `id`; `created_at`.

#### webhooks

Addresses that are told about events.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `url` | text | no | The address. |
| `events` | text[] | no | Which events, such as `run.succeeded`. |
| `secret` | text | no | Signs the deliveries. **Encrypted.** |

#### webhook_deliveries

One message to one address.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `webhook_id` | text | no | The address → `webhooks.id`, deleted with it. |
| `event` | text | no | The event. |
| `payload` | jsonb | no | Ids and a status, never text of the conversation. |
| `status` | text | no | `queued`, `running`, `delivered` or `failed`. |
| `response_status` | integer | yes | HTTP status of the last attempt. |
| `attempt` | integer | no | How often it was started. |
| `lease_owner` | text | yes | Process that works on it. |
| `lease_until` | timestamp with time zone | yes | Until when that process counts as alive. Later than this, another one takes over. |

Indexes: `status`, `lease_until`; `webhook_id`.

#### idempotency_keys

Answers to requests with `Idempotency-Key`, so that a repeated one is not done twice. Kept for a day.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Hash of the caller, the path and the key. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `request_hash` | text | no | Fingerprint of the request; the same key with another request is refused. |
| `status_code` | integer | yes | Status of the answer; empty while the first request is under way. |
| `body` | text | yes | The answer. **Encrypted.** |
| `run_id` | text | yes | The run it started, a row of `runs`. |
| `user_id` | text | yes | Whose it is, as the sign-in or the client names the user. |

Indexes: `created_at`; `user_id`.

### Settings and skills

#### run_contents

Large pieces of conversations that Temporal only has a reference to. Used with `queue.temporal_mode: workflow`, see temporal.md.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `run_id` | text | no | The run whose workflow uses it.. |
| `data` | bytea | yes | Encrypted. Empty when `queue.contents` is `storage`: then the piece is in the file storage under `runs/<id>`.. |

Indexes: `created_at`; `run_id`.

#### skill_proposals

Skills that agents proposed with `propose_skill`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `user_id` | text | no | The user in whose conversation it was written. |
| `agent_id` | text | no | The agent that wrote it. |
| `name` | text | no | Name of the skill. |
| `text` | text | no | The whole SKILL.md. **Encrypted.** |
| `status` | text | no | `pending`, `approved` or `rejected`. |
| `decided_by` | text | yes | The administrator. |
| `decided_at` | timestamp with time zone | yes | When they decided. |

Indexes: `status`, `created_at`; `user_id`.

#### live_config

Every version of what was changed while the application ran.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Time-ordered UUID (version 7), so new rows are at the end of the index. |
| `created_at` | timestamp with time zone | no | When the row was written. |
| `name` | text | no | `settings`, or `skill:<name>`. |
| `version` | integer | no | 1, 2, 3 and so on for each name. |
| `value` | text | no | The changes, as JSON. **Encrypted.** |
| `author` | text | no | Who made them. |

Unique: `name`, `version`.

#### skills

Skills of a source of type `postgres`.

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `id` | text | no | Name of the skill. |
| `created_at` | timestamp with time zone | no | When it was put there. |
| `sha256` | text | no | Fingerprint of the archive. |
| `archive` | bytea | no | The folder of the skill, as a zip file. |

<!-- end of tables -->

## State of flows

With `features.graph_flows`, the state of flows written with LangGraph is in tables that LangGraph makes itself, in the schema `langgraph` (`flows.checkpoint_schema`): `checkpoints` has one row for each step, `checkpoint_blobs` the values, `checkpoint_writes` what steps returned, and `checkpoint_migrations` the version of these tables. `thread_id` is the id of a flow in the table `flows`; there is no foreign key, and the application deletes the rows with the flow. The values are encrypted, so read them with `wallet-assistant-admin flow-run show`. `wallet-assistant-admin migrate` makes the tables.
## Table of Alembic

#### alembic_version

| Column | Type | Empty | Meaning |
|---|---|---|---|
| `version_num` | varchar(32) | no | The last migration that ran, a file in `src/wallet_assistant/migrations/versions` |
## Vector store

The embeddings of documents. `vector.collection` names the collection, index or table; it is not in the application's database, except with `pgvector`, where it is a table beside the others when `vector.url` names the same database. Every store holds the same fields:

| Field | Type | Meaning |
|---|---|---|
| `id` | text | The passage. Made from the document and the place in it |
| `kb` | text | Knowledge base, a row of `knowledge_bases`. Every search is limited by it |
| `doc` | text | Document, a row of `documents` |
| `text` | text | The passage. Encrypted with `knowledge.encrypt_passages` |
| `source` | text | File name, page and headings. Encrypted with `knowledge.encrypt_passages` |
| `vector` | vector | The meaning, `embedding.dimensions` numbers long |

| Store | Where they are |
|---|---|
| `pgvector` | Columns of a table; `vector` as `vector` or `halfvec` |
| `milvus` | Fields of a collection, `vector` as `FLOAT_VECTOR` |
| `qdrant` | `kb`, `doc`, `text` and `source` in the payload of a point |
| `elasticsearch`, `opensearch` | Fields of a document in an index |
| `weaviate` | Properties of an object |
| `chroma` | `text` is the document, `kb`, `doc` and `source` are metadata |
| `redis` | Fields of a hash |
| `mongodb` | Fields of a document, `id` as `_id` |
| `pinecone` | One namespace for each `kb`; the id is `doc#id`, the rest is metadata |
| `sqlite` | The table `chunks`, [below](#files-of-sqlite) |

Nothing links these rows to the database, so deleting a document deletes them by `kb` and `doc`. When a store was lost, index the documents again; the files are kept.

## Files of SQLite

With a backend `sqlite` a part has a file of its own instead of a server.

#### jobs

`queue.db`, with `queue.backend: sqlite`.

| Column | Type | Meaning |
|---|---|---|
| `topic` | text | Which queue: one for each role of the worker |
| `id` | text | The job |
| `kind` | text | What to do, such as `run.execute` |
| `ref_id` | text | On which row of the database |
| `visible_at` | real | From when on a worker may take it, in seconds since 1970 |
| `deliveries` | integer | How often a worker got it |
| `dead` | integer | 1 when it was put aside after `queue.max_deliveries` |

#### events

`events.db`, with `eventbus.backend: sqlite`.

| Column | Type | Meaning |
|---|---|---|
| `id` | integer | Number, in the order of the events |
| `channel` | text | The run, or another channel |
| `type` | text | Kind of event |
| `data` | text | Its content. Encrypted |
| `created_at` | real | In seconds since 1970; deleted after `eventbus.ttl_seconds` |

#### hits

`limits.db`, with `rate_limit.backend: sqlite`.

| Column | Type | Meaning |
|---|---|---|
| `key` | text | Who and which limit |
| `until` | integer | End of the time that is counted, such as a minute, in seconds since 1970 |
| `count` | integer | Requests in it |
#### objects

`files.db`, with `storage.backend: sqlite`.

| Column | Type | Meaning |
|---|---|---|
| `key` | text | `files/<id>`, with the id from `files` |
| `data` | blob | The uploaded file. Encrypted |

#### chunks

`<vector.collection>.db`, with `vector.backend: sqlite`.

| Column | Type | Meaning |
|---|---|---|
| `id` | text | The passage |
| `knowledge_base_id` | text | Knowledge base |
| `document_id` | text | Document |
| `text` | text | The passage |
| `source` | text | File name, page and headings |
| `vector` | blob | The meaning, as 32-bit floats |

`flows.db` holds the [state of flows](#state-of-flows) of LangGraph. `state.db`, with `persistence.checkpoints: sqlite` or `persistence.agent_files: sqlite`, has the tables of [State of agents](#state-of-agents) in the same form.
