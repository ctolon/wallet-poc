# Add an agent

An agent is a definition, not code. Add one when its purpose, its tools or its audience differ from the others. When only a side task differs, [a subagent](add-a-subagent.md) is enough.

```sh
curl localhost:8000/v1/agents -H "X-API-Key: $ADMIN_KEY" -H "Content-Type: application/json" -d '{
  "slug": "billing",
  "name": "Billing",
  "description": "Questions about invoices",
  "allowed_groups": ["finance"],
  "config": {
    "system_prompt": "You answer questions about invoices. If you do not know, say so.",
    "tools": ["hello_world", "search_knowledge"],
    "knowledge_base_ids": ["01a2…"],
    "max_model_calls": 15
  }
}'
```

| | |
|---|---|
| `slug` | The address: `/v1/agents/billing/invoke`, and the `model` for programs that speak OpenAI's API. It cannot be changed |
| `description` | For people and for other programs, which read it to decide when to ask this agent |
| `allowed_groups` | Who may use it. Empty: everybody who may chat. For all others it does not exist: they get 404. It counts at once and for every version, so a rollback opens nothing |
| `config` | Everything else: [agents.md](../agents.md), and every field with its limits in [configuration.md](../configuration.md#all-fields-of-an-agent) |

Names of tools, models and other parts are checked when you save. A name that does not exist is refused with 422.

## Then

```sh
wallet-assistant-admin dry-run                                   # the parts it is made of, and what asks the user
curl localhost:8000/v1/agents/billing/invoke -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{"input": "What is on invoice 12?"}'
```

Write a few questions with the answers you expect before users do: [add-an-evaluation.md](add-an-evaluation.md).

Every change with `PATCH /v1/agents/{id}` makes a new version; `POST …/rollback` goes back. Runs finish with the version they started with.

## In a new installation from the beginning

`wallet-assistant-admin seed` creates one agent, `assistant`. `agents.seed` in `deploy/config.yaml` changes its fields. Create more with the call above in your deployment: a second call with the same `slug` gets 409 and changes nothing.
