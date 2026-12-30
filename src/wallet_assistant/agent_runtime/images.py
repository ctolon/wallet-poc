"""Puts the images of a conversation into what a model is sent. The history holds references only."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any

from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.errors import ValidationFailed

Ref = dict[str, str]
Shown = dict[str, bytes | str]
"""By id: the image, or the text that stands in its place."""
EARLIER = "[an earlier image, not shown again]"
GONE = "[an image that was deleted]"
HIDDEN = "[the user sent an image that you cannot see, because personal data in it cannot be masked]"
current_images: ContextVar[Images | None] = ContextVar("current_images", default=None)


class Images:
    """For one run. What a step has loaded the next one finds here."""

    def __init__(self, load: Callable[[str], Awaitable[bytes | None]], settings: Settings) -> None:
        self._load, self._s, self._loaded = load, settings.images, dict[str, bytes | None]()

    async def shown(self, refs: list[Ref], mask: bool) -> Shown:
        """`refs` in the order of the conversation; `mask` when the model must not see personal data."""
        if mask and not self._s.unmasked:
            return {r["id"]: HIDDEN for r in refs}
        out: Shown = {r["id"]: EARLIER for r in refs}
        for ref in refs[-self._s.per_request :]:
            id = ref["id"]
            if id not in self._loaded:
                self._loaded[id] = await self._load(id)
            out[id] = self._loaded[id] or GONE
        return out


def refuse_hidden(s: Settings, model: str | None, messages: list[dict[str, Any]]) -> None:
    """Better than an answer about an image that the model never got."""
    m = s.llm.models[model or s.llm.default]
    if (
        s.features.pii_masking
        and m.is_external
        and not s.images.unmasked
        and any(x.get("images") for x in messages)
    ):
        raise ValidationFailed(
            "this model gets no images, because personal data in them cannot be masked; images.unmasked allows it"
        )
