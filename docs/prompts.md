# Prompts

What the model is told is put together for every request:

```mermaid
flowchart LR
  subgraph def [Agent, versioned]
    sp[system_prompt]
  end
  subgraph set [Settings]
    sn[agents.snippets]
    va[agents.variables]
    gr[agents.ground_rules]
  end
  ml[(MLflow<br/>Prompt Registry)] -- alias --> sn
  sn -- include --> sp
  va --> sp
  sp --> text([Instructions])
  gr --> text
  ctx[Context sources:<br/>notes, your own] --> text
```

Prompts are Jinja templates. A snippet is a part that several agents share:

```yaml
agents:
  variables: { company: Acme }
  snippets:
    tone: "You work for {{ company }}. Short sentences, no jargon."
```

```json
{"system_prompt": "You answer questions about invoices.\n\n{% include \"tone\" %}"}
```

An unknown variable or snippet is refused when the agent is saved. To try a prompt without saving it, send `system_prompt` with a message; that needs the scope `agents:write`. What templates can do: [harness.md](harness.md).

## Versions

| Where | A new version | Go back | Who sees it |
|---|---|---|---|
| Prompt of an agent | every `PATCH /v1/agents/{id}` | `POST /v1/agents/{id}/rollback` | this agent |
| Snippets, variables, ground rules | `PATCH /v1/admin/config`, with [live configuration](live-configuration.md) | `POST /v1/admin/config/rollback` | all agents that use them |
| Prompts in MLflow | `register_prompt` or the MLflow page | move the alias | all agents that use them |

None of them needs a restart. Every run records the version of its agent, so you can see later which definition gave an answer.
Before a new version goes to users, `wallet-assistant-admin eval` asks the questions of a case file and checks the answers.


## MLflow Prompt Registry

For prompts that are written and compared in MLflow, by people who do not touch this application. Off by default, needs the extra `mlflow`.

```yaml
features: { mlflow: true }
mlflow:
  tracking_uri: http://mlflow:5000
  prompts:
    tone: house-style@production # snippet: prompt@alias, or prompt/version to stay on one
```

```python
import mlflow

mlflow.set_tracking_uri("http://mlflow:5000")
prompt = mlflow.genai.register_prompt(name="house-style", template="You work for {{ company }}. Short sentences.")
mlflow.genai.set_prompt_alias("house-style", "production", prompt.version)
```

Agents take it in like any other snippet, with `{% include "tone" %}`. MLflow and Jinja write variables the same way, so `company` is filled in from `agents.variables`.

```mermaid
sequenceDiagram
  participant E as Editor
  participant M as MLflow
  participant P as Every process
  participant A as Agents
  E->>M: register version 8, move "production" to it
  loop every mlflow.refresh_seconds
    P->>M: which version is "production"?
    M-->>P: 8, with its text
  end
  P->>P: does every agent accept it?
  P->>A: the next run uses version 8
```

| When | Then |
|---|---|
| MLflow does not answer | The last text stays in use, and a warning is logged |
| MLflow does not answer at the start | The process does not start: an agent without its prompt would answer wrongly |
| The new text uses an unknown variable | It is not taken, the last one stays, and an error is logged |
| A name is in `agents.snippets` too | Refused, so it is always clear which one counts |
| The prompt is a list of chat messages | Refused; a snippet is text |

The versions in use are in `GET /v1/admin/harness` under `prompts`. MLflow reads its credentials from its own variables, such as `MLFLOW_TRACKING_TOKEN` or `MLFLOW_TRACKING_USERNAME` and `MLFLOW_TRACKING_PASSWORD`. Its usage statistics are switched off here; set `MLFLOW_DISABLE_TELEMETRY=false` to send them.

The registry decides what your agents say. Give the right to move an alias to the same people who may change an agent.
