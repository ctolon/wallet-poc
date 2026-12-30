from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from wallet_assistant.config.settings import ClaimSettings
from wallet_assistant.domain.errors import Unauthorized
from wallet_assistant.domain.models import EVERY_GROUP, Principal, Scope


def principal_of(claims: Mapping[str, Any], s: ClaimSettings, kind: str) -> Principal:
    """Who the claims of an identity provider are about, and what they may do."""
    subject = claims.get("sub")
    if not isinstance(subject, str) or not subject:
        raise Unauthorized("the access token names no user")
    user = claims.get(s.user_claim)
    if user is None and s.user_claim != "sub":
        user = None  # staff: no user of their own, so only scopes decide what they may do
    elif not isinstance(user, str) or not user:
        raise Unauthorized("the access token names no user")
    raw = claims.get(s.scope_claim)
    given = raw.split() if isinstance(raw, str) else raw if isinstance(raw, list) else []
    named = set(map(str, given))  # a provider adds scopes of its own, such as openid
    scopes = frozenset(named if named & set(Scope) else [*s.default_scopes, *named])
    # An administrator is in every group, because they decide what the groups may use.
    groups = None if Scope.ADMIN in scopes else frozenset(_listed(claims, s.groups_claim)) - {EVERY_GROUP}
    return Principal(subject, kind, scopes, user, groups=groups)


def _listed(claims: Mapping[str, Any], path: str) -> list[str]:
    """`groups`, or `realm_access.roles` for one inside another. A claim with a dot in its name is found as well."""
    found: Any = claims.get(path)
    if found is None:
        found = claims
        for part in path.split("."):
            found = found.get(part) if isinstance(found, Mapping) else None
    return [found] if isinstance(found, str) else [str(x) for x in found] if isinstance(found, list) else []
