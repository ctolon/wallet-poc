# Tools

A tool is a function with a name, a description and typed arguments. An agent has the tools its definition names in `tools`, plus those that other fields bring along: `files`, `planning`, `subagents`, `sandbox` and so on, see [harness.md](harness.md#order-of-the-parts).

`GET /v1/admin/tools` lists every tool with its description, whether it changes something and whether it asks.

```mermaid
flowchart LR
  own[tools/own/] --> registry[(Registry<br/>every tool by name)]
  mcp[MCP servers] --> registry
  a2a[A2A agents] --> registry
  builtin[Built in] --> registry
  registry -- names in tools --> agent[Agent]
  fields[files, planning, subagents …] --> agent
  agent --> kind{Call}
  kind -- reads --> run[Runs at once]
  kind -- writes --> ask[User approves] --> ledger[Action ledger] --> once[Runs once]
```

| Where from | How | Guide |
|---|---|---|
| Your code | A file in `src/wallet_assistant/agent_runtime/tools/own/` | [how-to/add-a-tool.md](how-to/add-a-tool.md) |
| An MCP server | `mcp_servers` | [how-to/add-an-mcp-server.md](how-to/add-an-mcp-server.md) |
| Another agent | `a2a.peers` | [below](#other-agents) |
| Built in | | below |

## Built in

| Tool | Needs | What it does |
|---|---|---|
| `ask_user` | | Asks the user a question, with suggestions if the model likes. The run waits for the answer, up to `hitl.question_expires_in_seconds`. Not in one-off conversations |
| `save_memory`, `forget_memory` | `features.memory` | Remember a preference of the user in every later conversation, and forget it again |
| `save_episode`, `save_procedure` | `features.memory`, `agents.memory_kinds` | Remember how a piece of work ended, or how the user wants a task done, see [memory.md](memory.md#episodes-and-procedures) |
| `search_conversations`, `read_conversation` | `features.memory` | Find what was said before by words, by date or the newest, and read it from any place, see [memory.md](memory.md#earlier-conversations). With `agents.recall_tools: separate`, four tools with clearer names take the place of `read_conversation` |
| `create_schedule`, `list_schedules`, `cancel_schedule` | `features.schedules` | "Remind me on Friday": the agent is asked again, once or regularly, see [how-to/add-a-schedule.md](how-to/add-a-schedule.md#by-the-agent-itself) |
| `propose_skill` | `features.skill_proposals` | Writes a skill that counts once an administrator approves it |
| your flows | `features.graph_flows` | Several steps in a fixed order as one tool, see [graph-flows.md](graph-flows.md) |
| `list_conversations`, `send_to_conversation` | `features.conversation_messages` | See the user's other conversations and write to one, see [sessions.md](sessions.md#let-conversations-write-to-each-other) |
| `search_knowledge` | `features.rag` | Searches the `knowledge_base_ids` of the agent. The passages become the `sources` of the answer |
| `web_search`, `fetch_page` | `features.web_search` | Search the web and read a public page. Internal addresses are refused, and personal data is removed from the query. A page can still talk the model into opening an address that carries what it knows: for agents with confidential data set `web_search.allowed_hosts` |

## Tools that change something

A tool registered with `writes=True` asks the user first and sends its call through the action ledger. How that works: [architecture.md](architecture.md#approval-and-the-action-ledger). Which calls ask can be changed for every tool, pattern, server and command: [security.md](security.md#approval-policy).

In the web application, `web/src/lib/tools.ts` gives a tool a name and labels for its arguments.

## Tools that your client runs

Some tools only work where the user is: open a map, read the position of a phone, fill in a form on the page. Describe them in the settings, and give them to agents by name like any other tool:

```yaml
client_tools:
  locate:
    description: Where the user is now. Ask only when the answer depends on it.
    parameters: { type: object, properties: { exact: { type: boolean } } }
```

```mermaid
sequenceDiagram
  participant C as Your client
  participant S as Server
  participant M as Model
  C->>S: "Is there a pharmacy near me?"
  S->>M: request
  M-->>S: call locate
  S-->>C: run.interrupted, approval with tool "locate" and its args
  Note over C: runs it
  C->>S: resume: { type: answer, message: "52.5, 13.4" }
  S->>M: goes on with the result
```

- The run waits as it does for a question to the user: the approval has `answer` and `reject` in `allowed_decisions`, and expires after `hitl.question_expires_in_seconds`. One-off conversations have no such tools, because they cannot wait.
- The descriptions come from you. For those that come with a request, see below.
- The server does not run the tool and cannot check its result. If users could gain something by sending a false one, use a tool on the server. If it can hold text of strangers, such as a page, add `client/*` to `hitl.untrusted`.
- Your client has to know the tools. The web application here shows such a call with only a button to refuse it, so add yours to `web/src/components/approval.tsx`. Do not give them to agents that others reach over A2A or MCP: nobody there would run them.

### Tools described in the request

With `api.accept_client_tools: true`, a request to `/v1/responses` may describe functions itself, as with OpenAI. The agent has them for that answer only, beside its own tools, and the call comes back as `function_call`.

The model reads the descriptions, so everyone who may call the API can then write into the prompt. That is fine when your own server is the client. When browsers or strangers call the API directly, keep it off and use `client_tools`. A request cannot take the name of a tool of the server, cannot give subagents a tool, and has at most 64. `hitl.untrusted` covers their results with `client/*` as well.

## Other agents

Every entry of `a2a.peers` becomes a tool `ask_<name>`. The other agent gets the question and nothing else about the user, except headers named in `forward_headers`. Unless the peer is `read_only`, every call needs approval.

```yaml
a2a:
  peers:
    travel: { url: https://travel.example.com, description: Plans trips, read_only: true }
```
