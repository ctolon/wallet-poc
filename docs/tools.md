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
| `search_conversations`, `read_conversation` | `features.memory` | Find earlier conversations of the user by words, by date or the newest, and read one, see [memory.md](memory.md#earlier-conversations) |
| `list_conversations`, `send_to_conversation` | `features.conversation_messages` | See the user's other conversations and write to one, see [sessions.md](sessions.md#let-conversations-write-to-each-other) |
| `search_knowledge` | `features.rag` | Searches the `knowledge_base_ids` of the agent. The passages become the `sources` of the answer |
| `web_search`, `fetch_page` | `features.web_search` | Search the web and read a public page. Internal addresses are refused, and personal data is removed from the query. A page can still talk the model into opening an address that carries what it knows: for agents with confidential data set `web_search.allowed_hosts` |

## Tools that change something

A tool registered with `writes=True` asks the user first and sends its call through the action ledger. How that works: [architecture.md](architecture.md#approval-and-the-action-ledger). Which calls ask can be changed for every tool, pattern, server and command: [security.md](security.md#approval-policy).

In the web application, `web/src/lib/tools.ts` gives a tool a name and labels for its arguments.

## Other agents

Every entry of `a2a.peers` becomes a tool `ask_<name>`. The other agent gets the question and nothing else about the user, except headers named in `forward_headers`. Unless the peer is `read_only`, every call needs approval.

```yaml
a2a:
  peers:
    travel: { url: https://travel.example.com, description: Plans trips, read_only: true }
```
