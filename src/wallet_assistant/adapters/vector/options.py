"""What the vector stores share about their settings: refuse what a store cannot do, and compare an index with them."""

from __future__ import annotations

import logging
import os
from collections.abc import Collection, Generator, Mapping
from contextlib import contextmanager
from typing import Any

from wallet_assistant.config.settings import VectorSettings

log = logging.getLogger(__name__)


def refuse(s: VectorSettings, **reasons: str) -> None:
    """Stops the start when one of these settings was given. The reason says what to do instead."""
    for name, reason in reasons.items():
        if getattr(s, name) != type(s).model_fields[name].default:
            raise ValueError(f"vector.{name} does not work with {s.backend}: {reason}")


def options(
    s: VectorSettings,
    name: str,
    *,
    known: Collection[str] | None = None,
    taken: Collection[str] = (),
    upper: bool = False,
) -> dict[str, Any]:
    """One of the open maps. `known` is for a client that drops other names without a word, `taken` for what the adapter sets."""
    given: dict[str, Any] = {k.upper() if upper else k: v for k, v in getattr(s, name).items()}
    if wrong := sorted(set(given) & set(taken)):
        raise ValueError(f"vector.{name} cannot contain {', '.join(wrong)}: the application sets it")
    if known is not None and (wrong := sorted(set(given) - set(known))):
        raise ValueError(
            f"vector.{name} has no {', '.join(wrong)} with {s.backend}; it has {', '.join(sorted(known))}"
        )
    return given


def index_type(s: VectorSettings, default: str, *known: str) -> str:
    chosen = (s.index_type or default).lower()
    if chosen not in known:
        raise ValueError(
            f"vector.index_type {s.index_type} does not work with {s.backend}; it has {', '.join(known)}"
        )
    return chosen


@contextmanager
def reading(name: str, *also: type[Exception]) -> Generator[None]:
    """Around a call into the client, so that its complaint about a value names the setting."""
    try:
        yield
    except (TypeError, ValueError, *also) as e:
        raise ValueError(f"vector.{name}: {e}") from e


def uses_tls(s: VectorSettings) -> None:
    """A certificate for a plain connection is a mistake that nobody would notice."""
    if s.url.get_secret_value().startswith(("http://", "redis://")):
        refuse(s, cert_file="vector.url has no TLS", tls_verify="vector.url has no TLS")


def trusted() -> str | None:
    """The file with `tls.ca_file` and the public certificates, for clients that do not find it themselves."""
    return os.environ.get("SSL_CERT_FILE") or None


def closeness(squared_distance: float) -> float:
    """The score of `metric: l2` in every store: 1 for the same vector, and towards 0 with the distance."""
    return 1 / (1 + squared_distance)


def from_lucene(metric: str, score: float) -> float:
    """Elasticsearch and OpenSearch report only positive numbers. This gives back the cosine or the dot product."""
    if metric == "cosine":
        return score * 2 - 1
    if metric == "dot":
        return score - 1 if score >= 1 else 1 - 1 / score
    return score  # already 1 / (1 + squared distance)


def _flat(values: Mapping[str, Any], before: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in values.items():
        if isinstance(v, Mapping):
            out |= _flat(v, f"{before}{k}.")
        elif v is not None:
            out[f"{before}{k}".lower()] = _text(v)
    return out


def _text(value: Any) -> str:
    """Databases return numbers as text, and 1 as 1.0."""
    value = getattr(value, "value", value)  # of an enum
    if isinstance(value, bool):
        return str(value).lower()
    try:
        return str(float(value))
    except (TypeError, ValueError):
        return str(value).lower()


def different(wanted: Mapping[str, Any], found: Mapping[str, Any]) -> dict[str, tuple[str, str]]:
    """What is found and what is wanted, by name. Names the store does not tell about are left out."""
    want, have = _flat(wanted), _flat(found)
    return {k: (have[k], v) for k, v in want.items() if k in have and have[k] != v}


def compare(s: VectorSettings, wanted: Mapping[str, Any], found: Mapping[str, Any]) -> None:
    """For a collection that exists. It keeps its index, whatever the settings say; `found` is what the store tells of it."""
    other = different(wanted, found)
    told = ", ".join(f"{k} is {a}, not {b}" for k, (a, b) in other.items())
    if "metric" in other:  # the scores would be wrong
        raise ValueError(
            f"the vectors in {s.collection} were stored with another vector.metric ({told}); set it back or take a new vector.collection"
        )
    if other:
        log.warning(
            "%s was created with other settings, which stay: %s. docs/vector-stores.md says how to change them",
            s.collection,
            told,
        )
