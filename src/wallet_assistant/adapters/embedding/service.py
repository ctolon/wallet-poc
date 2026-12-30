"""Embedding services. OpenAI's API also covers vLLM, LiteLLM and Ollama."""

from __future__ import annotations

from typing import Any

import httpx
from pydantic_ai import Embedder
from pydantic_ai.embeddings import EmbeddingModel
from pydantic_ai.embeddings import EmbeddingSettings as Options

from wallet_assistant.adapters.embedding.texts import outgoing, sized
from wallet_assistant.adapters.extras import needs
from wallet_assistant.config.settings import EmbeddingSettings

EXTRAS = {"google_genai": "google", "bedrock": "bedrock", "cohere": "cohere"}


class ServiceEmbedder:
    def __init__(self, settings: EmbeddingSettings) -> None:
        self._s, self.dimensions = settings, settings.dimensions
        length = (
            Options(dimensions=settings.dimensions)
            if sized(settings, "google_genai", "bedrock", "cohere")
            else None
        )
        with needs(f"the {settings.provider} embedding", EXTRAS.get(settings.provider)):
            self._client = Embedder(_model(settings), settings=length)

    async def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        out: list[list[float]] = []
        given, ask = (
            outgoing(self._s, texts, query),
            self._client.embed_query if query else self._client.embed_documents,
        )
        for i in range(0, len(given), self._s.batch):  # services limit how many texts one request may have
            result = await ask(given[i : i + self._s.batch])
            out += [list(e) for e in result.embeddings]
        return out


def _model(s: EmbeddingSettings) -> EmbeddingModel:
    key = s.api_key.get_secret_value() if s.api_key else None
    if s.provider == "google_genai":
        from pydantic_ai.embeddings.google import GoogleEmbeddingModel
        from pydantic_ai.providers.google import GoogleProvider

        return GoogleEmbeddingModel(s.model, provider=GoogleProvider(api_key=key or ""))
    if s.provider == "bedrock":
        from pydantic_ai.embeddings.bedrock import BedrockEmbeddingModel
        from pydantic_ai.providers.bedrock import BedrockProvider

        return BedrockEmbeddingModel(s.model, provider=BedrockProvider(region_name=s.region or "us-east-1"))
    if s.provider == "cohere":
        from pydantic_ai.embeddings.cohere import CohereEmbeddingModel
        from pydantic_ai.providers.cohere import CohereProvider

        return CohereEmbeddingModel(s.model, provider=CohereProvider(api_key=key))
    from openai import AsyncAzureOpenAI, AsyncOpenAI
    from pydantic_ai.embeddings.openai import OpenAIEmbeddingModel
    from pydantic_ai.providers.openai import OpenAIProvider

    client: Any
    if s.provider == "azure_openai":
        client = AsyncAzureOpenAI(
            azure_endpoint=s.base_url or "", api_key=key, api_version=s.api_version or "2024-10-21"
        )
    else:
        local = "http://localhost:11434/v1" if s.provider == "ollama" else "https://api.openai.com/v1"
        address = (s.base_url or local).rstrip("/")
        if s.provider == "ollama" and not address.endswith("/v1"):
            address += "/v1"
        client = AsyncOpenAI(base_url=address, api_key=key or "not-needed")
    return OpenAIEmbeddingModel(s.model, provider=OpenAIProvider(openai_client=client))


class VoyageEmbedder:
    """Voyage AI over HTTP: its client library does not support every Python version yet."""

    def __init__(self, settings: EmbeddingSettings) -> None:
        self._s, self.dimensions = settings, settings.dimensions
        key = settings.api_key.get_secret_value() if settings.api_key else ""
        address = settings.base_url or "https://api.voyageai.com/v1"
        self._http = httpx.AsyncClient(
            base_url=address, headers={"Authorization": f"Bearer {key}".strip()}, timeout=60
        )

    async def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        out, given = list[list[float]](), outgoing(self._s, texts, query)
        for i in range(0, len(given), self._s.batch):
            body = {
                "input": given[i : i + self._s.batch],
                "model": self._s.model,
                "input_type": "query" if query else "document",
            }
            if sized(self._s, "voyageai"):
                body["output_dimension"] = self.dimensions
            found = (await self._http.post("embeddings", json=body)).raise_for_status().json()["data"]
            out += [x["embedding"] for x in sorted(found, key=lambda x: x["index"])]
        return out
