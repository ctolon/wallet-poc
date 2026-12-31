# Using the agents from other programs

Create a key once. `act_as` lets the key name the user whose conversations these are, in `X-User-Id`:

```sh
docker compose exec -T api wallet-assistant-admin create-key coding --scope chat --scope act_as --scope agents:read
export AGENTBURST_KEY=abk_...
```

| Program | MCP | Skill (HTTP) | As a model | A2A |
| --- | --- | --- | --- | --- |
| Claude Code | yes | yes | through LiteLLM | no client |
| Codex | yes | yes | through LiteLLM | no client |
| OpenCode | yes | yes | yes | no client |
| Pi | yes | yes | yes | no client |
| LiteLLM | yes |  | yes | yes |

An agent that asks a question passes it on in every way that keeps the conversation. An operation that needs approval waits until the user decides in the application.

```mermaid
flowchart LR
  coding[Claude Code, Codex,<br/>OpenCode, Pi]
  other[LiteLLM, your programs]
  coding -- MCP --> mcp["/mcp<br/>a tool for each agent"]
  other -- MCP --> mcp
  coding -- skill ask-agent --> http["/v1/agents/…"]
  coding & other -- as a model --> openai["/v1/chat/completions"]
  other -- A2A --> a2a["/a2a/…"]
  http --> runs[The same runs, agents,<br/>limits and approvals]
  mcp --> runs
  openai --> runs
  a2a --> runs
```

## MCP

`/mcp` offers every agent as the tool `ask_<slug>`. `mcp_server.approvals: true` lets the other program pass on the user's approval as well. Leave it off unless that program asks the user before each tool call: otherwise its model could approve by itself.

Clients of the protocol from 2026-07-28 on send no `initialize`, and can show a question of an agent to their user as a form. Older ones get the question as text and answer with the tool `answer_question`. The same address serves both.

**Claude Code**

```sh
claude mcp add --transport http agents http://localhost:8000/mcp --header "Authorization: Bearer $AGENTBURST_KEY" --header "X-User-Id: $USER"
```

**Codex**, in `~/.codex/config.toml`:

```toml
[mcp_servers.agents]
url = "http://localhost:8000/mcp"
bearer_token_env_var = "AGENTBURST_KEY"
env_http_headers = { "X-User-Id" = "USER" }
tool_timeout_sec = 600
```

**OpenCode**, in `opencode.json`:

```json
{
  "mcp": {
    "agents": {
      "type": "remote",
      "url": "http://localhost:8000/mcp",
      "oauth": false,
      "timeout": 600000,
      "headers": { "Authorization": "Bearer {env:AGENTBURST_KEY}", "X-User-Id": "{env:USER}" }
    }
  }
}
```

**Pi**, in its MCP configuration: the same address and headers, see [its documentation](https://github.com/earendil-works/pi/blob/main/packages/coding-agent/docs/mcp.md).

## Skill, without MCP

`integrations/ask-agent` is a skill with a small Python script that calls the HTTP API. Copy the folder to where the program looks for skills:

```sh
cp -r integrations/ask-agent ~/.claude/skills/            # Claude Code
cp -r integrations/ask-agent ~/.agents/skills/            # Codex, OpenCode, Pi
export AGENTBURST_URL=http://localhost:8000 AGENTBURST_USER=$USER
```

## With OpenAI's library

`/v1/responses` keeps the conversation on the server, and can ask the user for approval. `/v1/chat/completions` is for programs that send the whole conversation every time: nothing is kept, and the agent cannot ask. With the header `X-Thread-Id` it goes on with a stored conversation instead, and only the last message counts.

```python
from openai import OpenAI

ai = OpenAI(base_url="http://localhost:8000/v1", api_key="...", default_headers={"X-User-Id": "ada"})
first = ai.responses.create(model="assistant", input="Tell Grace that I am late")

for item in first.output:
    if item.type == "mcp_approval_request":  # show item.name and item.arguments to the user
        reply = [{"type": "mcp_approval_response", "approval_request_id": item.id, "approve": True}]
        print(ai.responses.create(model="assistant", input=reply, previous_response_id=first.id).output_text)
```

| In the API of OpenAI | Here |
|---|---|
| response, `resp_…` | A run |
| `conversation`, `previous_response_id` | A thread. An older response starts [a new one from there](#branches) |
| `store: false` | A one-off conversation: nothing is kept, and tools that need approval are left out |
| `background: true` | The worker does it; ask for it with `GET /v1/responses/{id}`, stop it with `/cancel` |
| `instructions` | Only at the start of a conversation, with the authority of the user, because the prompt belongs to the agent |
| `mcp_approval_request` in the output | An operation that waits for the user |
| `function_call` in the output | A question of the agent (`ask_user`), or [a tool that your client runs](tools.md#tools-that-your-client-runs). Answer with `function_call_output` |
| `tools` | Functions that your client runs: those in the settings by name, and [others when that is switched on](tools.md#tools-described-in-the-request). Tools such as `web_search` belong to the agent |
| `text.format`, and `response_format` in chat completions | `json_schema` and `json_object`, for this one answer |

When several calls wait, answer all of them in one request. The answer goes on in the same response, so it has the same id.

### Answers in a format

```python
city = {"type": "object", "properties": {"name": {"type": "string"}, "people": {"type": "integer"}}, "required": ["name", "people"]}
answer = ai.responses.create(model="assistant", input="Where is the Louvre?", text={"format": {"type": "json_schema", "name": "city", "schema": city}})
```

The agent uses its tools as always, and then delivers the answer as a call that follows the schema. The server checks it and sends it back to the model when it does not fit. It replaces a `response_schema` of the agent for this answer, and a stream carries it in one piece. The schema has to describe an object and may not contain itself; `pattern` is passed on to the model but not checked.

### Branches

Send an older `previous_response_id`, and the server copies the conversation up to that response into a new one, whose id is in `conversation`. The first stays as it is, and either can be deleted without the other. The copy starts with the messages, but the images in them stay with the first conversation, a sandbox starts empty, and files the agent wrote in the conversation are as they are now. The response has to be finished.

### What is different

| | |
|---|---|
| Sampling: `temperature`, `max_output_tokens`, `reasoning`, `top_p` | Accepted and ignored; the agent decides. A few of them are settings of a model |
| `tool_choice` | `auto` or `none` |
| `store: false` | Tools of the client and approvals need a stored response |
| `include`, `truncation`, `prompt`, `service_tier` | Ignored |
| Deleting a response | Not possible; delete the conversation with `DELETE /v1/threads/{id}` |
| `/v1/conversations` | Use `/v1/threads` |
| Taking up a broken stream | `GET /v1/runs/{id}/events` with `Last-Event-ID` |
| `cached_tokens`, `reasoning_tokens`, `annotations` | Always empty; sources are in `GET /v1/runs/{id}` |

## As a model

`/v1/chat/completions` and `/v1/responses` take the slug of an agent as `model`. Coding programs send their own tools with every request; set `api.ignore_client_tools: true` to drop these, otherwise the request is refused. The agent then answers with **its** tools and cannot edit your files, so this is for conversations, not for coding.

**OpenCode**, in `opencode.json`:

```json
{
  "provider": {
    "agents": {
      "npm": "@ai-sdk/openai-compatible",
      "options": { "baseURL": "http://localhost:8000/v1", "apiKey": "{env:AGENTBURST_KEY}", "headers": { "X-User-Id": "{env:USER}" } },
      "models": { "assistant": {} }
    }
  }
}
```

**Pi**, in `~/.pi/agent/models.json`:

```json
{
  "providers": {
    "agents": {
      "baseUrl": "http://localhost:8000/v1",
      "api": "openai-completions",
      "apiKey": "$AGENTBURST_KEY",
      "headers": { "X-User-Id": "me" },
      "models": [{ "id": "assistant" }]
    }
  }
}
```

Claude Code speaks the Anthropic API and Codex the OpenAI Responses API; LiteLLM translates both. With LiteLLM on port 4000:

```sh
ANTHROPIC_BASE_URL=http://localhost:4000 ANTHROPIC_AUTH_TOKEN=$LITELLM_KEY claude --model assistant
codex -c model=assistant -c model_provider=litellm -c 'model_providers.litellm={name="litellm", base_url="http://localhost:4000/v1", env_key="LITELLM_KEY", wire_api="responses"}'
```

Claude Code adds its own reminders to the user's message; the agent sees these too.

## A2A

Card: `/a2a/<slug>/.well-known/agent-card.json`, address: `POST /a2a/<slug>`. For other agent servers, such as LiteLLM. The card names the public address of this API, `a2a.public_url`, so that address must be reachable from there. The coding programs above have no A2A client.

## LiteLLM

`integrations/litellm.yaml` holds the entries for all of these. The other direction, LiteLLM as the source of models for the agents, is `provider: litellm` under `llm.models`.
