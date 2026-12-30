"""A mock of an external system, so the approval flow can be tried without one. Replace it with a real adapter."""

from __future__ import annotations

from typing import Any

from wallet_assistant.domain.errors import ActionFailed


class MockMessenger:
    def __init__(self) -> None:
        self.sent: dict[tuple[str, str], dict[str, Any]] = {}

    async def send(self, user_id: str, to: str, text: str, idempotency_key: str) -> dict[str, Any]:
        if not text.strip():
            raise ActionFailed("the message is empty")
        # The same key gets the same answer: that is what makes a retry safe.
        return self.sent.setdefault(
            (user_id, idempotency_key),
            {"reference": f"MSG{len(self.sent) + 1:06}", "status": "sent", "to": to},
        )

    async def find(self, user_id: str, idempotency_key: str) -> dict[str, Any] | None:
        return self.sent.get((user_id, idempotency_key))
