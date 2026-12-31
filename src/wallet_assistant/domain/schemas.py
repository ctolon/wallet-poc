"""JSON Schemas that come with a request: for its answer, or for tools of the client."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from jsonschema import Draft202012Validator, SchemaError
from jsonschema.exceptions import best_match
from jsonschema.validators import extend
from referencing import Registry

from wallet_assistant.domain.errors import BadRequest

ANSWER = "structured_answer"
"""The call with which an agent delivers an answer in the format of the request."""
MOST = 5000  # parts of a schema with every reference filled in
_REFUSED = {"$id", "$anchor", "$dynamicRef", "$dynamicAnchor", "patternProperties"}


def _unchecked(*_: Any) -> Iterator[Any]:
    """Patterns of strangers can take hours to match."""
    return iter(())


_Validator: Any = extend(Draft202012Validator, {"pattern": _unchecked})


def check_schema(schema: Any, what: str) -> dict[str, Any]:
    """Refuse what is not a schema of an object, looks elsewhere, or grows without end once its references are filled in."""
    if not isinstance(schema, dict) or schema.get("type") != "object":
        raise BadRequest(f"{what} needs a JSON Schema with type: object")
    sizes: dict[int, int] = {}

    def size(node: Any) -> int:
        if isinstance(node, list):
            return 1 + sum(size(x) for x in node)
        if not isinstance(node, dict):
            return 1
        if id(node) in sizes:
            if not sizes[id(node)]:
                raise BadRequest(f"{what} has a schema that contains itself, which is not supported")
            return sizes[id(node)]
        sizes[id(node)] = 0
        if refused := _REFUSED & node.keys():
            raise BadRequest(f"{what} uses {', '.join(sorted(refused))}, which is not supported")
        total = 1 + sum(size(x) for x in node.values())
        if isinstance(ref := node.get("$ref"), str):
            total += size(_target(schema, ref, what))
        if total > MOST:
            raise BadRequest(f"{what} has a schema that is too large")
        sizes[id(node)] = total
        return total

    try:
        size(schema)
        Draft202012Validator.check_schema(schema)
    except SchemaError as e:
        raise BadRequest(f"{what} has no valid JSON Schema: {e.message[:200]}") from None
    except RecursionError:
        raise BadRequest(f"{what} has a schema that is nested too deeply") from None
    return schema


def _target(schema: dict[str, Any], ref: str, what: str) -> Any:
    at: Any = schema
    for part in ref.removeprefix("#/").split("/") if ref.startswith("#/") else [""]:
        name = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(at, dict) or name not in at:
            raise BadRequest(f"{what} refers to {ref[:80]!r}, which is not in its schema")
        at = at[name]
    return at


def misfit(schema: dict[str, Any], value: Any) -> str | None:
    """Where the value differs from the schema."""
    error = best_match(_Validator(schema, registry=Registry()).iter_errors(value))
    return f"{error.json_path}: {error.message[:300]}" if error else None
