# Add a tool

One file in `src/wallet_assistant/agent_runtime/tools/own/` with a function `register(tools, box)`. It is found by itself; nothing else has to be changed.

`box` lends the tool what it may need: `box.settings`, `box.actions` (the ledger), `box.uow` (the database) and `box.closing(resource)`, which closes a client when the application ends.

```mermaid
flowchart LR
  q{Does it change<br/>something?} -- no --> reads[tools.add]
  q -- yes --> writes["tools.add(writes=True)<br/>and box.actions.run"]
  reads & writes --> file[A file in tools/own/] --> found[Found at the start] --> name[Name it in tools<br/>of an agent]
```

## A tool that reads

```python
# src/wallet_assistant/agent_runtime/tools/own/weather.py
"""The weather at a place."""

from __future__ import annotations

import httpx

from wallet_assistant.agent_runtime.tools.base import Registry, Toolbox, to_json
from wallet_assistant.domain.errors import NotFound


def register(tools: Registry, box: Toolbox) -> None:
    @tools.add()
    async def weather(city: str) -> str:
        """The weather in a city right now. Give the city in English."""
        async with httpx.AsyncClient(timeout=10) as http:
            reply = await http.get("https://geocoding-api.open-meteo.com/v1/search", params={"name": city, "count": 1})
            places = reply.raise_for_status().json().get("results")
            if not places:
                raise NotFound(f"no city is called {city}")
            at = {"latitude": places[0]["latitude"], "longitude": places[0]["longitude"], "current": "temperature_2m"}
            now = (await http.get("https://api.open-meteo.com/v1/forecast", params=at)).raise_for_status().json()
        return to_json({"city": places[0]["name"], "celsius": now["current"]["temperature_2m"]})
```

- The docstring and the names and types of the arguments are all the model knows. Write the docstring for somebody who has never seen your system.
- Raise an error of `domain/errors.py` for what can be expected. The model reads it and can explain it or try something else.
- When a service cannot be reached or takes too long, a tool that reads is tried again (`tool_retries`), and then the model is told. Any other exception ends the run, also the one of `raise_for_status()`: catch it when the model should go on without the answer.
- Return text, best as JSON, and only what the model needs: every character counts as a token in each following step.

## A tool for the user's data

The user comes from the run, never from an argument, because a model can be talked into another name. A first parameter of the type `Context` is filled in and not shown to the model:

```python
from wallet_assistant.agent_runtime.tools.base import Context

    @tools.add()
    async def my_orders(ctx: Context) -> str:
        """The orders of the user."""
        run = ctx.deps.run  # user_id, groups, run_id, thread_id, client_headers
        return to_json(await orders.of(run.user_id))
```

If the other system wants the user's own token, name the header in `agents.forward_headers` and read it from `client_headers`, see [security.md](../security.md#headers-of-the-client).

## A tool that changes something

Two things are different: `writes=True`, so the user is asked, and `box.actions.run`, so it happens once.

```python
# src/wallet_assistant/agent_runtime/tools/own/orders.py
"""Cancels orders."""

from __future__ import annotations

from typing import Any

from wallet_assistant.agent_runtime.tools.base import Context, Registry, Toolbox, to_json
from wallet_assistant.domain.errors import ActionFailed


class Orders:
    """Stands for your system. It remembers the key of every call, so it can tell a repetition from a new one."""

    def __init__(self) -> None:
        self._done: dict[str, dict[str, Any]] = {}

    async def cancel(self, user_id: str, order_id: str, reason: str, key: str) -> dict[str, Any]:
        if not order_id.startswith("A-"):
            raise ActionFailed("there is no such order")
        return self._done.setdefault(key, {"reference": f"CANCELLED-{order_id}"})

    async def find(self, user_id: str, key: str) -> dict[str, Any] | None:
        return self._done.get(key)


def register(tools: Registry, box: Toolbox) -> None:
    orders = Orders()

    @tools.add(writes=True)
    async def cancel_order(ctx: Context, order_id: str, reason: str) -> str:
        """Cancel an order. The user confirms on their own screen, so do not ask for confirmation in chat."""
        run = ctx.deps.run
        args = {"order_id": order_id, "reason": reason}
        result = await box.actions.run(
            run, ctx.tool_call_id or "", "cancel_order", args,
            lambda key: orders.cancel(run.user_id, order_id, reason, key),
        )  # fmt: skip
        return to_json(result)

    box.actions.lookup("cancel_order", orders.find)
```

- **Every value that matters is an argument.** The user approves exactly the arguments, and the approval is tied to their hash.
- **Pass `key` on** as the idempotency key of the other system. If it has none, store the key with the record you create.
- **`ActionFailed`** says that the other system refused and nothing happened. Any other exception counts as "outcome unknown", and the call is not repeated.
- **`lookup`** finds the result of a call whose answer got lost. Without it, such a call stays open until somebody runs `wallet-assistant-admin settle`.
- **`target`** in `@tools.add(writes=True, target=("to",))` names the arguments that say whom or what the call is aimed at. While the result of a call is not known, no other one with the same target is sent. Never name an amount or a text there: the model may write them differently the second time. If a user can name the same thing in two ways, give a function that finds its lasting id: `target=lambda ctx, args: find_account(args["to"])`. Without `target` the whole tool waits.
- **`operation`** joins tools that do the same in different ways, such as `operation="payment"`, so that one waits for the other.

For a system of some size, put the client into `adapters/` behind a `Protocol` of its own, as `Messenger` and `adapters/demo/messenger.py` do. The tool then stays short, and a test can pass something else.

## Give it to an agent

Name it in the definition, `"tools": ["weather", "cancel_order"]`, in the admin console or with `PATCH /v1/agents/{id}`. Then:

```sh
wallet-assistant-admin dry-run      # the tool is in the list, with "reads" or "asks first"
make dev                      # and try it
```

The scripted model calls any tool by name, so no account is needed: write `use cancel_order A-17`. It passes the rest of the line to every text argument.

For users of the web application, add a name and labels in `web/src/lib/tools.ts`.

## Test it

```python
# tests/integration/test_orders.py
from __future__ import annotations

from tests.conftest import Client
from tests.integration.test_api import make_agent


async def test_an_order_is_cancelled_after_approval(api: Client, user: str) -> None:
    agent, headers = await make_agent(api, tools=["cancel_order"]), api.as_(user)
    run = await api.ask(headers, "use cancel_order A-17", agent["slug"])
    assert run["status"] == "interrupted"
    decision = {"approval_id": run["approvals"][0]["id"], "type": "approve"}
    body = {"decisions": [decision], "mode": "wait"}
    done = await api.http.post(f"/v1/runs/{run['id']}/resume", headers=headers, json=body)
    assert "CANCELLED-A-17" in done.json()["output"]
```

```sh
uv run --all-extras pytest tests/integration/test_orders.py
```
