"""Answers to the forms of MCP servers."""

from __future__ import annotations

import json

import pytest

from wallet_assistant.domain.errors import ValidationFailed
from wallet_assistant.domain.forms import form_answer

FORM = {
    "type": "object",
    "properties": {
        "mail": {"type": "string", "format": "email"},
        "day": {"type": "string", "format": "date"},
        "size": {
            "type": "string",
            "oneOf": [{"const": "s", "title": "Small"}, {"const": "l", "title": "Large"}],
        },
        "extras": {"type": "array", "items": {"type": "string", "enum": ["milk", "sugar"]}, "maxItems": 2},
        "cups": {"type": "integer", "minimum": 1, "maximum": 3},
        "gift": {"type": "boolean"},
    },
    "required": ["mail"],
}


def test_values_get_their_types() -> None:
    given = {
        "mail": "a@b.example",
        "day": "2026-12-30",
        "size": "l",
        "extras": "milk, sugar",
        "cups": "2",
        "gift": "no",
    }
    assert json.loads(form_answer(FORM, json.dumps(given))) == {
        **given,
        "extras": ["milk", "sugar"],
        "cups": 2,
        "gift": False,
    }
    assert json.loads(form_answer(FORM, '{"mail": "a@b.example", "day": ""}')) == {"mail": "a@b.example"}


def test_one_field_takes_plain_words() -> None:
    assert form_answer({"properties": {"name": {"type": "string"}}}, " Ann ") == '{"name": "Ann"}'
    assert form_answer({"properties": {"cups": {"type": "integer"}}}, "2") == '{"cups": 2}'


@pytest.mark.parametrize(
    "wrong",
    [
        {}, {"mail": "nobody"}, {"day": "tomorrow"}, {"size": "Large"}, {"extras": ["salt"]}, {"cups": 4}, {"cups": 1.5}, {"cups": True}, {"gift": "maybe"}, {"more": 1},
    ],
)  # fmt: skip
def test_what_does_not_fit_is_refused(wrong: dict[str, object]) -> None:
    with pytest.raises(ValidationFailed):
        form_answer(FORM, json.dumps({"mail": "a@b.example", **wrong} if wrong else wrong))
