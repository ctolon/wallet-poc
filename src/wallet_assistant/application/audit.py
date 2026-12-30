"""Hash-chained audit trail, written in the same transaction as the change it records."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from wallet_assistant.application.ports import UnitOfWork, UowFactory
from wallet_assistant.domain.models import AuditLog
from wallet_assistant.domain.pii import redact


class Audit:
    def __init__(self, pepper: str) -> None:
        self._pepper = pepper.encode()

    def ref(self, user_id: str) -> str:
        """Pseudonym for a user, so erasing a user leaves the chain intact and anonymous."""
        return "cust:" + hmac.new(self._pepper, user_id.encode(), hashlib.sha256).hexdigest()[:24]

    async def record(self, uow: UnitOfWork, actor: str, action: str, resource: str, **detail: Any) -> None:
        """Call last before `commit()`: it holds a global lock until the transaction ends."""
        await uow.lock("audit")
        last = await uow.last_audit()
        entry = AuditLog(
            actor=actor,
            action=action,
            resource=resource,
            detail={k: redact(str(v)) for k, v in detail.items()},
            seq=(last.seq + 1) if last else 1,
            prev_hash=last.hash if last else "",
        )
        entry.hash = entry.compute_hash()
        await uow.audit_logs.add(entry)

    async def verify(self, uow_factory: UowFactory) -> tuple[bool, int]:
        """Recompute the chain. Returns (intact, number of entries checked)."""
        prev, checked = "", 0
        async with uow_factory() as uow:
            while True:
                batch = await uow.audit_logs.find(limit=1000, ascending=True, seq__gt=checked, order_by="seq")
                if not batch:
                    return True, checked
                for entry in batch:
                    if (
                        entry.seq != checked + 1
                        or entry.prev_hash != prev
                        or entry.hash != entry.compute_hash()
                    ):
                        return False, checked
                    prev, checked = entry.hash, entry.seq
