"""Encrypts uploaded files before they reach the storage, whichever it is."""

from __future__ import annotations

from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.application.ports import ObjectStorage


class EncryptedStorage:
    def __init__(self, inner: ObjectStorage, cipher: Cipher) -> None:
        self._inner, self._cipher = inner, cipher

    async def start(self) -> None:
        await self._inner.start()

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await self._inner.put(
            key, self._cipher.seal(data), "application/octet-stream" if self._cipher.name else content_type
        )

    async def get(self, key: str) -> bytes:
        return self._cipher.unseal(await self._inner.get(key))

    async def renew(self, key: str) -> bool:
        """Encrypt with the current key what is not. Says whether that was needed."""
        data = await self._inner.get(key)
        if self._cipher.is_current(data):
            return False
        await self.put(key, self._cipher.unseal(data), "")
        return True

    async def delete(self, key: str) -> None:
        await self._inner.delete(key)

    async def ping(self) -> None:
        await self._inner.ping()

    async def close(self) -> None:
        await self._inner.close()
