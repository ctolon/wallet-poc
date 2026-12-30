# Build a custom harness

This guide turns the project into a support desk: an agent that reads and opens tickets, with a part of the harness that does not exist yet. You touch every place where such a project usually grows. Everything runs with the scripted model, so no account is needed.

## Where a change belongs

Take the first answer that fits. Further down means more code to maintain.

```mermaid
flowchart TB
  want([I want the agent to ...]) --> a{behave differently?}
  a -- yes --> def[Agent definition:<br/>prompt, model, limits, subagents]
  a -- no --> b{follow a procedure<br/>for some tasks?}
  b -- yes --> skill[Skill]
  b -- no --> c{do or look up something?}
  c -- yes --> tool[Tool, or an MCP server]
  c -- no --> d{always know something?}
  d -- yes --> source[Context source]
  d -- no --> e{never say or see something?}
  e -- yes --> guard[Guard]
  e -- no --> f{Is it the same<br/>for every agent that has it?}
  f -- yes --> plugin[Plugin]
  f -- no, agents set it --> part[New part of the harness<br/>with its own field]
```

This guide does a tool, a skill, a new part and a definition. The others have guides of their own: [context source](add-a-context-source.md), [guard](add-a-guard.md), [plugin](add-a-plugin.md), [MCP server](add-an-mcp-server.md).

## 1. The other system: a port and an adapter

The application says what it needs from a ticket system, in a `Protocol`. It does not know which system it is.

```python
# src/wallet_assistant/application/ports/tickets.py
"""What the support desk needs from a ticket system."""

from __future__ import annotations

from typing import Any, Protocol


class Tickets(Protocol):
    async def of(self, user_id: str) -> list[dict[str, Any]]: ...

    async def read(self, user_id: str, ticket_id: str) -> dict[str, Any] | None: ...

    async def open(self, user_id: str, title: str, details: str, key: str) -> dict[str, Any]:
        """With the same key again, return the first ticket and open no second one."""
        ...

    async def find(self, user_id: str, key: str) -> dict[str, Any] | None:
        """The ticket that was opened with this key, if any."""
        ...
```

The first adapter keeps tickets in memory. A real one calls your ticket system and has the same methods.

```python
# src/wallet_assistant/adapters/demo/tickets.py
"""Tickets in memory, for development and tests."""

from __future__ import annotations

from typing import Any

from wallet_assistant.domain.errors import ActionFailed

LOG = "\n".join(f"12:{i // 60:02}:{i % 60:02} the pump reports pressure {i}" for i in range(400))


class MockTickets:
    def __init__(self) -> None:
        self._tickets = [{"id": "T-1", "title": "The pump is too loud", "details": LOG}]
        self._by_key: dict[str, dict[str, Any]] = {}

    async def of(self, user_id: str) -> list[dict[str, Any]]:
        return [{"id": t["id"], "title": t["title"]} for t in self._tickets]

    async def read(self, user_id: str, ticket_id: str) -> dict[str, Any] | None:
        return next((t for t in self._tickets if t["id"] == ticket_id), None)

    async def open(self, user_id: str, title: str, details: str, key: str) -> dict[str, Any]:
        if not title.strip():
            raise ActionFailed("a ticket needs a title")
        if key not in self._by_key:
            ticket = {"id": f"T-{len(self._tickets) + 1}", "title": title, "details": details}
            self._tickets.append(ticket)
            self._by_key[key] = {"reference": ticket["id"]}
        return self._by_key[key]

    async def find(self, user_id: str, key: str) -> dict[str, Any] | None:
        return self._by_key.get(key)
```

## 2. The tools

Two that read and one that writes. The file is found by itself. Why each line is there: [add-a-tool.md](add-a-tool.md).

```python
# src/wallet_assistant/agent_runtime/tools/own/tickets.py
"""The tools of the support desk."""

from __future__ import annotations

from wallet_assistant.adapters.demo.tickets import MockTickets
from wallet_assistant.agent_runtime.tools.base import Context, Registry, Toolbox, to_json
from wallet_assistant.application.ports.tickets import Tickets
from wallet_assistant.domain.errors import NotFound


def register(tools: Registry, box: Toolbox) -> None:
    tickets: Tickets = MockTickets()

    @tools.add()
    async def list_tickets(ctx: Context) -> str:
        """The tickets of the user, with id and title."""
        return to_json(await tickets.of(ctx.deps.run.user_id))

    @tools.add()
    async def read_ticket(ctx: Context, ticket_id: str) -> str:
        """All details of one ticket. The id looks like T-1."""
        ticket = await tickets.read(ctx.deps.run.user_id, ticket_id)
        if ticket is None:
            raise NotFound(f"there is no ticket {ticket_id}")
        return to_json(ticket)

    @tools.add(writes=True)
    async def open_ticket(ctx: Context, title: str, details: str) -> str:
        """Open a ticket. The user confirms on their own screen, so do not ask for confirmation in chat."""
        run = ctx.deps.run
        result = await box.actions.run(
            run,
            ctx.tool_call_id or "",
            "open_ticket",
            {"title": title, "details": details},
            lambda key: tickets.open(run.user_id, title, details, key),
        )
        return to_json(result)

    box.actions.lookup("open_ticket", tickets.find)
```

## 3. A new part of the harness

Tickets can carry long logs. The agent needs the beginning and the end, not 400 lines in between, and each agent should set its own limit. So this becomes a part with a field, `max_result_chars`.

A part is a capability around the tool calls:

```python
# src/wallet_assistant/agent_runtime/short_results.py
"""Cuts the middle out of long tool results."""

from __future__ import annotations

from typing import Any

from pydantic_ai.capabilities import AbstractCapability


def shortened(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n[{len(text) - 2 * half} characters left out]\n{text[-half:]}"


class ShortResults(AbstractCapability[Any]):
    def __init__(self, limit: int) -> None:
        self._limit = limit

    async def wrap_tool_execute(self, ctx: Any, *, call: Any, tool_def: Any, args: Any, handler: Any) -> Any:
        result = await handler(args)
        return shortened(result, self._limit) if isinstance(result, str) else result
```

The field goes into `AgentConfig`. Its `description` is the documentation: the API, `docs/configuration.md` and the admin tools take it from there.

```diff
# src/wallet_assistant/agent_runtime/config.py
     tool_retries: int = Field(default=2, ge=0, le=5, description="Only for tools that do not write")
+    max_result_chars: int | None = Field(default=None, ge=200, description="Cut the middle out of longer tool results")
```

And the part goes into the list. **Its place matters**: the first entry is the outermost, so it sees a result last. In front of the guardrails, `ShortResults` cuts a text from which the secrets are already gone. Behind them it could cut a key in half, and no pattern would recognise the rest.

```diff
# src/wallet_assistant/agent_runtime/harness.py
         stack += [PLUGINS[name]() for name in c.plugins]
+        if c.max_result_chars:
+            stack.append(ShortResults(c.max_result_chars))
```

```diff
# src/wallet_assistant/agent_runtime/harness.py
 from wallet_assistant.agent_runtime.plugins import PLUGINS
+from wallet_assistant.agent_runtime.short_results import ShortResults
```

```mermaid
flowchart LR
  tool[read_ticket<br/>13 000 characters] --> guard[Guardrail<br/>removes secrets] --> short[ShortResults<br/>keeps 1 000] --> plugins[Plugins] --> model[Model]
```

`Harness.capabilities()` also builds subagents, so they get the part too, with the settings of the main agent. A part that only the main agent should have goes inside `if main:`.

A row in the documentation, which `tests/unit/test_docs.py` asks for, and new tables:

```diff
# docs/agents.md
 | `tool_retries` | Repeats a tool that only reads when it fails for a technical reason, twice by default ([waits](harness.md#what-is-tried-again)) |
+| `max_result_chars` | Cuts the middle out of longer tool results |
```

```sh
python docs/tables.py
```

## 4. A skill

How to write a good ticket is a procedure for one kind of task, so it does not belong into the prompt of every request. Create the folder `open-tickets` in `src/wallet_assistant/skills` with this `SKILL.md`:

```markdown
---
name: open-tickets
description: Use before opening a ticket. Says what a good ticket contains.
---

# Opening a ticket

1. Call `list_tickets` and look whether the problem is known. If it is, tell the user the id and stop.
2. Ask for what is missing: what happened, since when, and what the user expected. One question at a time.
3. Title: the problem in at most ten words, without blame and without names.
4. Details: facts in the words of the user, then the steps to repeat it.
```

## 5. The definition

```json
{
  "slug": "support",
  "name": "Support desk",
  "config": {
    "system_prompt": "You are the support desk of a company that rents out water pumps. Today is {{ date }}. Solve problems with what the tickets say, and open a ticket when you cannot.",
    "tools": ["list_tickets", "read_ticket", "open_ticket", "ask_user"],
    "skills": ["open-tickets"],
    "subagents": [
      {
        "name": "analyst",
        "description": "Reads one ticket with a long log and says what is unusual. Give it the id of the ticket.",
        "system_prompt": "Read the ticket. Answer with what is unusual in it, in at most five sentences.",
        "tools": ["read_ticket"]
      }
    ],
    "max_result_chars": 1000,
    "max_model_calls": 12,
    "summarize_at_tokens": 60000
  }
}
```

The analyst is there for a reason: it reads the log in a context of its own, and the main agent gets five sentences.

Save it as `support.json`, start `make dev data=data/dev` and create the agent with the key it prints:

```sh
curl localhost:8000/v1/agents -H "X-API-Key: $ADMIN_KEY" -H "Content-Type: application/json" -d @support.json
```

The definition is checked when it is saved: a wrong name of a tool or skill answers 422 and says what exists. To create an agent with every installation instead, put the values of `config` into the setting `agents.seed`, which `wallet-assistant-admin seed` uses for `assistant`.

## 6. Test it

The scripted model calls any tool: `use read_ticket T-1`. So the test covers everything but the judgement of a real model: approval, ledger, your part and the definition.

```python
# tests/integration/test_support.py
from __future__ import annotations

from tests.conftest import Client
from tests.integration.test_api import make_agent

TOOLS = ["list_tickets", "read_ticket", "open_ticket"]


async def test_long_results_are_cut(api: Client, user: str) -> None:
    whole = await make_agent(api, tools=TOOLS)
    short = await make_agent(api, tools=TOOLS, max_result_chars=1000)
    answer = (await api.ask(api.as_(user), "use read_ticket T-1", whole["slug"]))["output"]
    assert len(answer) > 10_000
    answer = (await api.ask(api.as_(user), "use read_ticket T-1", short["slug"]))["output"]
    assert len(answer) < 1100 and "characters left out" in answer and "pressure 399" in answer


async def test_a_ticket_is_opened_once_and_only_after_approval(api: Client, user: str) -> None:
    agent, headers = await make_agent(api, tools=TOOLS), api.as_(user)
    run = await api.ask(headers, "use open_ticket The pump leaks", agent["slug"])
    assert run["status"] == "interrupted"
    assert run["approvals"][0]["args"]["title"] == "The pump leaks"
    assert "The pump leaks" not in (await api.ask(headers, "use list_tickets", agent["slug"]))["output"]
    body = {"decisions": [{"approval_id": run["approvals"][0]["id"], "type": "approve"}], "mode": "wait"}
    done = await api.http.post(f"/v1/runs/{run['id']}/resume", headers=headers, json=body)
    assert "T-2" in done.json()["output"]
    again = await api.http.post(f"/v1/runs/{run['id']}/resume", headers=headers, json=body)
    assert again.status_code == 409
    listed = (await api.ask(headers, "use list_tickets", agent["slug"]))["output"]
    assert listed.count("The pump leaks") == 1
```

```sh
uv run --all-extras pytest tests/integration/test_support.py tests/unit
uv run --all-extras ruff check --fix src tests && uv run --all-extras ruff format src tests
make check
```

`make check` also looks at the layers: had `application/ports/tickets.py` imported the adapter, it would fail.

## 7. Look at it with a real model

Set `llm` in `deploy/config.yaml` to a real model and put its key into `app.env`. `make dev data=data/dev` still knows the agent; choose `support` in the playground. In an installation:

```sh
wallet-assistant-admin dry-run       # `support` with its parts, `open_ticket` with "asks first"
wallet-assistant-admin chat --agent support
```

The steps show what the model got: the prompt with ground rules, the shortened result, the question for approval. [playground-and-chat.md](../playground-and-chat.md) explains them.

Whether the answers are good is a question for evaluations: add cases to `src/wallet_assistant/evals/cases.yaml` and run `wallet-assistant-admin eval src/wallet_assistant/evals/cases.yaml --agent support` after every change of prompt, model or tools.

## Before production

- Replace `MockTickets`: one line in `tools/own/tickets.py`. Pass `key` on as the idempotency key of the ticket system.
- Delete the examples `greeting.py` and `messages.py` in `tools/own/` and `src/wallet_assistant/adapters/demo`, with what names them in tests and in `web/src/lib/tools.ts`.
- Go through [security.md](../security.md) and decide which calls ask.
- Updates of the harness packages can change the order of the parts. The tests above notice when `ShortResults` no longer gets its results.
