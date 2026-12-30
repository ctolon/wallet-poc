"""Headers of a request that travel on with its run: which the API keeps, and which a system the agent calls gets."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from fnmatch import fnmatchcase

MAX_BYTES = 16_384
# They belong to one connection, or would change what the next request means.
NEVER = frozenset({
    "accept", "accept-encoding", "connection", "content-encoding", "content-length", "content-type", "expect", "forwarded", "host",
    "idempotency-key", "keep-alive", "last-event-id", "proxy-connection", "te", "trailer", "transfer-encoding", "upgrade",
})  # fmt: skip
# Whoever receives one can act as the caller, so a pattern such as * does not include them. Name them in full.
SECRET = frozenset({"authorization", "cookie", "proxy-authorization", "x-api-key"})


def select(headers: Mapping[str, str], patterns: Collection[str]) -> dict[str, str]:
    """The headers that match one of the patterns, with their names in lower case."""
    wanted = [p.lower() for p in patterns]
    return {
        name: value
        for name, value in ((k.lower(), v) for k, v in headers.items())
        if name not in NEVER
        and (name in wanted or (name not in SECRET and any(fnmatchcase(name, p) for p in wanted)))
    }
