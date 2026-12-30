"""Writing files so that a crash or another process never meets half of one."""

from __future__ import annotations

import os
from pathlib import Path

from wallet_assistant.domain.models import new_id

TEMPORARY = ".tmp-"


def write_file(path: Path, data: bytes, *, new: bool = False) -> bool:
    """Atomic, also on NFS. With `new`, an existing file stays as it is and the answer is False."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f"{TEMPORARY}{new_id()}")
    try:
        with temporary.open("wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if new:
            try:
                path.hardlink_to(temporary)
            except FileExistsError:
                return False
        else:
            temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    folder = os.open(path.parent, os.O_RDONLY)  # the name of the file is on the disk only after this
    try:
        os.fsync(folder)
    finally:
        os.close(folder)
    return True
