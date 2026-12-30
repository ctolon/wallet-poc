from __future__ import annotations

import hashlib
import math
import re

from wallet_assistant.config.settings import EmbeddingSettings


class HashEmbedder:
    """Hashed bag of word stems. Works offline and is repeatable; for development and tests, not for quality."""

    def __init__(self, settings: EmbeddingSettings) -> None:
        self.dimensions = settings.dimensions

    async def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        return [self._one(t) for t in texts]

    def _one(self, text: str) -> list[float]:
        v = [0.0] * self.dimensions
        for word in re.findall(r"\w+", text.lower()):
            digest = hashlib.sha256(word[:6].encode()).digest()
            v[int.from_bytes(digest[:4], "big") % self.dimensions] += 1.0
        norm = math.sqrt(sum(x * x for x in v))
        if not norm:
            v[0] = norm = 1.0
        return [x / norm for x in v]
