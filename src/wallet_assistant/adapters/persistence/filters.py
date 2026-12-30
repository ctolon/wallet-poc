"""Which documents a search may look at, as conditions of the database. The names of fields come from outside, so they travel as values only."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from wallet_assistant.application.ports import Among
from wallet_assistant.domain.models import EVERY_GROUP

COLUMNS = ("filename", "source", "path")  # known of every document, beside its metadata
ITSELF = "'{}'"  # the path to the value itself, which `#>>` gives as text
RANGE = {"gt": ">", "gte": ">=", "lt": "<", "lte": "<="}


class Conditions:
    """Collects conditions over the table `documents AS d`, with their values."""

    def __init__(self, among: Among, sqlite: bool) -> None:
        self._sqlite, self.values = sqlite, dict[str, Any]()
        parts = [self._field(name, wanted) for one in among.filter for name, wanted in one.items()]
        if among.groups is not None and EVERY_GROUP not in among.groups:
            parts.append(self._groups(among.groups))
        self.none, self.sql = not parts, " AND ".join(f"({p})" for p in parts) or "TRUE"

    def _value(self, value: Any) -> str:
        name = f"c{len(self.values)}"
        self.values[name] = value
        return f":{name}"

    def _groups(self, groups: Sequence[str]) -> str:
        if self._sqlite:
            given = self._value(json.dumps(list(groups)))
            return (
                "json_array_length(d.allowed_groups) = 0 OR EXISTS "  # noqa: S608
                f"(SELECT 1 FROM json_each(d.allowed_groups) AS g WHERE g.value IN (SELECT value FROM json_each({given})))"
            )
        return f"cardinality(d.allowed_groups) = 0 OR d.allowed_groups && CAST({self._value(list(groups))} AS text[])"

    def _field(self, name: str, wanted: Any) -> str:
        if not isinstance(wanted, Mapping):
            return self._any(name, wanted)
        out = []
        for op, value in wanted.items():
            if op == "not":
                out.append(f"NOT coalesce({self._any(name, value)}, FALSE)")
            elif op == "prefix":
                out.append(self._text(name, f"substr(%s, 1, {len(value)}) = {self._value(value)}"))
            elif isinstance(value, str):
                binary = "" if self._sqlite else ' COLLATE "C"'
                out.append(self._text(name, f"%s{binary} {RANGE[op]} {self._value(value)}"))
            else:
                out.append(self._number(name, f"%s {RANGE[op]} {self._value(value)}"))
        return " AND ".join(out)

    def _any(self, name: str, wanted: Any) -> str:
        """Equal to one of the values; a field that is a list has to contain one."""
        values = wanted if isinstance(wanted, list) else [wanted]
        if self._sqlite:
            return self._each(name, " OR ".join(f"j.value = {self._value(v)}" for v in values))
        field = self._jsonb(name)
        return " OR ".join(f"{field} @> CAST({self._value(json.dumps(v))} AS jsonb)" for v in values)

    def _text(self, name: str, condition: str) -> str:
        if self._sqlite:
            return self._each(name, f"typeof(j.value) = 'text' AND {condition % 'j.value'}")
        field = self._jsonb(name)
        return f"jsonb_typeof({field}) = 'string' AND {condition % f'({field} #>> {ITSELF})'}"

    def _number(self, name: str, condition: str) -> str:
        if self._sqlite:
            return self._each(name, f"typeof(j.value) IN ('integer', 'real') AND {condition % 'j.value'}")
        field = self._jsonb(name)  # CASE, because the order of AND is not promised and a cast can fail
        return f"CASE WHEN jsonb_typeof({field}) = 'number' THEN {condition % f'CAST({field} #>> {ITSELF} AS numeric)'} ELSE FALSE END"

    def _jsonb(self, name: str) -> str:
        return (
            f"to_jsonb(d.{name})" if name in COLUMNS else f"(d.metadata -> CAST({self._value(name)} AS text))"
        )

    def _each(self, name: str, condition: str) -> str:
        """SQLite: one row for a value, one for each entry of a list, none when the field is missing."""
        rows = (
            f"json_each(json_array(d.{name}))"
            if name in COLUMNS
            else f"json_each(d.metadata, {self._value(f'$.{json.dumps(name)}')})"
        )
        return f"EXISTS (SELECT 1 FROM {rows} AS j WHERE {condition})"  # noqa: S608
