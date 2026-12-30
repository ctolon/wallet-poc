# Memory

An agent has no single memory. It has layers that differ in who writes them, how long they live and when the model sees them. Each one is switched on by itself, and an agent can use all of them together.

```mermaid
flowchart TB
  subgraph thread [One conversation]
    messages[Messages and tool results]
    scratch[Files, /note.txt]
  end
  subgraph user [One user, all conversations]
    notes[Notes]
    memfiles[Files under /memories/]
    earlier[Earlier conversations]
  end
  subgraph shared [All users of the agent]
    skills[Skills]
    kb[Knowledge bases]
    own[Your own memory,<br/>such as notes of a team]
  end
  thread --> model[Model]
  user --> model
  shared --> model
```

| Layer | Switch it on | Who writes | The model sees it |
|---|---|---|---|
| Messages | always on | every step | always; old parts as a summary |
| Files of the conversation | `files: scratch` | the agent | when it opens one |
| Notes | `features.memory`, and the tools `save_memory` and `forget_memory` | the agent, for facts worth keeping | in every answer |
| Memory files | `files: persistent` | the agent | when it opens one; `/memories/AGENTS.md` in every answer with `long_term_memory` |
| Earlier conversations | `features.memory`, and the tools `search_conversations` and `read_conversation` | nobody, they are there | when it searches |
| Your own | [code](how-to/add-a-memory.md#a-memory-of-your-own) | you decide | you decide |

## Which one

```mermaid
flowchart TB
  start([Something should be remembered]) --> life{For how long?}
  life -- this conversation --> size{Long, or worked on<br/>in several steps?}
  size -- no --> messages[Nothing to do:<br/>it is in the messages]
  size -- yes --> scratch[files: scratch]
  life -- later conversations --> who{Whose is it?}
  who -- one user --> form{What is it?}
  form -- a short fact --> notes[Notes]
  form -- a text that grows --> files[Memory files]
  form -- what was said before --> recall[Search in earlier<br/>conversations]
  who -- a team or everybody --> writer{Who writes it?}
  writer -- people --> kb[Knowledge base or skill]
  writer -- the agent --> own[A memory of your own]
```

Start with notes. They need no upkeep, users can see and delete them, and they cost few tokens. Add memory files when the agent should keep longer texts, such as a profile or a running project.

## Several on one agent

```json
{
  "tools": ["save_memory", "forget_memory", "search_conversations", "read_conversation"],
  "files": "persistent",
  "long_term_memory": true
}
```

With all of them on, tell the agent in `system_prompt` what goes where. Without that, the same fact ends up in two places, and one of them gets old:

```
Short facts about the user, such as a preferred language, are notes: use save_memory.
Projects that take more than one conversation have a file each in /memories/projects/.
When the user refers to an earlier conversation, search for it instead of guessing.
```

What one request then looks like:

```mermaid
sequenceDiagram
  participant U as User
  participant H as Harness
  participant M as Model
  participant S as Stores
  U->>H: "Go on with the offer for Rome"
  H->>S: notes, AGENTS.md
  H->>M: instructions + notes + AGENTS.md + messages
  M->>H: read_file("/memories/projects/rome.md")
  H->>S: file of this user
  H->>M: its text
  M->>H: write_file("/memories/projects/rome.md", …)
  M->>H: answer
  H->>S: messages, as a checkpoint
```

## Notes

A note is one sentence about a user. `save_memory` writes it, `forget_memory` removes it, and all notes of the user are part of every answer through the context source `notes`. `agents.max_memories` is the limit for each user. Users see and delete them with `/v1/memories`.

The model decides when to save, the code decides what may be saved. `agents.refuse_in_notes` lists what is refused: `secrets` (passwords, codes, keys), `personal_data` (numbers of cards, accounts and phones, e-mail addresses) and `amounts` of money. These are patterns: they catch the usual forms, not every way to write a secret. When a preference changes, `save_memory` puts the new note in the place of the old one, which it names in `replaces`.

Notes belong to the user, not to the agent: every agent with these tools reads and writes the same ones. That is what you want for "prefers short answers". For facts that only one agent should know, give the others no memory tools, or write [a memory of your own](how-to/add-a-memory.md#a-memory-of-your-own).

### Episodes and procedures

Two more kinds of notes, both off:

| Kind | Tool | Holds | When there are too many |
|---|---|---|---|
| `fact` | `save_memory` | What the user prefers. Always there | `agents.max_memories`, 100; then nothing more is saved |
| `episode` | `save_episode` | How a piece of work ended: what was wanted, done and found | `agents.max_episodes`, 20; the oldest goes |
| `procedure` | `save_procedure` | How this user wants a certain task done, step by step | `agents.max_procedures`, 20; then nothing more is saved |

```yaml
agents: { memory_kinds: [episode, procedure] }
```

Then give the agent the tools `save_episode` and `save_procedure`. `forget_memory` removes all kinds. All notes are in every request, so the two limits are also a limit on tokens: 20 episodes of 1500 characters are about 7500 tokens.

- Use episodes when work goes on over several conversations. For "what did we say about ...", [earlier conversations](#earlier-conversations) are enough and cost nothing until they are asked for.
- A procedure of one user is not a skill: a skill is written by you and holds for everybody.
- A procedure steers later answers, so a stranger's text must not become one. The tool says so, but a model can be talked into things: with `hitl.untrusted`, the user is asked before any note is saved once the conversation has read text of strangers. See [security.md](security.md#approval-policy).

### How long they stay

```yaml
retention:
  note_days: { episode: 90 } # facts and procedures stay
  memory_file_days: 365 # files under /memories/ that nobody has changed for a year
```

Without these settings notes and files stay until somebody deletes them. The periodic job `retention` applies them.

### Users who want no memory

With `agents.users_switch_memory: true` a user can switch it off and on:

```bash
curl -X PUT localhost:8000/v1/memories/settings -H "$KEY" -H "$USER_ID" -H "Content-Type: application/json" -d '{"on": false}'
```

`GET` on the same address says what holds. While it is off, agents get no notes, no `/memories/` and none of the tools that save notes or search earlier conversations, from the next answer on, and answers are not embedded for the search by meaning. The conversation itself works as before. What was saved stays, unread: `DELETE /v1/memories` removes the notes.

## Memory files

With `files: persistent` the agent has a folder `/memories/` for each user, beside its scratch files. There can be any number of files in it.

```mermaid
flowchart LR
  index["/memories/AGENTS.md<br/>short: who the user is,<br/>and which files exist"] -- loaded in every answer --> model[Model]
  index -. names .-> a["/memories/projects/rome.md"]
  index -. names .-> b["/memories/style.md"]
  a & b -- opened when needed --> model
```

`long_term_memory` loads `AGENTS.md` and nothing else, so keep that one short and let it point to the others. An agent does this by itself when `system_prompt` asks for it:

```
Keep /memories/AGENTS.md under 30 lines: facts about the user, and one line for each other file in /memories/.
```

Files are shared by all agents with `files: persistent`, as notes are. To give agents areas of their own, name a folder for each and close the others with `file_permissions`:

```json
{ "file_permissions": [
  { "operations": ["read", "write"], "paths": ["/memories/sales/**"], "mode": "allow" },
  { "operations": ["read", "write"], "paths": ["/memories/**"], "mode": "deny" }
] }
```

They are in the database, in a [SQLite file](persistence.md#everything-in-sqlite), or in ordinary [folders](persistence.md#in-folders-instead-of-the-database): `persistence.agent_files`.

## Earlier conversations

Nothing has to be saved for this layer. The agent searches the finished answers of the user, newest `agents.recall_runs` first, and reads a whole conversation when an extract fits. The way through the code: [harness.md](harness.md#memory).

| Question | How it is found |
|---|---|
| "What did I ask last?" | an empty `query`: the newest answers |
| "What did we talk about last week?" | `after` and `before`, both days included |
| "What was that about the blue bicycle?" | the words, ranked with BM25 |
| "I asked about looking after a plant", and the word was cactus | the meaning, with `features.semantic_recall` |

Days are those of `agents.timezone`, and so is `{{ date }}` in prompts. The dates narrow the search in the database, so a week long ago is found even when more than `agents.recall_runs` answers came after it. The agent gets the best `agents.recall_results`, 5 unless you change it, and can read the whole conversation of each.

### By meaning

`features.semantic_recall` adds the model under `embedding`. Any service with OpenAI's API works, such as vLLM: a hosted one, or one on this machine. Only the address differs.

```yaml
features: { semantic_recall: true }
embedding:
  provider: openai_compatible
  model: Qwen/Qwen3-Embedding-4B
  base_url: https://embeddings.example.com/v1 # or http://host.docker.internal:8001/v1
  api_key: env:EMBEDDING_API_KEY
  dimensions: 1024
  send_dimensions: true # start vLLM with --hf-overrides '{"is_matryoshka": true}'
  external: true # false when it runs inside your organisation
agents: { recall_min_score: 0.3 }
```

- The job `conversation_vectors` of the worker embeds new answers every 15 seconds, and old conversations when the feature is switched on. Until then an answer is found by its words.
- Words and meaning are both searched and the two rankings joined, because names and numbers are found better by words.
- When the service does not answer within five seconds, the search goes on with words alone.
- Vectors are encrypted, in the table `run_vectors`, and deleted with their conversation. They need no vector store.
- What users wrote and what they were answered goes to this service. With `external: true` card, account, identity and phone numbers and e-mail addresses are masked first; names and amounts are not.
- After a change of `model`, `dimensions` or `document_prefix` everything is embedded again by itself. When the model behind the same name changes, empty `run_vectors`.
- `agents.recall_min_score` depends on the model. Try some questions and raise it when unrelated conversations are found.
- The provider `hash` only knows words, so it adds nothing here, and production refuses it.


## Export, deletion, limits

| | Conversation | Notes | Memory files | Earlier conversations |
|---|---|---|---|---|
| Encrypted | yes | yes | yes | yes, they are the conversations |
| In `/v1/privacy/export` | yes | yes | yes | yes |
| Deleted by | `DELETE /v1/threads/{id}`, `retention.conversation_days`, erase | `DELETE /v1/memories/{id}`, `retention.note_days`, erase | the agent, `retention.memory_file_days`, erase | as conversations |
| Limit | `summarize_at_tokens` | `agents.max_memories` | none; ask for short files | `agents.recall_runs` |

One-off conversations cannot be searched later.
