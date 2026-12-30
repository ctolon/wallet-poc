# Add a plugin

A plugin is your own code around the calls of an agent: it can measure, change, refuse or repeat them. For checks of text use a [guard](add-a-guard.md), for more information in the prompt a [context source](add-a-context-source.md).

```mermaid
flowchart LR
  subgraph first [First plugin of the list]
    subgraph second [Second plugin]
      call[Model or tool call]
    end
  end
  request[Request] --> first --> result[Result, through both again]
```

A plugin is a Pydantic AI capability in `src/wallet_assistant/agent_runtime/plugins.py`, registered by name:

```python
from datetime import UTC, datetime


@plugin("office_hours_only")
@dataclass
class OfficeHoursOnly(AbstractCapability[Any]):
    """No messages at night."""

    async def wrap_tool_execute(self, ctx: Any, *, call: Any, tool_def: Any, args: Any, handler: Any) -> Any:
        if call.tool_name == "send_message" and not 8 <= datetime.now(UTC).hour < 18:
            return "Messages can only be sent between 8 and 18 UTC."
        return await handler(args)
```

| Method | Around |
|---|---|
| `wrap_model_request(ctx, *, request_context, handler)` | A request to the model |
| `wrap_tool_execute(ctx, *, call, tool_def, args, handler)` | One tool call. Not calling `handler` skips it |
| `before_model_request`, `after_model_request` | A step |
| `get_instructions`, `get_toolset` | Adds to the prompt, adds tools |

Ready-made capabilities of Pydantic AI and Pydantic AI Harness fit as well: return one from a function with `@plugin("name")`.

Switch it on for an agent, and for its subagents: `"plugins": ["office_hours_only"]`. The order of the list counts; the first is the outermost.

- The factory runs when an agent is built. One object then serves many runs at the same time, so keep nothing about a run in its attributes.
- The methods around calls are `async`, and many runs share one process: wait only with `await`, never with `time.sleep` or a client that blocks.
- A plugin sits inside the approval: what it refuses may already have been approved by the user.
- Never call a tool that writes yourself, and never call `handler` twice for one. The ledger catches the repetition, but the model gets a confusing answer.

A part that should have fields of its own in the definition of an agent is more than a plugin: [build-a-custom-harness.md](build-a-custom-harness.md) shows one.
