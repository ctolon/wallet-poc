"""Hash-chained audit trail, written in the same transaction as the change it records."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import asdict
from datetime import UTC
from typing import Any

from wallet_assistant.application.ports import AuditSink, UnitOfWork, UowFactory
from wallet_assistant.domain.models import AuditCopied, AuditLog
from wallet_assistant.domain.pii import redact


class Audit:
    def __init__(self, pepper: str, chains: int = 1) -> None:
        self._pepper, self._chains = pepper.encode(), chains

    def ref(self, user_id: str) -> str:
        """Pseudonym for a user, so erasing a user leaves the chain intact and anonymous."""
        return "cust:" + hmac.new(self._pepper, user_id.encode(), hashlib.sha256).hexdigest()[:24]

    async def record(self, uow: UnitOfWork, actor: str, action: str, resource: str, **detail: Any) -> None:
        """Call last before `commit()`: nobody else can add to the same chain until the transaction ends."""
        chain = int.from_bytes(hashlib.sha256(resource.encode()).digest()[:4]) % self._chains
        await uow.lock(f"audit:{chain}" if chain else "audit")
        last = await uow.last_audit(chain)
        entry = AuditLog(
            actor=actor,
            action=action,
            resource=resource,
            detail={k: redact(str(v)) for k, v in detail.items()},
            seq=(last.seq + 1) if last else 1,
            chain=chain,
            prev_hash=last.hash if last else "",
        )
        entry.hash = entry.compute_hash()
        await uow.audit_logs.add(entry)

    async def verify(self, uow_factory: UowFactory) -> tuple[bool, int]:
        """Recompute every chain. Returns (intact, number of entries checked)."""
        checked = 0
        async with uow_factory() as uow:
            for chain in await uow.audit_chains():
                prev, at = "", 0
                while batch := await uow.audit_logs.find(
                    limit=1000, ascending=True, chain=chain, seq__gt=at, order_by="seq"
                ):
                    for entry in batch:
                        if (
                            entry.seq != at + 1
                            or entry.prev_hash != prev
                            or entry.hash != entry.compute_hash()
                        ):
                            return False, checked
                        prev, at, checked = entry.hash, entry.seq, checked + 1
        return True, checked

    async def copy(self, uow_factory: UowFactory, sink: AuditSink, batch: int) -> int:
        """Sends what the sink does not have yet. What was sent but not noted, because the process died, is sent again."""
        done = 0
        async with uow_factory() as uow:
            chains = await uow.audit_chains()
        for chain in chains:
            while True:
                async with uow_factory() as uow:
                    noted = await uow.audit_copied.get(str(chain))
                    at = noted.seq if noted else 0
                    entries = await uow.audit_logs.find(
                        limit=batch, ascending=True, chain=chain, seq__gt=at, order_by="seq"
                    )
                if not entries:
                    break
                await sink.write(
                    [{**asdict(x), "created_at": x.created_at.astimezone(UTC).isoformat()} for x in entries]
                )
                async with uow_factory() as uow:
                    if noted:
                        moved = await uow.audit_copied.cas(str(chain), {"seq": at}, seq=entries[-1].seq)
                    else:
                        moved = await uow.audit_copied.add(AuditCopied(str(chain), entries[-1].seq))
                    await uow.commit()
                if not moved:
                    break  # another worker does it at the same time
                done += len(entries)
        return done
