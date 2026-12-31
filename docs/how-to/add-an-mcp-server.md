# Add an MCP server

Tools, resources and prompts of a [Model Context Protocol](https://modelcontextprotocol.io) server need no code. The server must speak streamable HTTP. Both the protocol of 2026-07-28 and the versions before it work; the client finds out which one the server speaks.

```mermaid
sequenceDiagram
  actor U as User
  participant H as Harness
  participant S as MCP server
  H->>S: at the start: which tools are there?
  S-->>H: names, descriptions, arguments
  Note over H: the model calls create_issue
  H->>H: listed in tools? approved?
  H->>S: call, as the user or the application
  alt the server knows enough
    S-->>H: result
  else it needs a detail, with elicitation: true
    S-->>H: a form or the address of a page
    H-->>U: question, while the run is saved and waits
    U->>H: answer
    H->>S: the call again, with the answer
    S-->>H: result
  end
  H->>H: tool guardrail checks the result
```

```yaml
features:
  mcp: true
mcp_servers:
  github:
    url: https://api.githubcopilot.com/mcp/
    headers: { Authorization: "Bearer YOUR-TOKEN" } # better in app.env, see below
    tools: [search_issues, create_issue] # nothing else is offered
```

Then name the tools in an agent: `"tools": ["search_issues", "create_issue"]`.

1. **Find the names.** `wallet-assistant-admin mcp-tools github` lists what the server offers while `tools` is empty. A name in `tools` that the server does not have stops the start, and the message tells which one.
2. **Decide who the server acts for.** A fixed header is the same for every user, so list no tools that return data of a certain user. The other ways are [below](#who-the-server-sees).
3. **Decide what asks.** Every tool asks the user unless the server is `read_only: true` or the tool is in `reads`. Finer rules:

   ```yaml
   hitl:
     tools:
       "mcp:github/search_*": { required: false }
       "mcp:github/*": { required: true }
   ```

   The exact name wins, then the first pattern that fits.
4. **Check** with `wallet-assistant-admin dry-run`: it connects to the server and lists the tools with "reads" or "asks first".

## Tools that change something

MCP has no idempotency key of its own, so the ledger has to learn from you what it needs to know:

```yaml
mcp_servers:
  bank:
    url: https://bank.example.com/mcp
    tools: [send_money, get_transfer, balance]
    reads: [get_transfer, balance] # change nothing: no approval, not on the ledger
    actions:
      send_money: { target: [to], key: reference, lookup: get_transfer }
```

| Field | What it says | Without it |
|---|---|---|
| `target` | The arguments that name whom or what the call is aimed at | While one result is not known, no other call of this tool is sent |
| `key` | The argument that takes the idempotency key. The model does not see it. `key_prefix` is what it begins with | A call whose answer is lost stays unknown |
| `lookup` | A tool that only reads and finds an operation by that key, given in an argument of the same name. If it knows nothing it has to answer with an error or with nothing, not with a sentence | An operator has to [settle](../operations.md#when-something-is-stuck) it |
| `errors_are_final` | An error of the tool means that nothing was done | An error counts as "result unknown", because it may come from a payment that did arrive |
| `operation` | A name that tools doing the same share | The name of the tool |

Tools that the server itself marks as read-only stay off the ledger too. A call that `lookup` does not find is not sent again: many servers accept a second one. The start warns about tools without a key. `actions.require_for_mcp_writes` and `actions.require_key` refuse to start instead.

## What can be switched on

Everything besides tools is off until you name it.

| Feature of MCP | Setting | What it does here |
|---|---|---|
| Tools | `tools: [create_issue]` | Exactly these names |
| Resources | `resources: ["docs://handbook/*"]` | The agent gets the tools `<server>_list_resources` and `<server>_read_resource`, which see only addresses that fit |
| Prompts | `prompts: ["review_*"]` | Users find them under `GET /v1/mcp/servers/<server>/prompts`, with suggestions for the arguments. The text goes into the message box; it never becomes a system prompt |
| Elicitation | `elicitation: true` | The server may ask the user during a call, with a form or a page to open, up to `max_questions` times (10) |
| Progress | always | Steps of a long call appear as `tool.progress` in the events of the run |
| Sign-in | `auth` | See [below](#who-the-server-sees) |

## Questions of the server

With `elicitation: true` a question becomes an `ask_user` approval of the run, so the web client, the playground, the terminal and your own client show it the way they show other questions. Its arguments say more than those of an agent:

| Argument | |
|---|---|
| `question` | Starts with the name of the server, so the user knows who asks |
| `from` | `mcp:<server>` |
| `form` | The fields as JSON Schema. The answer is a JSON object; the API checks it against the form and refuses it with 422 if it does not fit. A form with one field takes plain text |
| `url` | A page to open. Show the whole address and let the user open it |

```bash
curl -X POST "$API/v1/runs/$RUN/resume" -H "X-API-Key: $KEY" -H "X-User-Id: ann" -H "Content-Type: application/json" \
  -d '{"decisions": [{"approval_id": "'$ID'", "type": "answer", "message": "{\"seat\": 12, \"window\": true}"}]}'
```

`reject` declines. The state is in the database: the user may answer tomorrow, and any process goes on. Requests without a saved conversation cannot wait, so the server is told there that nobody can be asked.

> [!WARNING]
> A server of the protocol before 2026-07-28 waits for the answer with an open connection. A saved run cannot keep one, so that call is cancelled and **made again** with the answer. A server that changes something before it asks does that twice. Try it before you switch elicitation on for an older server.

## Who the server sees

| The server should see | Setting |
|---|---|
| Your application, the same for everybody | `headers` with a fixed key, or `auth` of type `client_credentials` for a token that is renewed |
| The user, who signs in there | `auth` of type `oauth` |
| The user, with a key they create there | `auth` of type `user_key` |
| The user, by the sign-in of your company | `auth` of type `token_exchange` |
| What the client of this API sends | `forward_headers` |

[Connect accounts of users](connect-accounts-of-users.md) explains the four types of `auth`. Headers of the client:

```yaml
mcp_servers:
  crm:
    url: https://crm.example.com/mcp
    forward_headers: [authorization, x-tenant-id]
    tools: [find_customer]
```

Forward `authorization` only to a server that is meant to receive exactly this token. For any other server use `token_exchange`; a token that is passed on can be used by the receiver everywhere it is valid. More in [security.md](../security.md#headers-of-the-client).

## Pin the tools

A server can change the description of a tool at any time, and the model reads descriptions. Keep the version you have reviewed:

```bash
wallet-assistant-admin mcp-tools github > config/github-tools.json
```

```yaml
mcp_servers:
  github: { url: "https://api.githubcopilot.com/mcp/", tools: [create_issue], definitions: config/github-tools.json }
```

The start then reads the file instead of the server. A server that shows its tools only to a signed-in user needs the file; get it with a token of yours: `MY_TOKEN=… wallet-assistant-admin mcp-tools github --token-from MY_TOKEN`.

## Keep in mind

- A tool that changes something and is not described under [`actions`](#tools-that-change-something) is locked as a whole while the result of one call is not known.
- Results, resources and questions are text of somebody else. The ground rules tell the model to treat it as data, but give an agent that reads such text few tools that change something.
- Descriptions of the tools count as tokens in every request. List only what the agent needs, or switch on `tool_search`.
- The list of tools is read at the start. After a change of the server restart the processes.
- Secrets as references: `MCP_SERVERS__GITHUB__HEADERS__AUTHORIZATION=Bearer …` in `app.env`, or the whole value as `file:/run/secrets/github_header`.

The other direction, this project as an MCP server for Claude Code and others: [clients.md](../clients.md#mcp).

## What is left out

| | Why |
|---|---|
| Sampling, roots, logging | The protocol of 2026-07-28 marks them as deprecated and asks new implementations not to add them |
| Tasks | An extension to the protocol, not part of it. Long calls report progress and may take `timeout` seconds |
| Servers on standard input and output | Each is a program on the machine of its user. Here one process serves many users: run the server as a container of its own and give it an HTTP address |
