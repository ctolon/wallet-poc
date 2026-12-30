# Add a subagent

A subagent is a helper that the main agent calls for one task. It has its own prompt, tools and context, and only its answer comes back.

```mermaid
sequenceDiagram
  participant U as User
  participant A as Main agent
  participant S as Subagent "reader"
  U->>A: What changed between the two contracts?
  A->>S: task: read contract 1, list the terms
  Note over S: reads 40 pages in its own context
  S-->>A: 12 lines
  A->>S: task: the same for contract 2
  S-->>A: 14 lines
  A-->>U: answer from 26 lines
```

It is part of the definition of its agent:

```json
{
  "system_prompt": "You compare documents. Let the reader read each document, then compare its lists.",
  "tools": [],
  "subagents": [
    {
      "name": "reader",
      "description": "Reads one document and lists its terms. Tell it which document and what to look for.",
      "system_prompt": "Read the document you are told to. Answer with a list, one line for each term, with its page.",
      "tools": ["search_knowledge"],
      "model": "small"
    }
  ],
  "max_delegations": 6
}
```

| Field | |
|---|---|
| `description` | All the main agent knows about it. Say when to use it and what it needs to be told |
| `system_prompt` | It does not see the conversation, only the task. Say in which form it should answer |
| `tools`, `skills` | Its own. It gets nothing from the main agent, except that it searches the same knowledge bases |
| `model` | An alias from `llm.models`. A small one is often enough |

`general_purpose_subagent: true` adds one without a definition of its own: a copy of the agent for long side tasks.

- Its tools ask the user as those of the main agent do.
- Its model calls count for the same user and the same quota.
- A subagent cannot call another one.

Worth it: reading a lot to report a little, or a task for a cheaper model. Not worth it: a task with one or two tool calls, because every delegation costs at least two model calls. To hand a conversation to somebody else for good, make [a second agent](add-an-agent.md) and let your application switch. For an agent in another installation see [add-a-remote-agent.md](add-a-remote-agent.md).
