"""Forms that an MCP server asks a user to fill in: flat JSON Schemas with simple fields."""

from __future__ import annotations

import json
import re
from typing import Any

from wallet_assistant.domain.errors import ValidationFailed

FORMATS = {
    "email": r"[^@\s]+@[^@\s]+",
    "uri": r"[a-zA-Z][a-zA-Z0-9+.-]*:\S+",
    "date": r"\d{4}-\d\d-\d\d",
    "date-time": r"\d{4}-\d\d-\d\d[Tt ]\S+",
}


def form_answer(form: dict[str, Any], message: str) -> str:
    """The user's answer as JSON that fits the form. One field may be answered in plain words, more need a JSON object."""
    fields: dict[str, Any] = form.get("properties") or {}
    try:
        given = json.loads(message)
    except ValueError:
        given = None
    if not isinstance(given, dict):
        if len(fields) > 1:
            raise ValidationFailed(
                "the answer must be a JSON object with the fields of the form", fields=sorted(fields)
            )
        given = {name: message.strip() for name in fields}
    if unknown := sorted(set(given) - set(fields)):
        raise ValidationFailed(f"the form has no field '{unknown[0]}'")
    given = {k: v for k, v in given.items() if v is not None and v != ""}
    if missing := [name for name in form.get("required") or [] if name not in given]:
        raise ValidationFailed(f"the form needs '{missing[0]}'")
    return json.dumps({name: _value(name, fields[name], v) for name, v in given.items()}, ensure_ascii=False)


def _value(name: str, field: dict[str, Any], v: Any) -> Any:
    kind = field.get("type", "string")
    if kind == "array":
        allowed, values = (
            choices(field.get("items") or {}),
            v if isinstance(v, list) else [x.strip() for x in str(v).split(",")],
        )
        if any(str(x) not in allowed for x in values) or not field.get("minItems", 0) <= len(
            values
        ) <= field.get("maxItems", 1000):
            raise ValidationFailed(f"'{name}' must be some of: {', '.join(allowed)}")
        return [str(x) for x in values]
    if kind == "boolean":
        if isinstance(v, bool):
            return v
        if (word := str(v).strip().lower()) in ("true", "yes", "false", "no"):
            return word in ("true", "yes")
        raise ValidationFailed(f"'{name}' must be yes or no")
    if kind in ("integer", "number"):
        try:
            number = int(str(v)) if kind == "integer" else float(str(v))
        except ValueError:
            raise ValidationFailed(f"'{name}' must be a number") from None
        if not field.get("minimum", number) <= number <= field.get("maximum", number):
            raise ValidationFailed(f"'{name}' is out of range")
        return number
    text = str(v)
    if (allowed := choices(field)) and text not in allowed:
        raise ValidationFailed(f"'{name}' must be one of: {', '.join(allowed)}")
    if not field.get("minLength", 0) <= len(text) <= field.get("maxLength", 4000):
        raise ValidationFailed(f"'{name}' is too short or too long")
    if (known := FORMATS.get(field.get("format", ""))) and not re.fullmatch(known, text):
        raise ValidationFailed(f"'{name}' must be a valid {field['format']}")
    return text


def choices(field: dict[str, Any]) -> list[str]:
    titled = field.get("oneOf") or field.get("anyOf") or []
    return [str(x) for x in field.get("enum") or [t.get("const") for t in titled]]
