"""Measures how well documents are found, without a model: does the search return what it should, and how far up?

Reads the real database and vector store and changes nothing. Several ways to search can be compared in one go.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

from wallet_assistant.application.knowledge import KnowledgeService, check_filter
from wallet_assistant.application.ports import SearchHit, UowFactory
from wallet_assistant.config.settings import SearchChoice
from wallet_assistant.domain.errors import ValidationFailed


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    question: str = Field(min_length=1)
    document: str | None = None  # the name of the file that has the answer
    contains: str | None = None  # a text the passage has to have
    filter: dict[str, Any] = {}

    @model_validator(mode="after")
    def _expects(self) -> Question:
        if not (self.document or self.contains):
            raise ValueError("a question needs `document`, `contains` or both")
        check_filter(self.filter)
        return self

    def place(self, hits: list[SearchHit], names: Mapping[str, str]) -> int:
        """Of the first fitting passage, from 1; 0 when there is none."""
        for place, h in enumerate(hits, 1):
            if (
                self.document in (None, names.get(h.document_id))
                and (self.contains or "").casefold() in h.text.casefold()
            ):
                return place
        return 0


class Questions(BaseModel):
    model_config = ConfigDict(extra="forbid")
    knowledge_bases: list[str] = Field(min_length=1)  # names or ids
    passages: int = Field(default=5, ge=1, le=50)
    ways: dict[str, SearchChoice] = {}  # name -> what is different from the settings
    questions: list[Question] = Field(min_length=1)


async def evaluate_search(
    uow: UowFactory, knowledge: KnowledgeService, path: Path, at_least: float, report: Path | None
) -> bool:
    """True when every way finds at least this share of the answers."""
    asked = Questions.model_validate(
        yaml.safe_load(await asyncio.to_thread(path.read_text, encoding="utf-8"))
    )
    async with uow() as u:
        kbs = [
            *await u.knowledge_bases.find(limit=1000, id=asked.knowledge_bases),
            *await u.knowledge_bases.find(limit=1000, name=asked.knowledge_bases),
        ]
    ids = list(dict.fromkeys(kb.id for kb in kbs))
    if missing := set(asked.knowledge_bases) - {x for kb in kbs for x in (kb.id, kb.name)}:
        raise ValidationFailed(f"there is no knowledge base {', '.join(sorted(missing))}")
    results = dict[str, Any]()
    print(f"{'':20} found@1  found@{asked.passages:<2}   MRR   ms")
    for name, way in {"settings": SearchChoice(), **asked.ways}.items():
        places, took = list[int](), 0.0
        for q in asked.questions:
            began = time.perf_counter()
            hits = await knowledge.search(
                ids, q.question, asked.passages, choice=way.model_dump(exclude_none=True), filters=[q.filter]
            )
            took += time.perf_counter() - began
            async with uow() as u:
                found = (
                    await u.documents.find(limit=len(hits) or 1, id=[h.document_id for h in hits])
                    if hits
                    else []
                )
            places.append(q.place(hits, {d.id: d.filename for d in found}))
        n = len(places)
        results[name] = {
            "found_first": places.count(1) / n,
            "found": sum(p > 0 for p in places) / n,
            "mrr": sum(1 / p for p in places if p) / n,
            "ms": round(took / n * 1000),
            "places": {q.question: p for q, p in zip(asked.questions, places, strict=True)},
        }
        r = results[name]
        print(f"{name:20} {r['found_first']:7.0%}  {r['found']:7.0%}  {r['mrr']:5.2f} {r['ms']:4}")
        for q, p in zip(asked.questions, places, strict=True):
            if not p:
                print(f"  not found: {q.question}")
    if report:
        await asyncio.to_thread(
            report.write_text, json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8"
        )
    return all(r["found"] >= at_least for r in results.values())
