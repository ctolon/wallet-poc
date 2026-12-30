# Have several

Most things here can exist more than once. This page says where you add the second one, and how it is chosen.

```mermaid
flowchart TB
  subgraph config [Configuration]
    models[llm.models]
    mcp[mcp_servers]
    peers[a2a.peers]
    sources[skills.sources]
  end
  subgraph code [Code]
    tools[tools/own/]
    context[context/own/]
  end
  subgraph api [API, at any time]
    agents[Agents]
    kbs[Knowledge bases]
  end
  config & code -- named in --> agents
  kbs -- named in --> agents
```

| | How many | Add one | Chosen by |
|---|---|---|---|
| Conversations of a user | any | `POST /v1/threads`, see [sessions.md](../sessions.md) | the client, by `thread_id` |
| Agents | any | `POST /v1/agents` or the admin console | the client, by `slug` |
| Subagents | any for each agent | `subagents` in the definition | the model, by `description` |
| Models | any | `llm.models` | `model` and `fallback_models` of the agent |
| Tools | any | a file in `tools/own/` | `tools` of the agent, then the model |
| MCP servers | any | `mcp_servers` | `tools` of the agent, then the model |
| Other agents over A2A | any | `a2a.peers` | `tools` of the agent, then the model |
| Knowledge bases | any | `POST /v1/knowledge-bases` | `knowledge_base_ids` of the agent and the groups of the user, then the model |
| Document sources | any | `knowledge.sources` | `knowledge_base` of the source; several can fill one |
| Memories | five built in, any of your own | [memory.md](../memory.md) | the definition of the agent |
| Skill sources | any | `skills.sources` | `skills` of the agent, by name. The same name in two sources stops the start |
| Context sources | any | a file in `context/own/` | `context` of the agent |
| Guards | any | a file in `guards/own/`, or `guardrails.models` | those in `guardrails.checks`, for every agent; models for every agent or by `guards` of the agent |
| Ways to sign in | any mix | `auth`, see [security.md](../security.md) | what the request brings |
| API processes, workers | any | `--scale`, replicas, `worker.roles` | the queue |
| Queue, event bus, vector store, file storage, embedding, sandbox provider | **one** | | the setting `backend` or `provider` |

The things in the last row are infrastructure that every process shares. Two of them at once would mean deciding for every message or passage where it is. To use two, run two installations and connect their agents over A2A.

## Two models

```yaml
llm:
  default: small
  models:
    small: { provider: openai, model: your-small-model, api_key: env:OPENAI_KEY }
    large: { provider: anthropic, model: your-large-model, api_key: env:ANTHROPIC_KEY }
    local: { provider: vllm, model: your-local-model, base_url: http://vllm:8000/v1, external: false }
```

```json
{ "model": "large", "fallback_models": ["small"], "subagents": [{ "name": "reader", "model": "local", "description": "Reads long texts", "system_prompt": "Summarize what you are given." }] }
```

`external: false` says that the model is yours: personal data is not masked for it.

## Several agents or several subagents

```mermaid
flowchart LR
  q{Who decides<br/>which one answers?} -- the user or your application --> agents[Agents:<br/>own address, prompt, tools,<br/>knowledge and versions]
  q -- the model --> subs[Subagents:<br/>own prompt, tools and context,<br/>same user, same run]
```

Begin with one agent. Add a subagent when a side task fills the context with text that the answer does not need. Add an agent when its purpose, tools or documents differ.

## Two MCP servers

```yaml
mcp_servers:
  github: { url: https://api.githubcopilot.com/mcp/, tools: [search_issues, create_issue] }
  wiki: { url: https://wiki.example.com/mcp, tools: [search_pages], read_only: true }
```

An agent names the tools, not the server. Two tools with the same name stop the start. Rules can still mean one server: `"mcp:wiki/*"`, see [security.md](../security.md#approval-policy).

## Skills from several places

```yaml
skills:
  sources:
    - { type: filesystem, path: /mnt/skills }              # a folder with several skills
    - { type: filesystem, path: ./drafts/meeting-minutes } # one skill
    - { type: github, repository: example/skills, path: skills }
```

More: [add-a-skill.md](add-a-skill.md#skills-from-elsewhere).

## Several knowledge bases

Put all ids into `knowledge_base_ids`. The model is told what each one is about and searches all or one of them. When an agent for each is better: [knowledge.md](../knowledge.md#several-knowledge-bases).

## Several memories

They add up: an agent may use notes, files and earlier conversations at the same time, and your own beside them. [memory.md](../memory.md#several-on-one-agent) shows such an agent, and how to add a memory for a team.
