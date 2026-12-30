"""What the runtime needs to keep between steps. The classes that do it are in adapters/persistence."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol

from wallet_assistant.adapters.persistence.checkpoints import Checkpoint


class StepStore(Protocol):
    """Steps of a conversation. `scope` is empty for the conversation itself, or the call that started a subagent."""

    async def save(
        self, thread_id: str, run_id: str, messages: list[Any], pending: Any = None, scope: str = ""
    ) -> None: ...
    async def latest(
        self, thread_id: str, scope: str = "", run_id: str | None = None
    ) -> Checkpoint | None: ...
    async def runs(self, thread_id: str) -> list[str]: ...
    async def save_state(self, thread_id: str, state_id: str, state: str) -> None: ...
    async def state(self, thread_id: str, state_id: str) -> str | None: ...
    async def tidy(self, thread_id: str, run_id: str) -> None: ...
    async def delete(self, thread_id: str) -> None: ...
    async def list(
        self, thread_id: str, limit: int, scope: str = "", run_id: str | None = None
    ) -> list[Checkpoint]:
        """Newest first."""
        ...


class FileStore(Protocol):
    """`owner` says whose files they are: `thread/<id>`, `plan/<id>` or the result of `of_user`."""

    @staticmethod
    def of_user(user_id: str) -> str: ...
    async def paths(self, owner: str) -> dict[str, int]:
        """Size of every file by path. An empty folder is a path that ends with a slash."""
        ...

    async def read(self, owner: str, path: str) -> bytes | None: ...
    async def write(self, owner: str, path: str, data: bytes) -> None: ...
    async def delete(self, owner: str, path: str | None = None) -> int:
        """Remove one file or folder, or everything."""
        ...

    async def purge(self, before: datetime) -> int:
        """Files of users that nobody has changed since."""
        ...
