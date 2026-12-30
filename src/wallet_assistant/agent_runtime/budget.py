"""Holds a run to the tokens that were set aside for it, see `quota`.

A provider says how many tokens a request had only after its answer. Before that they are estimated from the length of
the text, with the ratio that the earlier requests of the run really had.
"""

from __future__ import annotations

from collections.abc import Iterable
from contextvars import ContextVar

from wallet_assistant.domain.errors import QuotaExceeded
from wallet_assistant.domain.models import Run

BYTES_PER_TOKEN = 3.0  # a careful start: English text has about four


class Budget:
    def __init__(self, limit: int, used: int = 0) -> None:
        self._limit, self._used = limit, used
        self._ratio, self._bytes, self._ahead = BYTES_PER_TOKEN, 0, 0.0
        self.spent = False

    def _refuse(self) -> None:
        self.spent = True
        raise QuotaExceeded("the token limit of this answer is reached")

    def ask(self, texts: Iterable[str]) -> None:
        """Before a request: refuse one that does not fit any more."""
        self._bytes = sum(len(t.encode()) for t in texts)
        self._ahead = self._bytes / self._ratio
        if self._used + self._ahead >= self._limit:
            self._refuse()

    def wrote(self, text: str) -> None:
        """While the answer arrives: end it where the limit is."""
        self._ahead += len(text.encode()) / self._ratio
        if self._used + self._ahead > self._limit:
            self._refuse()

    def done(self, given: int, written: int) -> None:
        """After the answer: what it really was."""
        self._used += given + written or int(self._ahead)
        if given and self._bytes:
            self._ratio = min(BYTES_PER_TOKEN * 2, max(1.0, self._bytes / given))
        self._ahead = 0


current_budget: ContextVar[Budget | None] = ContextVar("current_budget", default=None)


def budget_of(run: Run) -> Budget | None:
    used = run.usage.get("input_tokens", 0) + run.usage.get("output_tokens", 0)
    return Budget(run.token_limit, used) if run.token_limit else None
