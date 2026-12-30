# Add an agent from somewhere else

An agent that runs in another installation, or was built with another framework, becomes a tool of yours over [A2A](https://a2a-protocol.org).

```yaml
a2a:
  peers:
    travel:
      url: https://travel.example.com
      description: Plans trips. Tell it the dates and the budget.
      headers: { Authorization: env:TRAVEL_TOKEN }
      forward_headers: [x-tenant-id]
      read_only: true
```

```json
{ "tools": ["ask_travel"] }
```

```mermaid
sequenceDiagram
  participant A as Your agent
  participant T as Tool ask_travel
  participant P as Other agent
  A->>T: "Three days in Rome under 500 euros"
  T->>P: message, with configured and forwarded headers
  P-->>T: result
  T-->>A: its text, checked by the tool guardrail
```

- The other agent gets the question, not the conversation and not who asks, unless `forward_headers` tells it.
- `read_only: true` says that it changes nothing. Without that, every call asks the user.
- Its answer is foreign text. It can contain instructions, like a web page.

The other direction, your agents for others: every agent has a card at `/a2a/<slug>`, see [clients.md](../clients.md#a2a).
