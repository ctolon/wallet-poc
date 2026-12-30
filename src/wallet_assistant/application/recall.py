"""Finds earlier conversations of a user again: by words, by date and, with features.semantic_recall, by meaning.

Messages are encrypted in the database, so the search runs here, over the newest. The vectors are encrypted as well and
belong to the run: they disappear with the conversation.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from array import array
from base64 import b64decode, b64encode
from collections import Counter
from collections.abc import Awaitable, Callable
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from wallet_assistant.application.ports import UowFactory
from wallet_assistant.config.settings import AgentSettings
from wallet_assistant.domain.errors import Conflict
from wallet_assistant.domain.models import Run, RunStatus, RunVector

log = logging.getLogger(__name__)

STEM = 6  # endings do not matter: "refund" also finds "refunds"
BATCH = 32
RANKS = 60  # the usual constant for joining two rankings: the higher, the less the first places count

Embed = Callable[[list[str], bool], Awaitable[list[list[float]]]]
"""Texts, and whether they are questions."""


def _words(text: str) -> list[str]:
    return [w[:STEM] for w in re.findall(r"\w{2,}", text.casefold())]


def _said(run: Run) -> str:
    return "\n".join(str(m["content"]) for m in run.input if m["role"] == "user")


def _extract(text: str, wanted: set[str], size: int) -> str:
    """The part of a text around the first word that was asked for."""
    at = next((m.start() for m in re.finditer(r"\w{2,}", text) if m[0].casefold()[:STEM] in wanted), 0)
    start = max(0, at - size // 4)
    return ("..." if start else "") + text[start : start + size] + ("..." if start + size < len(text) else "")


def _unit(vector: list[float]) -> array[float]:
    length = math.sqrt(math.sumprod(vector, vector)) or 1.0
    return array("f", (x / length for x in vector))


def _finished(user_id: str, thread_id: str) -> dict[str, Any]:
    return {"user_id": user_id, "thread_id": thread_id, "status": RunStatus.SUCCEEDED, "ephemeral": False}


def _by_words(runs: list[Run], wanted: set[str]) -> list[int]:
    """Places in `runs`, best match first, ranked with BM25."""
    words = [_words(f"{_said(r)}\n{r.output or ''}") for r in runs]
    average = sum(map(len, words)) / (len(words) or 1) or 1
    rare = {
        w: math.log(1 + (len(runs) - n + 0.5) / (n + 0.5))
        for w in wanted
        if (n := sum(w in ws for ws in words))
    }

    def score(ws: list[str]) -> float:
        count = Counter(ws)
        return sum(
            r * count[w] * 2.2 / (count[w] + 1.2 * (0.25 + 0.75 * len(ws) / average)) for w, r in rare.items()
        )

    return [
        n
        for points, n in sorted(((score(ws), n) for n, ws in enumerate(words)), key=lambda x: (-x[0], x[1]))
        if points > 0
    ]


class RecallService:
    def __init__(
        self,
        uow: UowFactory,
        settings: AgentSettings,
        embed: Embed | None = None,
        model: str = "",
        min_score: float = 0.0,
        embedded: int = 4000,
        patience: float = 5,
    ) -> None:
        self._uow, self._s, self._zone = uow, settings, ZoneInfo(settings.timezone)
        self._embed, self._model, self._min_score = embed, model, min_score
        self._embedded, self._patience = embedded, patience

    async def search(
        self, user_id: str, query: str, besides: str, after: date | None = None, before: date | None = None
    ) -> list[dict[str, Any]]:
        """The best matching exchanges outside of the conversation `besides`; the newest without a query. Both days are included.

        `number` is the place of an exchange in its conversation, where `read` can begin.
        """
        when: dict[str, Any] = {}
        if after:
            when["created_at__gte"] = self._midnight(after)
        if before and before < date.max:
            when["created_at__lt"] = self._midnight(before + timedelta(days=1))
        async with self._uow() as uow:
            found = await uow.runs.find(
                limit=self._s.recall_runs,
                user_id=user_id,
                status=RunStatus.SUCCEEDED,
                ephemeral=False,
                **when,
            )
        runs, wanted = [r for r in found if r.thread_id != besides], set(_words(query))
        if not query.strip():
            best = list(range(len(runs)))
        else:
            points = Counter[int]()
            for ranking in (_by_words(runs, wanted), await self._by_meaning(user_id, runs, query)):
                for place, n in enumerate(ranking):
                    points[n] += 1 / (RANKS + place)  # type: ignore[assignment]  # a Counter also counts fractions
            best = sorted(points, key=lambda n: (-points[n], n))
        best = best[: self._s.recall_results]
        async with self._uow() as uow:
            earlier = [
                await uow.runs.count(
                    **_finished(user_id, runs[n].thread_id), created_at__lt=runs[n].created_at
                )
                for n in best
            ]
        return [
            {
                "conversation_id": runs[n].thread_id,
                "number": before_it + 1,
                "date": self._day(runs[n].created_at),
                "user": _extract(_said(runs[n]), wanted, self._s.recall_extract),
                "assistant": _extract(runs[n].output or "", wanted, self._s.recall_extract),
            }
            for n, before_it in zip(best, earlier, strict=True)
        ]

    async def _by_meaning(self, user_id: str, runs: list[Run], query: str) -> list[int]:
        if not self._embed or not runs:
            return []
        try:
            async with asyncio.timeout(self._patience):
                asked = _unit((await self._embed([query[: self._embedded]], True))[0])
        except Exception as e:  # whatever the client of the service raises: words still find something
            log.warning("the search by meaning was left out: %s", type(e).__name__)
            return []
        places = {r.id: n for n, r in enumerate(runs)}
        async with self._uow() as uow:
            kept = await uow.run_vectors.find(
                limit=len(runs), user_id=user_id, model=self._model, run_id=list(places)
            )
        scores = []
        for v in kept:
            vector = array("f", b64decode(v.vector))
            if len(vector) == len(asked) and (score := math.sumprod(vector, asked)) >= self._min_score:
                scores.append((-score, places[v.run_id]))
        return [n for _, n in sorted(scores)]

    async def index(self) -> int:
        """Embeds finished answers that have no vector of the current model yet, newest first. Also catches up on old conversations."""
        done = 0
        while self._embed:
            async with self._uow() as uow:
                runs = await uow.runs_without_vector(self._model, BATCH)
            if not runs:
                break
            texts = [f"{_said(r)[: self._embedded]}\n\n{(r.output or '')[: self._embedded]}" for r in runs]
            vectors = await self._embed(texts, False)
            for run, vector in zip(runs, vectors, strict=True):
                async with self._uow() as uow:
                    try:
                        await uow.run_vectors.delete(run_id=run.id)
                        await uow.run_vectors.add(
                            RunVector(
                                run.id, run.user_id, self._model, b64encode(_unit(vector).tobytes()).decode()
                            )
                        )
                        await uow.commit()
                        done += 1
                    except Conflict:
                        continue  # deleted meanwhile, or another worker was faster
        return done

    async def read(
        self,
        user_id: str,
        thread_id: str,
        start: int | None = None,
        day: date | None = None,
        most: int | None = None,
    ) -> dict[str, Any]:
        """Exchanges of one conversation, oldest first and numbered from 1.

        It begins at `start` (-1 is the last one) or at the first of `day`. With neither come the newest that fit.
        """
        which, most = (
            _finished(user_id, thread_id),
            min(most or self._s.recall_messages, self._s.recall_messages),
        )
        async with self._uow() as uow:
            total = await uow.runs.count(**which)
            if day:
                start = 1 + await uow.runs.count(**which, created_at__lt=self._midnight(day))
            first = max(1, total + 1 + start if start < 0 else start) if start is not None else None
            runs = await uow.runs.find(
                limit=most, offset=first - 1 if first else 0, ascending=first is not None, **which
            )
        left, longest, out = self._s.recall_characters, self._s.recall_characters // 3, list[dict[str, Any]]()
        for n, r in enumerate(runs):
            said, answer = _said(r)[:longest], (r.output or "")[:longest]
            left -= len(said) + len(answer)
            if left < 0 and out:
                break
            out.append(
                {
                    "number": first + n if first else total - n,
                    "date": self._day(r.created_at),
                    "user": said,
                    "assistant": answer,
                }
            )
        return (
            {"conversation_id": thread_id, "exchanges": total, "read": out if first else out[::-1]}
            if out
            else {}
        )

    def _midnight(self, day: date) -> datetime:
        return datetime.combine(day, time(), self._zone)

    def _day(self, moment: datetime) -> str:
        return moment.astimezone(self._zone).date().isoformat()
