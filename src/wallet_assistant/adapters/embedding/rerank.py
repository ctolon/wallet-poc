from __future__ import annotations

import dataclasses

import httpx

from wallet_assistant.application.ports import SearchHit
from wallet_assistant.config.settings import RerankSettings
from wallet_assistant.domain.pii import redact


class HttpReranker:
    """The `/rerank` API that Cohere introduced and vLLM, LiteLLM and Jina share."""

    def __init__(self, settings: RerankSettings) -> None:
        self._s = settings
        key = settings.api_key.get_secret_value() if settings.api_key else None
        self._http = httpx.AsyncClient(
            timeout=settings.timeout, headers={"Authorization": f"Bearer {key}"} if key else {}
        )

    async def rerank(self, query: str, hits: list[SearchHit], limit: int) -> list[SearchHit]:
        if not hits:
            return []
        clean = redact if self._s.external else str
        body = {
            "model": self._s.model,
            "query": clean(query),
            "documents": [clean(h.text) for h in hits],
            "top_n": limit,
        }
        reply = await self._http.post(self._s.url or "", json=body)
        reply.raise_for_status()
        best = sorted(reply.json()["results"], key=lambda r: -r["relevance_score"])[:limit]
        return [dataclasses.replace(hits[r["index"]], score=r["relevance_score"]) for r in best]

    async def close(self) -> None:
        await self._http.aclose()
