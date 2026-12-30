"""Searches passages by their words, for names, numbers and codes that an embedding does not tell apart."""

from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from wallet_assistant.adapters.persistence.filters import Conditions
from wallet_assistant.adapters.persistence.tables import documents, passages
from wallet_assistant.application.ports import EVERYTHING, Among, SearchHit

COMMON = 20_000  # a word in more passages than this only counts when the question has no rarer one


def _of(query: str, many: str) -> sa.TextClause:
    """Only fixed text and numbered names are in the query; `many` names the value that is a list."""
    return sa.text(query).bindparams(sa.bindparam(many, expanding=True))


def _joined(texts: list[str], places: list[int]) -> str:
    """Neighbours repeat the end of the one before; it is told once."""
    out = texts[0]
    for i, text in enumerate(texts[1:], 1):
        if places[i] != places[i - 1] + 1:
            out += "\n…\n" + text
            continue
        same = next((n for n in range(min(len(out), len(text), 1100), 9, -1) if out.endswith(text[:n])), 0)
        out += text[same:] if same else "\n" + text
    return out


class PassageIndex:
    """PostgreSQL's or SQLite's own full-text index, ranked like BM25: rare words weigh more, long passages less."""

    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._sqlite = engine.dialect.name == "sqlite"

    async def replace(
        self,
        knowledge_base_id: str,
        document_id: str,
        items: Sequence[tuple[str, str]],
        language: str = "simple",
    ) -> None:
        """All passages of a document, as (source, text). Deleting the document deletes them."""
        rows: list[dict[str, Any]] = [
            {
                "knowledge_base_id": knowledge_base_id,
                "document_id": document_id,
                "position": i,
                "source": source,
                "text": text,
            }
            for i, (source, text) in enumerate(items)
        ]
        async with self._engine.begin() as c:
            await c.execute(passages.delete().where(passages.c.document_id == document_id))
            if not await c.scalar(sa.select(documents.c.id).where(documents.c.id == document_id)) or not rows:
                return
            if self._sqlite:  # a trigger fills the index
                await c.execute(passages.insert(), rows)
                return
            words = sa.func.to_tsvector(
                sa.cast(sa.bindparam("language"), sa.Text).op("::")(sa.text("regconfig")),
                sa.bindparam("all_text"),
            )
            await c.execute(
                passages.insert().values(words=words),
                [{**r, "language": language, "all_text": f"{r['source']}\n{r['text']}"} for r in rows],
            )

    async def search(
        self,
        knowledge_base_ids: list[str],
        query: str,
        limit: int,
        language: str = "simple",
        among: Among = EVERYTHING,
    ) -> list[SearchHit]:
        where = Conditions(among, self._sqlite)
        async with self._engine.connect() as c:
            if self._sqlite:
                rows = await self._in_sqlite(c, knowledge_base_ids, query, limit, where)
            else:
                rows = await self._in_postgres(c, knowledge_base_ids, query, limit, language, where)
        return [SearchHit(r.document_id, r.text, r.source, float(r.score)) for r in rows]

    async def documents(self, knowledge_base_ids: list[str], among: Among, most: int) -> list[str] | None:
        where = Conditions(among, self._sqlite)
        if where.none:
            return None
        ids = "SELECT d.id FROM documents AS d WHERE d.knowledge_base_id IN :kbs AND "
        async with self._engine.connect() as c:
            if (
                not among.filter
            ):  # mostly nothing is closed to anybody, and then the vector store needs no list
                closed = _of(f"{ids} NOT ({where.sql}) LIMIT 1", "kbs")
                if (await c.execute(closed, {**where.values, "kbs": knowledge_base_ids})).first() is None:
                    return None
            found = await c.execute(
                _of(f"{ids} {where.sql} LIMIT :most", "kbs"),
                {**where.values, "kbs": knowledge_base_ids, "most": most},
            )
            return list(found.scalars())

    async def visible(self, document_ids: list[str], among: Among) -> dict[str, tuple[str, dict[str, Any]]]:
        if not document_ids:
            return {}
        where = Conditions(among, self._sqlite)
        query = _of(
            f"SELECT d.id, d.knowledge_base_id, d.metadata FROM documents AS d WHERE d.id IN :ids AND {where.sql}",  # noqa: S608
            "ids",
        )
        async with self._engine.connect() as c:
            rows = await c.execute(
                query.columns(metadata=documents.c.metadata.type), {**where.values, "ids": document_ids}
            )
            return {r.id: (r.knowledge_base_id, dict(r.metadata)) for r in rows.mappings()}

    async def around(self, hits: list[SearchHit], neighbours: int) -> list[SearchHit]:
        if not hits or not neighbours:
            return hits
        a, b = passages.alias("a"), passages.alias("b")
        query = (
            sa.select(
                a.c.document_id, a.c.text.label("hit"), a.c.position.label("at"), b.c.position, b.c.text
            )
            .join(
                b,
                sa.and_(
                    b.c.document_id == a.c.document_id,
                    b.c.position.between(a.c.position - neighbours, a.c.position + neighbours),
                ),
            )
            .where(a.c.document_id.in_({h.document_id for h in hits}), a.c.text.in_({h.text for h in hits}))
            .order_by(a.c.position, b.c.position)
        )
        windows = dict[tuple[str, str], tuple[int, dict[int, str]]]()
        async with self._engine.connect() as c:
            for r in await c.execute(query):
                at, window = windows.setdefault((r.document_id, r.hit), (r.at, {}))
                if at == r.at:  # the same text can be in a document twice; the first one counts
                    window[r.position] = r.text
        out, told = list[SearchHit](), dict[str, set[int]]()
        for h in hits:
            at, window = windows.get((h.document_id, h.text), (-1, {}))
            before = told.setdefault(h.document_id, set())
            if at in before:
                continue
            new = {i: t for i, t in window.items() if i not in before}
            before |= set(new)
            out.append(replace(h, text=_joined([new[i] for i in sorted(new)], sorted(new))) if new else h)
        return out

    async def _in_sqlite(
        self, c: AsyncConnection, kbs: list[str], query: str, limit: int, where: Conditions
    ) -> Sequence[Any]:
        words = list(dict.fromkeys(re.findall(r"\w+", query.casefold())))[:50]
        if not words:
            return []
        found = _of(
            "SELECT p.document_id, p.text, p.source, -bm25(passage_words) AS score FROM passage_words JOIN passages p ON p.id = passage_words.rowid "  # noqa: S608
            f"JOIN documents d ON d.id = p.document_id WHERE passage_words MATCH :words AND p.knowledge_base_id IN :kbs AND {where.sql} "
            "ORDER BY bm25(passage_words) LIMIT :limit",
            "kbs",
        )
        return (
            await c.execute(
                found,
                {**where.values, "words": " OR ".join(f'"{w}"' for w in words), "kbs": kbs, "limit": limit},
            )
        ).all()

    async def _in_postgres(
        self, c: AsyncConnection, kbs: list[str], query: str, limit: int, language: str, where: Conditions
    ) -> Sequence[Any]:
        found = await c.execute(
            sa.text(
                """
                WITH wanted AS (
                  SELECT ('''' || replace(replace(w, '\\', '\\\\'), '''', '''''') || '''')::tsquery AS q
                  FROM unnest(tsvector_to_array(to_tsvector(CAST(:language AS text)::regconfig, :query))) AS w LIMIT 50)
                SELECT q::text AS word,
                  (SELECT count(*) FROM (SELECT 1 FROM passages WHERE knowledge_base_id = ANY(:kbs) AND words @@ q LIMIT :common) AS x) AS n,
                  (SELECT coalesce(sum(chunks), 0) FROM documents WHERE knowledge_base_id = ANY(:kbs)) AS total
                FROM wanted
                """
            ),
            {"language": language, "query": query, "kbs": kbs, "common": COMMON},
        )
        words = [(r.word, r.n, max(r.total, r.n)) for r in found if r.n]
        if rare := [w for w in words if w[1] < COMMON and w[1] <= w[2] / 2]:
            words = rare
        elif words:
            words = [min(words, key=lambda w: w[1])]
        if not words:
            return []
        weights = {
            f"w{i}": math.log(1 + (total - n + 0.5) / (n + 0.5)) for i, (_, n, total) in enumerate(words)
        }
        terms = {f"q{i}": word for i, (word, _, _) in enumerate(words)}
        score = " + ".join(
            f"CAST(:w{i} AS float8) * ts_rank(p.words, CAST(:q{i} AS tsquery), 1)" for i in range(len(words))
        )
        ranked = sa.text(  # only numbered names are put into the text, never a value
            f"SELECT p.document_id, p.text, p.source, {score} AS score FROM passages AS p JOIN documents AS d ON d.id = p.document_id "  # noqa: S608
            f"WHERE p.knowledge_base_id = ANY(:kbs) AND p.words @@ CAST(:any AS tsquery) AND {where.sql} ORDER BY score DESC, p.id LIMIT :limit"
        )
        return (
            await c.execute(
                ranked,
                {
                    **where.values,
                    **weights,
                    **terms,
                    "any": " | ".join(terms.values()),
                    "kbs": kbs,
                    "limit": limit,
                },
            )
        ).all()
