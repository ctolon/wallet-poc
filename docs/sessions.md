# Conversations and users

A session is a conversation here, in the API a **thread**. It belongs to one user, and a user can have any number of them.

```mermaid
flowchart TB
  subgraph u1 [Ada]
    subgraph t1 [Conversation 1]
      a1[Messages, steps,<br/>scratch files, approvals]
    end
    subgraph t2 [Conversation 2]
      a2[Messages, steps,<br/>scratch files, approvals]
    end
    shared1[Notes, /memories/,<br/>search in own conversations]
  end
  subgraph u2 [Grace]
    subgraph t3 [Conversation 3]
      a3[Messages, steps,<br/>scratch files, approvals]
    end
    shared2[Notes, /memories/,<br/>search in own conversations]
  end
  t1 & t2 --- shared1
  t3 --- shared2
  t1 -. only with conversation_messages .-> t2
```

| | Seen by |
|---|---|
| Messages, steps of the agent, files in its working folder, approvals | this conversation |
| Notes, files under `/memories/`, search in earlier conversations | all conversations of the user, when the agent has those tools |
| Knowledge bases | all users of an agent that names them |

## Who the user is

The user comes from the sign-in and never from the request body or the model: the subject of the token, or `X-User-Id` with an API key that has the scope `act_as`. Every query filters by it, so the conversation of somebody else answers 404, as if it did not exist. How to sign in: [security.md](security.md).

## The life of a conversation

```mermaid
stateDiagram-v2
  [*] --> idle: POST /v1/threads, or the first message
  idle --> working: message
  working --> waiting: a call needs a yes
  waiting --> working: POST /v1/runs/{id}/resume
  working --> idle: answer
  idle --> [*]: deleted, or retention.conversation_days
```

One conversation works on one message at a time: a second one while it is working or waiting gets 409. Different conversations of the same user run side by side, also on different workers. Their state is in the database, so any process can continue any conversation, and a restart loses none.

| | |
|---|---|
| `POST /v1/threads` | Begin a conversation with an agent |
| `GET /v1/threads` | Those of the user |
| `POST /v1/agents/{id}/invoke`, `/stream`, `/runs` with `thread_id` | Go on. Without `thread_id` a new conversation begins; its id is in the answer |
| `POST /v1/threads/{id}/branch` with `run_id` | A copy up to and with that answer, to try another way. With `"before": true` the answer is left out, for "ask again" |
| `DELETE /v1/threads/{id}` | Delete it with everything that belongs to it |

## What the client does

The server keeps the conversations, the client keeps one id. It never sends the history again and has nothing to store for the agent.

```mermaid
sequenceDiagram
  participant C as Client
  participant A as API
  Note over C: "New conversation": forget the id
  C->>A: POST /v1/agents/{id}/stream, no thread_id
  A-->>C: X-Run-Id, events of the run
  C->>A: GET /v1/runs/{run_id}
  A-->>C: thread_id: keep it, such as in the address of the page
  C->>A: next message with this thread_id
  Note over C: user comes back tomorrow
  C->>A: GET /v1/threads, then /v1/threads/{id}/messages
  A-->>C: the list and the messages
```

| Moment | Request |
|---|---|
| The user opens a new conversation | None. Leave out `thread_id` with the first message, or call `POST /v1/threads` when the client wants the id first |
| Another tab or device | The same user and the same `thread_id` |
| The list at the side | `GET /v1/threads`, newest first; the title comes from the first message and `PATCH /v1/threads/{id}` changes it |
| A conversation should not be kept | `/v1/chat/completions` without `X-Thread-Id`, or `/v1/responses` with `store: false` |

When a conversation ends is a decision of the product, so the client makes it: a button, or a new conversation after a day without messages. The server only deletes, after `retention.conversation_days`.

## How a session, memory and context fit together

Three questions that are easy to mix up:

| | Question | Lives | Kept in |
|---|---|---|---|
| Session | What was said in this conversation? | until it is deleted | [checkpoints](persistence.md#checkpoints) and `runs` |
| Memory | What is known about this user from other conversations? | until the user or the agent deletes it | notes, `/memories/`, earlier conversations |
| Context | What does the model read for this one answer? | one request to the model | nowhere: it is put together again each time |

A model remembers nothing between two requests. The harness builds the context from the other two for every request:

```mermaid
flowchart TB
  msg["New message<br/>+ thread_id"] --> who{Whose<br/>conversation?}
  who -- "of somebody else" --> none[404]
  who -- yes --> load
  subgraph load [Read]
    direction LR
    cp[(Conversation:<br/>messages, summary,<br/>scratch files)]
    un[(User:<br/>notes, AGENTS.md)]
    ag[(Agent:<br/>prompt, tools, skills)]
  end
  load --> build[Put together] --> fit{Too long?}
  fit -- "clear_tool_results_at_tokens" --> clear[Old tool results out] --> model
  fit -- "summarize_at_tokens" --> sum[Old messages become<br/>a summary] --> model
  fit -- no --> model[Model]
  model -- asks for a tool --> tool[Tool, knowledge base,<br/>memory file, search in<br/>earlier conversations]
  tool -- result is a new message --> build
  model -- answer --> save[(Saved as part of<br/>the conversation)]
```

What that means for one message:

| Part of the context | Comes from | In every request | Limit |
|---|---|---|---|
| Prompt of the agent and ground rules | the agent's version, `agents.ground_rules` | yes | 20,000 characters for the prompt |
| Notes and your context sources | the user | yes, when switched on | `agents.context.max_tokens` |
| `/memories/AGENTS.md` | the user | with `long_term_memory` | none: keep it short |
| Summary and messages | the conversation | yes | `summarize_at_tokens`, and [what stays](harness.md#the-summary) |
| Results of tools | the conversation | yes, until they are cleared | `clear_tool_results_at_tokens`, `agents.keep_tool_results` |
| Other files, earlier conversations, passages | user, knowledge bases | only when the agent looks for them | by tool |

So a fact from yesterday's conversation reaches today's only through the memory of the user. If the agent has no memory tools, a new conversation begins with nothing. And a summary shortens what the model reads, not what is stored: the user still sees every message, and the agent [finds them again](memory.md#this-conversation-after-a-summary) when it has the tools for it.

An example. Ada has two conversations with an agent that has `save_memory`:

```mermaid
sequenceDiagram
  participant A as Ada
  participant H as Harness
  participant U as Memory of Ada
  A->>H: Conversation 1: "I am vegetarian. A menu for Friday?"
  H->>U: save_memory("Is vegetarian")
  H-->>A: menu
  A->>H: Conversation 1: "Make it cheaper"
  Note over H: knows the menu:<br/>same conversation
  H-->>A: cheaper menu
  A->>H: Conversation 2, no thread_id: "Lunch ideas?"
  H->>U: read notes
  Note over H: knows "Is vegetarian",<br/>does not know the menu
  H-->>A: vegetarian lunch
```

What each layer of memory is good for: [memory.md](memory.md). How the context is ordered and shortened: [harness.md](harness.md#context).

## What is remembered for one conversation

The messages are the memory of the conversation, with the results of tools; old parts are summarised when they grow too long. Longer working material goes into files with `files: scratch`, which the agent finds again in the next message. Both belong to this conversation only and are deleted with it. What should outlive it needs [notes or memory files](memory.md), which belong to the user.

## Let conversations write to each other

Off by default. A user who researches in one conversation and writes in another can have the first tell the second what it found:

```yaml
features: { conversation_messages: true }
```

```json
{"tools": ["list_conversations", "send_to_conversation"]}
```

Both the feature and the tools are needed, and only conversations whose agent has `send_to_conversation` can be reached. An agent sees nothing of another conversation but its title, its agent and its status; what it should know has to be written to it.

```mermaid
sequenceDiagram
  participant U as User
  participant A as Conversation "Research"
  participant B as Conversation "Report"
  U->>A: "Give the numbers to the report"
  A->>A: list_conversations
  A->>B: send_to_conversation(id, "Revenue: ...")
  Note over B: idle: starts at once<br/>busy: when it has finished
  B->>B: a new run, marked as coming<br/>from another conversation
  B-->>U: the user finds the answer in "Report"
```

| | |
|---|---|
| Whose | Only conversations of the same user. One-off conversations take no part |
| Delivery | As a new run in the other conversation, visible like any other. What arrives while it is busy waits, in order, and is delivered together |
| Trust | The text is marked as written by an agent and not by the user. Approvals work as always: a message cannot say yes to a call |
| No endless talks | After `agents.max_message_hops` messages in a row, 4 by default, the next one is refused until the user writes again |
| Cost | The runs count for the user, with the same limit of tokens for each day |
| Ask before sending | `hitl: { tools: { send_to_conversation: { required: true } } }` |
| Stored | Encrypted, part of the export, deleted with the conversation that received it |

For work that one answer needs, use [subagents](agents.md) instead: they report back within the same run. Messages are for conversations that live on their own.
