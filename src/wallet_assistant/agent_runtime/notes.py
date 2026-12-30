"""What may be kept as a note about a user. The model decides when to save; these rules hold whatever it decides."""

from __future__ import annotations

import re
from collections.abc import Collection

from wallet_assistant.agent_runtime.guards import redact_secrets
from wallet_assistant.domain.pii import redact

_CODE = re.compile(
    r"\b(?:pass(?:word|code|phrase)|pin(?: code)?|cv[vc]2?|otp|one-time code|şifre\w*|parola\w*)\b\s*(?:is|was|:|=|to)?\s*[\"'`]?\S*\d",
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
