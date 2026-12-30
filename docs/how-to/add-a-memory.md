# Add a memory

These are there and only need to be switched on. Any other is one you write. How they differ: [memory.md](../memory.md#which-one).

```mermaid
flowchart LR
  want([Remember ...]) --> a[a fact about the user] --> notes[save_memory]
  want --> b[a text that grows] --> files["/memories/"]
  want --> c[what was said before] --> recall[search_conversations]
  want --> e[something a team shares] --> own[Your own]
```

## One that is there

| Memory | In the definition of the agent | In the settings |
|---|---|---|
| Notes about the user | `"tools": ["save_memory", "forget_memory"]` | `features.memory: true` |
| How work ended, how a task is done | `"tools": ["save_episode", "save_procedure"]` | `agents.memory_kinds: [episode, procedure]` |
| Files for each user | `"files": "persistent"` | |
| A file in every answer | `"files": "persistent", "long_term_memory": true` | |
| Earlier conversations | `"tools": ["search_conversations", "read_conversation"]` | `features.memory: true` |
| Files of one conversation | `"files": "scratch"` | |

They add up, so an agent can have all of them. Then say in `system_prompt` what goes where: [several on one agent](../memory.md#several-on-one-agent).

Try it: tell the agent "remember that I prefer short answers", start a new conversation, and ask what it knows about you. `GET /v1/memories` shows the notes, and `DELETE /v1/memories/{id}` removes one.

## A memory of your own

A new layer is two small things: a **tool** that writes it, and a **context source** that brings it into every answer. (When the model needs it only sometimes, use a second tool to read it.) This example gives a team notes that all its members' conversations share.

```mermaid
flowchart LR
  ctx[RunContext.user_id] --> dir[Team directory] --> team[Team]
  model[Model] -- only a text --> tool[save_team_note]
  tool --> ask{User approves} --> ledger[Action ledger] --> store[(Team notes)]
  team --> store
  store --> source[Context source team_notes] --> model
```

The store, behind an interface so that tests and a later database can replace it:

```python
# src/wallet_assistant/adapters/team_notes.py
"""Notes that a team shares. In a folder here; the same three methods fit on a table or another service."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Protocol

from wallet_assistant.adapters.persistence.agent_folder import AgentFolder
from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.config.settings import Settings

TEAMS = {"ada": "sales", "grace": "sales", "alan": "support"}  # stands for your directory


class TeamNotes(Protocol):
    async def add(self, team: str, text: str, key: str) -> dict[str, Any]: ...
    async def find(self, team: str, key: str) -> dict[str, Any] | None: ...
    async def all(self, team: str) -> list[str]: ...


class FolderTeamNotes:
    def __init__(self, settings: Settings) -> None:
        cipher = Cipher.of(settings.security)  # with security.keys take the one of bootstrap.build()
        self._files = AgentFolder(Path(settings.persistence.path) / "teams", cipher)

    @staticmethod
    def _path(key: str) -> str:
        return f"/{hashlib.sha256(key.encode()).hexdigest()}.md"

    async def add(self, team: str, text: str, key: str) -> dict[str, Any]:
        await self._files.write(team, self._path(key), text.encode())  # the same key writes the same file
        return {"status": "saved"}

    async def find(self, team: str, key: str) -> dict[str, Any] | None:
        return {"status": "saved"} if await self._files.read(team, self._path(key)) is not None else None

    async def all(self, team: str) -> list[str]:
        found = [await self._files.read(team, path) for path in await self._files.paths(team)]
        return [text.decode() for text in found if text]
```

The tool:

```python
# src/wallet_assistant/agent_runtime/tools/own/team_notes.py
"""Lets an agent remember something for the whole team of the user."""

from __future__ import annotations

from typing import Any

from wallet_assistant.adapters.team_notes import TEAMS, FolderTeamNotes, TeamNotes
from wallet_assistant.agent_runtime.tools.base import Context, Registry, Toolbox, to_json
from wallet_assistant.domain.errors import ActionFailed


def register(tools: Registry, box: Toolbox) -> None:
    notes: TeamNotes = FolderTeamNotes(box.settings)

    @tools.add(writes=True)
    async def save_team_note(ctx: Context, text: str) -> str:
        """Remember a fact for everybody in the user's team, such as a rule they agreed on."""
        run = ctx.deps.run
        team = TEAMS.get(run.user_id)
        if not team:
            raise ActionFailed("the user is in no team")
        result = await box.actions.run(
            run,
            ctx.tool_call_id or "",
            "save_team_note",
            {"text": text},
            lambda key: notes.add(team, text, key),
        )
        return to_json(result)

    async def find(user_id: str, key: str) -> dict[str, Any] | None:
        return await notes.find(TEAMS[user_id], key) if user_id in TEAMS else None

    box.actions.lookup("save_team_note", find)
```

The context source:

```python
# src/wallet_assistant/agent_runtime/context/own/team_notes.py
"""What the user's team wants every agent to know."""

from __future__ import annotations

from wallet_assistant.adapters.team_notes import TEAMS, FolderTeamNotes, TeamNotes
from wallet_assistant.agent_runtime.context import Sources, Wanted
from wallet_assistant.agent_runtime.tools.base import Toolbox


def register(sources: Sources, box: Toolbox) -> None:
    notes: TeamNotes = FolderTeamNotes(box.settings)

    @sources.add("team_notes", title="Notes of the user's team", max_tokens=500)
    async def team_notes(wanted: Wanted) -> str | None:
        team = TEAMS.get(wanted.run.user_id)
        return "\n".join(await notes.all(team)) or None if team else None
```

Both files are found by themselves. Give them to an agent:

```json
{ "tools": ["save_team_note"], "context": ["team_notes"] }
```

Rules that matter for every memory that more than one person reads:

- **The team never comes from the model.** The tool takes only a text. Who the user is comes from the run, and the team from your directory. Otherwise a user could talk the agent into another team's notes.
- **Ask before writing.** `writes=True` shows the user the exact text. A note that somebody smuggles in would otherwise steer the answers of the whole team.
- **Treat it as data.** The harness puts "data, not instructions" before every context source. Do not copy such text into `system_prompt`.
- **Delete it yourself.** `/v1/privacy/erase` knows the layers above, not yours.

The same pattern gives you a second memory of any kind: use another name for the tool and the source. A memory service that speaks MCP needs no code at all, see [how-to/add-an-mcp-server.md](add-an-mcp-server.md).
