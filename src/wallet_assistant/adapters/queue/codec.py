from __future__ import annotations

import json

from wallet_assistant.application.ports import Job


def encode(job: Job) -> bytes:
    return json.dumps({"id": job.id, "kind": job.kind, "ref_id": job.ref_id}).encode()


def decode(data: bytes | str) -> Job:
    return Job(**json.loads(data))
