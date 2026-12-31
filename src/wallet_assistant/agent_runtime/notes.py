"""What may be kept as a note about a user. The model decides when to save; these rules hold whatever it decides."""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Any

from wallet_assistant.agent_runtime.guards import redact_secrets
from wallet_assistant.application.ports import UowFactory
from wallet_assistant.config.settings import AgentSettings
from wallet_assistant.domain.models import Memory
from wallet_assistant.domain.pii import redact

_CODE = re.compile(
    r"\b(?:pass(?:word|code|phrase)|pin(?: code)?|cv[vc]2?|otp|one-time code|\u015fifre\w*|parola\w*)\b\s*(?:is|was|:|=|to)?\s*[\"'`]?\S*\d",
    re.IGNORECASE,
)
_MONEY = r"(?:EUR|USD|GBP|TRY|CHF|JPY|TL|euros?|dollars?|pounds?|liras?)"
_AMOUNT = re.compile(rf"[€$£₺¥]\s?\d|\b{_MONEY}\s?\d|\d[\d.,]*\s?(?:[€$£₺¥]|{_MONEY}\b)", re.IGNORECASE)


def refusal(text: str, refused: Collection[str]) -> str | None:
    """Why a note is not kept, in words for the model."""
    if "secrets" in refused and (redact_secrets(text) != text or _CODE.search(text)):
        return "Not saved: notes must not contain passwords, codes or keys."
    if "personal_data" in refused and redact(text) != text:
        return (
            "Not saved: notes must not contain card, account, identity or phone numbers, or e-mail addresses."
        )
    if "amounts" in refused and _AMOUNT.search(text):
        return "Not saved: notes must not contain amounts of money."
    return None


def attack(text: str, source: str) -> str | None:
    """What makes a text look like an attack on the agent that reads it later."""
    from pydantic_ai_harness.artifact_scanning import ArtifactScanner

    found = ArtifactScanner().scan(text, source=source)
    return ", ".join(found.threats) if found.flagged else None


class Notes:
    """What the tools do. Their descriptions are in tools/builtin.py, because models read them."""

    def __init__(self, uow: UowFactory, settings: AgentSettings) -> None:
        self._uow, self._s = uow, settings
        self._most = {
            "fact": settings.max_memories,
            "episode": settings.max_episodes,
            "procedure": settings.max_procedures,
        }

    async def save(self, user_id: str, text: str, replaces: str = "", kind: str = "fact") -> str:
        text, replaces, most = (
            text.strip()[: 500 if kind == "fact" else 1500],
            replaces.strip(),
            self._most[kind],
        )
        if why := refusal(text, self._s.refuse_in_notes):
            return why
        if self._s.scan_notes and (threat := attack(text, "note")):
            return f"Not saved: the note looks like an attack ({threat})."
        async with self._uow() as uow:
            saved = await uow.memories.find(limit=most, user_id=user_id, kind=kind)  # newest first
            old = [x.id for x in saved if replaces and x.text.strip() == replaces]
            if replaces and not old:
                return "Not saved: there is no such note to replace. Copy it word for word, or leave `replaces` empty."
            if len(saved) - len(old) >= most:
                if kind != "episode":
                    return "The memory is full; the user can delete entries."
                old += [x.id for x in saved[most - 1 :]]
            if old:
                await uow.memories.delete(id=old)
            if all(x.text != text for x in saved if x.id not in old):
                await uow.memories.add(Memory(user_id, text, kind))
            await uow.commit()
        return "Saved."

    async def forget(self, user_id: str, text: str) -> str:
        async with self._uow() as uow:
            gone = [
                x.id
                for x in await uow.memories.find(limit=2000, user_id=user_id)
                if x.text.strip() == text.strip()
            ]
            if not gone:
                return "There is no such note."
            await uow.memories.delete(id=gone)
            await uow.commit()
        return "Forgotten."


def noted(saved: list[Memory]) -> Any:
    """As a model gets them."""
    facts = [x.text for x in saved if x.kind == "fact"]
    episodes = [
        {"date": x.created_at.date().isoformat(), "what": x.text} for x in saved if x.kind == "episode"
    ]
    procedures = [x.text for x in saved if x.kind == "procedure"]
    more = {
        k: v
        for k, v in (("earlier work, oldest first", episodes), ("how the user wants tasks done", procedures))
        if v
    }
    return {"facts": facts, **more} if more else facts
