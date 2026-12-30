# Add a model

```yaml
llm:
  default: main
  models:
    main: { provider: openai, model: your-model, api_key: env:OPENAI_KEY }
    careful: { provider: anthropic, model: your-large-model, api_key: env:ANTHROPIC_KEY, max_tokens: 8000, timeout: 180 }
    local: { provider: vllm, model: your-local-model, base_url: http://vllm:8000/v1, external: false }
```

An agent names the alias, not the model, so you can replace the model behind it in one place:

```json
{ "model": "careful", "fallback_models": ["main"], "thinking": "medium" }
```

```mermaid
flowchart LR
  agent[Agent<br/>model: careful] --> alias[llm.models.careful]
  alias --> request[Request] -- answer --> done([Continue])
  request -- fails after max_retries --> next[fallback_models,<br/>one after the other] --> done
```

| | |
|---|---|
| `provider` | [adapters.md](../adapters.md#models) lists them. A server with OpenAI's interface that is not in the list: `openai_compatible` with `base_url` |
| `api_key` | A reference: `env:NAME` or `file:/path`. Keys go into `app.env` or `deploy/secrets`, never into this file |
| `external` | Whether text leaves your organisation. Then personal data is masked first. By default everything but servers you run yourself |
| `max_tokens` | Longest answer. Thinking counts too |

Try it before an agent uses it:

```sh
wallet-assistant-admin dry-run      # is the key there, does the configuration fit?
```

A fallback should be from another provider, or it fails for the same reason. It gets the same prompt, so test the agent with it once. `wallet-assistant-admin eval` compares two models with the same questions.

A provider that is not there at all: [add-an-adapter.md](add-an-adapter.md).
