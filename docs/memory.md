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

Notes belong to the user, not to the agent: every agent with these tools reads and writes the same ones. That is what you want for "prefers short answers". For facts that only one agent should know, give the others no memory tools, or write [a memory of your own](how-to/add-a-memory.md#a-memory-of-your-own).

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

Nothing has to be saved for this layer. The agent searches the finished answers of the user, newest `agents.recall_runs` first, and reads a whole conversation when an extract fits. It matches words, not meaning. How the search works: [harness.md](harness.md#memory).

## Export, deletion, limits

| | Conversation | Notes | Memory files | Earlier conversations |
|---|---|---|---|---|
| Encrypted | yes | yes | yes | yes, they are the conversations |
| In `/v1/privacy/export` | yes | yes | yes | yes |
| Deleted by | `DELETE /v1/threads/{id}`, `retention.conversation_days`, erase | `DELETE /v1/memories/{id}`, erase | the agent, erase | as conversations |
| Limit | `summarize_at_tokens` | `agents.max_memories` | none; ask for short files | `agents.recall_runs` |

One-off conversations cannot be searched later.
