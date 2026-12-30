"""Encryption at rest for columns, files, live events and checkpoints. AES-256-GCM.

Everything encrypted names its key, so keys can be changed while the application runs: the first key encrypts, all of
them decrypt.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

if TYPE_CHECKING:
    from wallet_assistant.config.settings import SecuritySettings

FILE = b"\0ab1:"  # how an encrypted file begins, before the name of the key


def key_name(key: bytes) -> str:
    return hashlib.sha256(b"key name" + key).hexdigest()[:8]


class Cipher:
    def __init__(self, key_b64: str, old: Sequence[str] = ()) -> None:
        self.seals_sources = False  # knowledge.encrypt_passages: also the passages an answer quotes
        self._keys = dict[str, AESGCM]()
        self._turns = list[tuple[float, str]]()  # from when on which key encrypts
        self.unknown: Callable[[], None] = lambda: None  # asked to look for a key that is missing
        for encoded in filter(None, (key_b64, *old)):
            key = base64.b64decode(encoded)
            if len(key) != 32:
                raise ValueError(
                    "security.encryption_key and old_encryption_keys must be 32 bytes, base64 encoded"
                )
            self._keys.setdefault(key_name(key), AESGCM(key))
        if key_b64:
            self._turns = [(0, next(iter(self._keys)))]

    @property
    def name(self) -> str:
        """Of the key that encrypts; empty without one."""
        at = time.time()
        return next((name for begin, name in reversed(self._turns) if begin <= at), "")

    def add(self, key: bytes, begin: float) -> None:
        name = key_name(key)
        self._keys[name] = AESGCM(key)
        self._turns = sorted([*self._turns, (begin, name)])

    @classmethod
    def of(cls, s: SecuritySettings) -> Cipher:
        return cls(s.encryption_key.get_secret_value(), [k.get_secret_value() for k in s.old_encryption_keys])

    # --- bytes ---

    def lock(self, data: bytes) -> tuple[str, bytes]:
        """And the name of the key, asked for once: the next key may take over at any moment."""
        name, nonce = self.name, os.urandom(12)
        return name, nonce + self._keys[name].encrypt(nonce, data, None)

    def unlock(self, name: str, data: bytes) -> bytes:
        if name not in self._keys:
            self.unknown()
        if name not in self._keys:
            raise ValueError(
                f"no configured encryption key has the name {name}; is one missing in security.old_encryption_keys?"
            )
        return self._keys[name].decrypt(data[:12], data[12:], None)

    # --- values in the database ---

    def encrypt(self, value: Any) -> str:
        data = json.dumps(value, ensure_ascii=False, default=str)
        if not self.name:  # development only; production refuses to start without a key
            return "p:" + data
        name, sealed = self.lock(data.encode())
        return f"e:{name}:{base64.b64encode(sealed).decode()}"

    def decrypt(self, value: str) -> Any:
        if value.startswith("p:"):
            return json.loads(value[2:])
        _, name, data = value.split(":", 2)
        return json.loads(self.unlock(name, base64.b64decode(data)))

    # --- files ---

    def seal(self, data: bytes) -> bytes:
        if not self.name:
            return data
        name, sealed = self.lock(data)
        return FILE + name.encode() + sealed

    def unseal(self, data: bytes) -> bytes:
        """What was stored before encryption was switched on comes back as it is."""
        if not data.startswith(FILE):
            return data
        start = len(FILE) + 8
        return self.unlock(data[len(FILE) : start].decode(), data[start:])

    def is_current(self, data: bytes) -> bool:
        return data.startswith(FILE + self.name.encode())
