"""Names, addresses and what else a model recognises: a client for the analyzer of Presidio."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from hashlib import sha256

import httpx

from wallet_assistant.config.settings import NamesSettings
from wallet_assistant.domain.errors import Unavailable

log = logging.getLogger(__name__)
OVERLAP = 200
REMEMBERED = 5000  # every step sends the whole conversation again, so most texts have been looked at before


class NameFinder:
    def __init__(self, settings: NamesSettings, http: httpx.AsyncClient) -> None:
        self._s, self._http = settings, http
        self._known: OrderedDict[bytes, list[tuple[str, str]]] = OrderedDict()
        self._free = asyncio.Semaphore(8)

    async def __call__(self, text: str) -> list[tuple[str, str]]:
        key = sha256(text.encode()).digest()
        if key not in self._known:
            try:
                size = self._s.max_chars
                parts = [text[i : i + size] for i in range(0, max(len(text) - OVERLAP, 1), size - OVERLAP)]
                self._known[key] = [
                    x for found in await asyncio.gather(*(self._ask(p) for p in parts)) for x in found
                ]
            except (httpx.HTTPError, ValueError, LookupError, TypeError) as e:
                log.warning("names could not be looked for", extra={"reason": type(e).__name__})
                if self._s.when_it_fails == "refuse":
                    raise Unavailable(
                        "personal data could not be looked for, so nothing was sent to the model"
                    ) from None
                return []
            if len(self._known) > REMEMBERED:
                self._known.popitem(last=False)
        return self._known[key]

    async def _ask(self, text: str) -> list[tuple[str, str]]:
        s = self._s
        body = {
            "text": text,
            "language": s.language,
            "score_threshold": s.min_score,
            **({"entities": s.entities} if s.entities else {}),
        }
        async with self._free:
            reply = await self._http.post(f"{s.url.rstrip('/')}/analyze", json=body, timeout=s.timeout)
        reply.raise_for_status()
        # Presidio counts characters as Python does. One letter is a mistake of the model, and would be masked everywhere.
        found = [(x["entity_type"], text[x["start"] : x["end"]].strip()) for x in reply.json()]
        return [(kind, value) for kind, value in found if len(value) > 1 and value not in s.ignore]
