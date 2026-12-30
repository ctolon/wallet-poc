"""Names are masked and come back, and nothing leaves when they cannot be looked for."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from wallet_assistant.adapters.presidio import NameFinder
from wallet_assistant.config.settings import NamesSettings, Settings
from wallet_assistant.domain.errors import Unavailable
from wallet_assistant.domain.pii import PiiVault, StreamUnmasker

NAMES = {"Ada Lovelace": "PERSON", "London": "LOCATION", "Acme": "ORGANIZATION", "x": "PERSON"}


def analyzer(seen: list[Any], code: int = 200) -> httpx.AsyncClient:
    """Answers as Presidio does."""

    def answer(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        found = [
            {"entity_type": kind, "start": at, "end": at + len(name), "score": 0.85}
            for name, kind in NAMES.items()
            if (at := body["text"].find(name)) >= 0
        ]
        return httpx.Response(
            code, json=[x for x in found if x["entity_type"] in body.get("entities", [x["entity_type"]])]
        )

    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


async def test_names_are_masked_everywhere_and_come_back() -> None:
    seen = list[Any]()
    async with analyzer(seen) as http:
        find = NameFinder(NamesSettings(url="http://names:3000/", entities=[], ignore=["Acme"]), http)
        text = "Ada Lovelace of Acme lives in London, x, ada@example.com. Londoners know Ada Lovelace."
        vault = PiiVault(find)
        await vault.learn([text, text, " "])
        masked = vault.mask(text)
        assert masked == "<PERSON_1> of Acme lives in <LOCATION_1>, x, <EMAIL_1>. Londoners know <PERSON_1>."
        assert vault.mask("Call Ada Lovelace") == "Call <PERSON_1>"  # said elsewhere, and not looked at there
        stream = StreamUnmasker(vault)
        assert "".join(stream.feed(c) for c in masked) + stream.flush() == text
        await PiiVault(find).learn([text])
        assert (
            len(seen) == 1 and seen[0]["score_threshold"] == 0.5 and "entities" not in seen[0]
        )  # the next run does not ask again


async def test_a_long_text_is_looked_at_completely() -> None:
    async with analyzer([]) as http:
        vault = PiiVault(NameFinder(NamesSettings(url="http://names", max_chars=1000), http))
        text = "word " * 199 + "Ada Lovelace" + " word" * 1000
        await vault.learn([text])
        assert "Ada" not in vault.mask(text)


async def test_without_the_analyzer_nothing_is_sent() -> None:
    async with analyzer([], 500) as http:
        with pytest.raises(Unavailable):
            await PiiVault(NameFinder(NamesSettings(url="http://names"), http)).learn(["Ada Lovelace"])
        vault = PiiVault(NameFinder(NamesSettings(url="http://names", when_it_fails="allow"), http))
        await vault.learn(["Ada Lovelace"])
        assert vault.mask("Ada Lovelace") == "Ada Lovelace"


def test_it_needs_masking() -> None:
    with pytest.raises(ValueError, match="pii_masking"):
        Settings(names={"url": "http://names"}, features={"pii_masking": False})  # type: ignore[arg-type]
