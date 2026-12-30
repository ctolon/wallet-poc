"""What every embedding service has in common about the texts it is sent."""

from __future__ import annotations

from wallet_assistant.config.settings import EmbeddingSettings
from wallet_assistant.domain.pii import redact

FIXED_SIZE = (
    "cohere.embed-english",
    "cohere.embed-multilingual",
    "embed-english",
    "embed-multilingual",
    "amazon.titan-embed-text-v1",
)


def outgoing(s: EmbeddingSettings, texts: list[str], query: bool) -> list[str]:
    before = s.query_prefix if query else s.document_prefix
    return [before + (redact(t) if s.external else t) for t in texts]


def sized(s: EmbeddingSettings, *providers: str) -> bool:
    """Whether the service is asked for vectors of this length. Many models have one length only and refuse the question."""
    if s.send_dimensions is not None:
        return s.send_dimensions
    return s.model.startswith("text-embedding-3") or (
        s.provider in providers and not s.model.startswith(FIXED_SIZE)
    )
