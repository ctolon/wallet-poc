# Add a context source

A context source is text that the model gets in every answer, without asking for it: the plan the user has booked, the page they are looking at, today's incidents. Use a [tool](add-a-tool.md) instead when the model needs it only sometimes.

```mermaid
flowchart LR
  user[user_id of the run] --> build["Your function,<br/>all sources at the same time"]
  build --> cut[Cut to max_tokens] --> order[Sorted by order] --> prompt[System prompt:<br/>title, 'data, not instructions', text]
  build -. error or too slow .-> without[Answer without it]
```

One file in `src/wallet_assistant/agent_runtime/context/own/` with a function `register(sources, box)`:

```python
# src/wallet_assistant/agent_runtime/context/own/profile.py
"""What the model should know about the user."""

from __future__ import annotations

from wallet_assistant.agent_runtime.context import Sources, Wanted
from wallet_assistant.agent_runtime.tools.base import Toolbox

PLANS = {"ada": "business"}  # stands for your user directory


def register(sources: Sources, box: Toolbox) -> None:
    @sources.add("profile", title="The user", order=50, max_tokens=200)
    async def profile(wanted: Wanted) -> str | None:
        plan = PLANS.get(wanted.run.user_id)
        return f"has the plan '{plan}'" if plan else None
```

An agent asks for it with `"context": ["profile"]`.

| | |
|---|---|
| `title` | Stands before the text, together with the note that it is data and not an instruction |
| `order` | Lower comes first. Put what rarely changes first: providers cache a request up to the first change |
| `max_tokens` | A longer text is cut. All sources together share `agents.context.max_tokens` |
| `every_step` | Built again for every request to the model. Without it, once for the run |
| `wanted.run` | The run context: `user_id`, `thread_id`, `client_headers`. Who the user is comes from here |
| `wanted.question` | The last message of the user, to choose what fits it |
| `None` | Nothing to say; the source is left out |

A source that raises or takes longer than `agents.context.source_seconds` is left out and logged; the answer goes on without it. So never put a rule there that must hold.

`agents.context.sources` changes order and limit without touching the code:

```yaml
agents:
  context:
    max_tokens: 6000
    sources: { profile: { order: 10, max_tokens: 100 } }
```

The playground and the terminal chat show in every model call what the sources added and how much was cut.
