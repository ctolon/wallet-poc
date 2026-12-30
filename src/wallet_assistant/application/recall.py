"""Finds earlier conversations of a user again. Messages are encrypted in the database, so the search runs here, over the newest."""

from __future__ import annotations

import math
import re
from collections import Counter
from typing import Any

from wallet_assistant.application.ports import UowFactory
from wallet_assistant.domain.models import Run, RunStatus

STEM = 6  # endings do not matter: "refund" also finds "refunds"
EXTRACT = 400


def _words(text: str) -> list[str]:
    return [w[:STEM] for w in re.findall(r"\w{2,}", text.casefold())]


def _said(run: Run) -> str:
    return "\n".join(str(m["content"]) for m in run.input if m["role"] == "user")


def _extract(text: str, wanted: set[str]) -> str:
    """The part of a text around the first word that was asked for."""
    at = next((m.start() for m in re.finditer(r"\w{2,}", text) if m[0].casefold()[:STEM] in wanted), 0)
    start = max(0, at - EXTRACT // 4)
    return (
        ("..." if start else "")
        + text[start : start + EXTRACT]
        + ("..." if start + EXTRACT < len(text) else "")
    )


class RecallService:
    def __init__(self, uow: UowFactory, newest: int) -> None:
        self._uow, self._newest = uow, newest

    async def search(self, user_id: str, query: str, besides: str, limit: int = 5) -> list[dict[str, Any]]:
        """The best matching exchanges outside of the conversation `besides`, ranked with BM25; the newest without a query."""
        async with self._uow() as uow:
            found = await uow.runs.find(
                limit=self._newest, user_id=user_id, status=RunStatus.SUCCEEDED, ephemeral=False
            )
        runs = [r for r in found if r.thread_id != besides]
        words = [_words(f"{_said(r)}\n{r.output or ''}") for r in runs]
        wanted, average = set(_words(query)), sum(map(len, words)) / (len(words) or 1) or 1
        rare = {
            w: math.log(1 + (len(runs) - n + 0.5) / (n + 0.5))
            for w in wanted
            if (n := sum(w in ws for ws in words))
        }

        def score(ws: list[str]) -> float:
            count = Counter(ws)
            return sum(
                r * count[w] * 2.2 / (count[w] + 1.2 * (0.25 + 0.75 * len(ws) / average))
                for w, r in rare.items()
            )

        ranked = sorted(((score(ws), n) for n, ws in enumerate(words)), key=lambda x: (-x[0], x[1]))
        return [
            {
                "conversation_id": runs[n].thread_id,
                "date": runs[n].created_at.date().isoformat(),
                "user": _extract(_said(runs[n]), wanted),
                "assistant": _extract(runs[n].output or "", wanted),
            }
            for points, n in ranked[:limit]
            if points > 0 or not wanted
        ]

    async def read(self, user_id: str, thread_id: str, most: int = 12_000) -> list[dict[str, Any]]:
        """The exchanges of one conversation, oldest first; the newest are kept when it is long."""
        async with self._uow() as uow:
            runs = await uow.runs.find(
                limit=50, user_id=user_id, thread_id=thread_id, status=RunStatus.SUCCEEDED, ephemeral=False
            )
        out: list[dict[str, Any]] = []
        for r in runs:
            said, answer = _said(r)[:4000], (r.output or "")[:4000]
            most -= len(said) + len(answer)
            if most < 0 and out:
                break
            out.insert(0, {"date": r.created_at.date().isoformat(), "user": said, "assistant": answer})
        return out
