# Playground and terminal chat

Two ways to try an agent and see what happens inside. Both show every model call with its prompt, tokens and time, the reasoning, tool calls with arguments and results, passages found, subagents, plans, guardrails and approvals.

| | Playground | Terminal chat |
|---|---|---|
| Start | `/playground` in the API, with `features.playground` | `wallet-assistant-admin chat` |
| Agent runs in | the API or a worker, as for any client | the process of the command |
| Needs | a key with `agents:write` or `admin` to see the steps | access to the configuration and the database |
| Good for | Showing somebody, comparing agents, testing headers | Development, servers without a browser, scripts |

Without any installation: `make dev` starts everything in one process with the playground on and prints its address and a key. `make chat` opens the terminal chat instead. Both forget everything at the end unless `data=data/dev` names a folder. `sqlite=1` takes a SQLite file instead of the temporary PostgreSQL.

## Playground

`features.playground` is off by default. When it is on, runs also produce `trace.*` events, which contain prompts and results in full. They pass through the event bus encrypted, and only keys with the scope `agents:write` or `admin` receive them. Switch it off again in production, or serve it from an internal API process only.

- **Sign in** with a method that is on. With an API key you can act as any user.
- **Conversations** are on the left. Each one is a thread of that user in the database; a new one begins with its first message.
- **Answers** show what happened in the order in which it happened: thinking, tool calls with arguments, results and progress, the plan, checks, questions and text. Click a line to open it.
- **Headers**, below the message box, are sent with every request of this page. Set a fixed `x-tenant-id` or a token here to try what a real client would send. Each one says who receives it, see [below](#headers-of-a-client).
- **System prompt**, beside it, shows the prompt of the agent. Change it and choose *Try here* to use the text for your next messages in this tab only, or *Save to the agent* for a new version that everybody gets, see [below](#another-system-prompt).
- **Details**, on the right, has more: **Steps** with the prompts the model received, tokens and times, **Events** with the raw stream, and **Harness** with what the installation consists of.
- An approval appears in the conversation with its exact arguments.
- With [images or speech](images-and-speech.md) on, there are buttons to attach a picture, to speak, and to have an answer read aloud.

The page is served by the API: a Jinja template, plain JavaScript and CSS in `src/wallet_assistant/playground`, with a strict content policy and no request to other servers.

```mermaid
flowchart LR
  page[Page in the browser] -- the public API --> api[API]
  api --> bus[[Event bus]]
  bus -- "message.delta, tool.*" --> all[Every client]
  bus -- "trace.*" --> ops[Operators only]
```

### Headers of a client

```mermaid
flowchart LR
  page["Playground<br/>x-tenant-id: acme<br/>x-debug: 1"] --> api{"API keeps those some<br/>forward_headers names"}
  api -- "x-tenant-id" --> run[Run]
  api -. "x-debug" .-> gone[dropped]
  run --> mcp["MCP server crm<br/>forward_headers: [x-tenant-*]"]
```

A header reaches an MCP server only when that server lets it through:

```yaml
mcp_servers:
  crm: { url: "https://crm.example.com/mcp", tools: [find_customer], forward_headers: [x-tenant-*] }
```

`authorization`, `cookie` and `x-api-key` must be named in full; a pattern does not include them. The sign-in of the playground uses one of these itself: a header of the same name is not sent then. Values stay in the tab, or in this browser when you choose to keep them. More: [security.md](security.md#headers-of-the-client).

### Another system prompt

```mermaid
flowchart LR
  edit[Changed text] -- Try here --> one["system_prompt in the request:<br/>this answer only"]
  edit -- Save to the agent --> all["PATCH /v1/agents/{id}:<br/>new version, for everybody"]
  one & all --> rules[+ ground rules] --> model[Model]
```

*Try here* is a field of the public API, so tests and scripts can use it as well:

```json
{"input": "What is in stock?", "system_prompt": "Answer in one sentence. Today is {{ date }}."}
```

It takes the same templates as the agent's own prompt and works with `/invoke`, `/stream` and `/runs`. It needs the scope `agents:write`: whoever may not change an agent cannot get around its instructions this way, and gets 403. Subagents keep their prompts. The text is stored encrypted with the run, so an answer that waits for an approval goes on with it. A saved version can be taken back with `POST /v1/agents/{id}/rollback`.

## Terminal chat

```sh
wallet-assistant-admin chat --agent assistant --user ada
wallet-assistant-admin chat -H 'x-tenant-id: 42'          # a header of the client, for tools that get it passed on
wallet-assistant-admin chat --image receipt.png           # with features.images; later in the conversation: /image PATH
```

It uses the configuration and the database of the application, but no queue and no event bus, so it works while these are down. It needs the extra `chat`. Shortcuts are in the footer. `a` approves and `r` rejects; Enter does nothing there, so a line typed too early approves nothing.

One question, for scripts:

```sh
wallet-assistant-admin chat --print "Say hello world to Ada"
echo "Summarise this" | wallet-assistant-admin chat --print -
wallet-assistant-admin chat --print "..." --json          # every event as a line of JSON
```

The answer goes to standard output and the steps to standard error. The exit code is 0 for an answer, 1 for a failure and 2 when a call waits for a decision; `--approve` approves every call that asks.
