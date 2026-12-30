from __future__ import annotations

import pytest

from wallet_assistant.agent_runtime.notes import refusal
from wallet_assistant.config.settings import AgentSettings

ALL = ("secrets", "personal_data", "amounts")


@pytest.mark.parametrize(
    ("text", "about"),
    [
        ("My card is 4111 1111 1111 1111", "card"),
        ("Pay to DE89 3704 0044 0532 0130 00", "card"),
        ("The user's password is hunter2", "passwords"),
        ("PIN: 4821", "passwords"),
        ("Has €4,826.37 in the main account", "amounts"),
        ("Earns 3000 EUR a month", "amounts"),
    ],
)
def test_what_is_refused(text: str, about: str) -> None:
    assert about in (refusal(text, ALL) or "")
    assert refusal(text, ()) is None


@pytest.mark.parametrize(
    "text",
    [
        "Wants amounts rounded to whole numbers",
        "Prefers euros and tables",
        "Forgot the password once",
        "Has 2 children",
        "Likes the Shopping List 3 layout",
    ],
)
def test_preferences_are_kept(text: str) -> None:
    assert refusal(text, ALL) is None


def test_the_time_zone_has_to_exist() -> None:
    assert AgentSettings(timezone="Europe/Istanbul").timezone == "Europe/Istanbul"
    for wrong in ("Mars/Base", "../etc/passwd", ""):
        with pytest.raises(ValueError, match="time zone"):
            AgentSettings(timezone=wrong)
