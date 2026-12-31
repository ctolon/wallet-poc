"""Schemas that come with a request."""

from __future__ import annotations

import time
from typing import Any

import pytest

from wallet_assistant.domain.errors import BadRequest
from wallet_assistant.domain.schemas import check_schema, misfit


def _many() -> dict[str, Any]:
    """A few lines that stand for 2^40 parts."""
    defs = {f"a{n}": {"allOf": [{"$ref": f"#/$defs/a{n + 1}"}] * 2} for n in range(40)}
    return {
        "type": "object",
        "$defs": {**defs, "a40": {"type": "string"}},
        "properties": {"x": {"$ref": "#/$defs/a0"}},
    }


def _deep() -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "string"}
    for _ in range(3000):
        schema = {"not": schema}
    return {"type": "object", "properties": {"x": schema}}


@pytest.mark.parametrize(
    "schema",
    [
        None, {"type": "array"}, {"type": "object", "properties": {"x": {"type": "text"}}}, {"type": "object", "properties": {"x": {"$ref": "https://example.com/x"}}},
        {"type": "object", "properties": {"x": {"$ref": "#/$defs/x"}}}, {"type": "object", "properties": {"x": {"$ref": "#"}}}, {"type": "object", "patternProperties": {"(a+)+$": {}}},
        _many(), _deep(),
    ],
)  # fmt: skip
def test_what_is_refused(schema: Any) -> None:
    start = time.monotonic()
    with pytest.raises(BadRequest):
        check_schema(schema, "'text.format'")
    assert time.monotonic() - start < 2


def test_what_does_not_fit() -> None:
    schema = {
        "type": "object",
        "properties": {"x": {"$ref": "#/$defs/n"}, "y": {"pattern": "(a+)+$"}},
        "required": ["x"],
        "$defs": {"n": {"type": "integer"}},
    }
    check_schema(schema, "x")
    assert misfit(schema, {"x": 1, "y": "a" * 40 + "b"}) is None  # patterns are not tried
    assert "$.x" in str(misfit(schema, {"x": "1"})) and "required" in str(misfit(schema, {}))
