"""Data keys that are stored locked, opened once into memory. They encrypt here, so no request waits for a KMS.

A new key is stored before it is used: `active_from` leaves every process the time to load it. Whoever meets a value of
a key it does not know looks into the store first.
"""

from __future__ import annotations

import asyncio
import logging
import os
import threading
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta

from wallet_assistant.adapters.extras import MissingPackage
from wallet_assistant.adapters.keys.wrappers import wrapper
from wallet_assistant.adapters.persistence.crypto import Cipher, key_name
from wallet_assistant.adapters.registry import load
from wallet_assistant.application.ports import KeyStore, KeyWrapper, StoredKey
from wallet_assistant.config.settings import Settings
from wallet_assistant.domain.models import now

log = logging.getLogger(__name__)
PAUSE = 5  # seconds between two looks for a key that nobody knows


class KeyRing:
    def __init__(
        self, s: Settings, store: KeyStore | None = None, wrap: Callable[[str, str], KeyWrapper] | None = None
    ) -> None:
        self._s, self._lock, self._looked = s.security.keys, threading.Lock(), 0.0
        self._store: KeyStore = store or load("keys", self._s.store)(s)
        self._make = wrap or (lambda kind, key: wrapper(s, kind, key))
        self._wrappers: dict[str, KeyWrapper] = {}
        self._loaded: set[str] = set()
        self.cipher = Cipher.of(s.security)  # what was written before the keys were stored stays readable
        self._begins_at_once = not self.cipher.name
        self.cipher.unknown = self._look

    def _wrapper(self, wrapped_by: str) -> KeyWrapper:
        if wrapped_by not in self._wrappers:
            kind, _, key = wrapped_by.partition(":")
            self._wrappers[wrapped_by] = self._make(kind, key)
        return self._wrappers[wrapped_by]

    def _open(self, stored: StoredKey) -> bytes:
        key = self._wrapper(stored.wrapped_by).unwrap(stored.wrapped)
        if key_name(key) != stored.name:
            raise ValueError(f"the stored key {stored.name} does not open to itself")
        return key

    def _locked(self, key: bytes) -> tuple[str, str]:
        """With the proof that it opens again, before anything depends on it."""
        wrapped, with_ = self._wrapper(f"{self._s.wrap}:{self._s.wrap_key}").wrap(key)
        wrapped_by = f"{self._s.wrap}:{with_}"
        if self._wrapper(wrapped_by).unwrap(wrapped) != key:
            raise ValueError(f"{wrapped_by} does not open what it locked")
        return wrapped, wrapped_by

    def refresh(self) -> list[StoredKey]:
        with self._lock:
            keys = self._store.all()
            for k in keys:
                if k.name not in self._loaded:
                    self.cipher.add(self._open(k), k.active_from.timestamp())
                    self._loaded.add(k.name)
            return keys

    def _look(self) -> None:
        if time.monotonic() - self._looked < PAUSE:
            return
        self._looked = time.monotonic()
        try:
            self.refresh()
        except Exception:  # the caller says which key it lacks
            log.exception("could not look for a new encryption key")

    def start(self) -> None:
        """Opens the keys; makes the first one when there is none. Ends with a key or with an error."""
        try:
            if not self.refresh():
                self.new(0 if self._begins_at_once else None, number=1)  # one of several processes gets it
                self.refresh()
        except MissingPackage:
            raise
        except Exception as e:
            raise RuntimeError(
                f"the encryption keys cannot be opened (store {self._s.store}, wrap {self._s.wrap}): {type(e).__name__}: {e}"
            ) from e
        if not self.cipher.name:
            raise RuntimeError("no stored encryption key is active yet; is the clock of this machine right?")

    def new(self, seconds: int | None = None, number: int = 0) -> StoredKey | None:
        """The next key, in use after so many seconds. None when somebody else was faster."""
        number = number or max((k.number for k in self._store.all()), default=0) + 1
        key = os.urandom(32)
        wrapped, wrapped_by = self._locked(key)
        wait = self._s.activate_after_seconds if seconds is None else seconds
        stored = StoredKey(key_name(key), number, wrapped, wrapped_by, now() + timedelta(seconds=wait))
        return stored if self._store.add(stored) else None

    def rewrap(self) -> int:
        """Lock every key with what the settings name now. The data stays as it is."""
        done = 0
        for k in self._store.all():
            wrapped, wrapped_by = self._locked(self._open(k))
            done += self._store.replace(k, wrapped, wrapped_by)
        return done

    async def watch(self) -> None:
        while True:
            await asyncio.sleep(self._s.refresh_seconds)
            try:
                await asyncio.to_thread(self.refresh)
            except Exception:
                log.exception("could not look for new encryption keys; the known ones stay in use")

    def close(self) -> None:
        self._store.close()


@asynccontextmanager
async def open_cipher(s: Settings) -> AsyncGenerator[Cipher]:
    """The keys of `security`, wherever they are."""
    if s.security.keys.store == "config":
        yield Cipher.of(s.security)
        return
    ring = await asyncio.to_thread(KeyRing, s)
    try:
        await asyncio.to_thread(ring.start)
        watching = asyncio.create_task(ring.watch())
        try:
            yield ring.cipher
        finally:
            watching.cancel()
    finally:
        await asyncio.to_thread(ring.close)
