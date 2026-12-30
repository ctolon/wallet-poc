# Add an approval rule

By default every tool that changes something asks the user. Rules make that stricter or looser, for one tool, a pattern, a whole MCP server or a command.

```yaml
hitl:
  policy: writes
  tools:
    send_message: { required: true, enforced: true, expires_in_seconds: 600 }
    "export_*": { required: true } # reads, and still asks
    "mcp:wiki/*": { required: false }
```

```mermaid
sequenceDiagram
  participant U as User
  participant R as Run
  participant T as Tool
  R->>U: run.interrupted: export_orders(month: 3)
  Note over R: saved, no process waits
  U->>R: POST /v1/runs/{id}/resume: approve
  R->>T: export_orders(month: 3)
  T-->>R: result
  R-->>U: answer
```

| | |
|---|---|
| `required` | Whether it asks |
| `enforced` | No agent can turn it off |
| `decisions` | What the user may choose, `approve` and `reject`. Arguments cannot be changed: a rejection with a reason lets the agent propose others |
| `expires_in_seconds` | Without a decision the run ends as `expired` |

The exact name wins, then the first pattern that fits, then `policy`. One agent can ask for more with `"approvals": {"hello_world": "ask"}`.

## When a web page could give orders

`untrusted: [web_search, fetch_page]` under `hitl` makes every tool that changes something ask, once the conversation has read such text, also when a rule lets it pass: [security.md](../security.md#after-text-of-strangers).

## Look at the result

See the result for every tool: `wallet-assistant-admin dry-run`, or `GET /v1/admin/tools`. The complete order of the rules: [security.md](../security.md#approval-policy). How an application shows the question and answers it: [architecture.md](../architecture.md#approval-and-the-action-ledger).
