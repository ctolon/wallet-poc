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

## Several at once

A model may call `task` several times in one step, and those subagents work at the same time. `max_delegations` limits how many there are in one answer, `max_parallel_delegations` how many work at once; the others wait. `agents.max_parallel_delegations` sets the second for all agents, 0 means no limit. Set it when your model server is small or your provider limits requests per minute.

## A team that the agent puts together

For twenty documents, twenty calls of `task` are slow to write for a model, and all twenty answers fill its context. With `delegation_scripts` it writes one short Python script instead that starts the subagents and combines what they find:

```python
summary = await asyncio.gather(*[reader(task=f"Read contract {n}") for n in range(1, 21)])
```

```json
{ "code_interpreter": ["python"], "delegation_scripts": true, "max_delegations": 30, "max_parallel_delegations": 5 }
```

The tool is `run_workflow`, from the harness's `DynamicWorkflow`. The script has no network and no files, and `agents.code_seconds` limits its own work, not the time it waits.

- Only subagents that read. An agent with a subagent whose tools write or ask the user is refused, and so is one with `files` or `sandbox`. Nobody could be asked in the middle of a script.
- After a crash the whole script runs again. That is safe because nothing was changed, but the tokens are spent twice. Calls of `task` go on where they stopped.
- `max_delegations` counts the subagents of scripts apart from those of `task`. Every one spends tokens: set `quota.tokens_per_run` as well.

## When

Worth it: reading a lot to report a little, or a task for a cheaper model. Not worth it: a task with one or two tool calls, because every delegation costs at least two model calls. To hand a conversation to somebody else for good, make [a second agent](add-an-agent.md) and let your application switch. For an agent in another installation see [add-a-remote-agent.md](add-a-remote-agent.md).
