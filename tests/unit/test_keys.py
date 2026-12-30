"""Stored keys: locked, made once, taken over by all processes, and never replaced by plain text."""

from __future__ import annotations

import base64
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from tests.conftest import KEY
from wallet_assistant.adapters.keys import ring
from wallet_assistant.adapters.keys.ring import KeyRing
from wallet_assistant.application.ports import KeyWrapper, StoredKey
from wallet_assistant.config import Settings
from wallet_assistant.domain.models import now


class Store:
    def __init__(self) -> None:
        self.keys = list[StoredKey]()

    def all(self) -> list[StoredKey]:
        return [*self.keys]

    def add(self, key: StoredKey) -> bool:
        if any(k.number == key.number for k in self.keys):
            return False
        self.keys.append(key)
        return True

    def replace(self, key: StoredKey, wrapped: str, wrapped_by: str) -> bool:
        self.keys[self.keys.index(key)] = replace(key, wrapped=wrapped, wrapped_by=wrapped_by)
        return True

    def close(self) -> None: ...


class Kms:
    """Turns the bytes around, and remembers how often it was asked."""

    asked = 0

    def __init__(self, key: str) -> None:
        self._key = key

    def wrap(self, key: bytes) -> tuple[str, str]:
        return f"{self._key}.{base64.b64encode(key[::-1]).decode()}", self._key

    def unwrap(self, wrapped: str) -> bytes:
        Kms.asked += 1
        key, _, data = wrapped.partition(".")
        assert key == self._key
        return base64.b64decode(data)[::-1]


def kms(_: str, key: str) -> KeyWrapper:
    return Kms(key)


def settings(key: str = "", **keys: Any) -> Settings:
    raw: Any = {"security": {"encryption_key": key, "keys": {"store": "database", **keys}}}
    return Settings(_env_file=None, **raw)


def started(store: Store, s: Settings, wrap: Callable[[str, str], KeyWrapper] = kms) -> KeyRing:
    out = KeyRing(s, store, wrap)
    out.start()
    return out


def test_the_first_start_makes_one_key_and_the_next_ones_use_it() -> None:
    store = Store()
    a, b = started(store, settings()), started(store, settings())
    assert len(store.keys) == 1 and b.cipher.decrypt(a.cipher.encrypt("ü")) == "ü"
    assert a.cipher.encrypt("x").startswith(f"e:{store.keys[0].name}:")
    before = Kms.asked
    for _ in range(3):
        a.refresh()
        a.cipher.encrypt("x")
    assert Kms.asked == before  # opened once


def test_two_first_starts_at_the_same_time_agree() -> None:
    store = Store()
    other = started(Store(), settings())

    class Late(Store):
        def add(self, key: StoredKey) -> bool:
            store.add(other._store.all()[0])
            return store.add(key)

        def all(self) -> list[StoredKey]:
            return store.all()

    late = started(Late(), settings())
    assert len(store.keys) == 1 and other.cipher.decrypt(late.cipher.encrypt(1)) == 1


def test_a_new_key_waits_and_a_process_that_does_not_know_it_looks(monkeypatch: pytest.MonkeyPatch) -> None:
    store, s = Store(), settings(refresh_seconds=10, activate_after_seconds=60)
    a, b = started(store, s), started(store, s)
    first = a.cipher.name
    a.new()
    a.refresh()
    assert a.cipher.name == first
    later = now() + timedelta(seconds=61)
    monkeypatch.setattr("wallet_assistant.adapters.persistence.crypto.time.time", later.timestamp)
    assert a.cipher.name == store.keys[1].name != first
    assert b.cipher.name == first  # has not looked yet
    b._looked = float("-inf")
    assert b.cipher.decrypt(a.cipher.encrypt("new")) == "new"
    assert b.cipher.name == a.cipher.name and a.cipher.unseal(b.cipher.seal(b"f")) == b"f"
    with pytest.raises(ValueError, match="no configured encryption key"):
        b.cipher.decrypt("e:00000000:" + base64.b64encode(b"x" * 40).decode())


def test_an_installation_with_its_own_key_changes_over() -> None:
    old = started(Store(), settings()).cipher  # any other key
    store = Store()
    mixed = started(store, settings(KEY))
    from wallet_assistant.adapters.persistence.crypto import Cipher

    before = Cipher(KEY)
    assert mixed.cipher.decrypt(before.encrypt("old")) == "old"
    assert before.decrypt(mixed.cipher.encrypt("x")) == "x"  # processes with the old settings can still read
    assert store.keys[0].active_from > now()
    with pytest.raises(ValueError, match="no configured"):
        mixed.cipher.decrypt(old.encrypt("x"))


def test_the_configured_key_can_lock_the_others() -> None:
    store = Store()
    a = KeyRing(settings(KEY), store)
    a.start()
    assert store.keys[0].wrapped.startswith("e:") and store.keys[0].wrapped_by == "config:"
    with pytest.raises(RuntimeError, match="cannot be opened"):
        KeyRing(settings(base64.b64encode(b"z" * 32).decode()), store).start()


def test_locking_with_another_key_leaves_the_data() -> None:
    store = Store()
    a = started(store, settings())
    sealed = a.cipher.encrypt("data")
    monkey = KeyRing(settings(), store, kms)
    monkey._s = monkey._s.model_copy(update={"wrap": "aws", "wrap_key": "second"})
    assert monkey.rewrap() == 1 and store.keys[0].wrapped_by == "aws:second"
    assert started(store, settings()).cipher.decrypt(sealed) == "data"


@pytest.mark.parametrize("breaks", ["wrap", "unwrap"])
def test_a_kms_that_does_not_answer_stops_the_start(breaks: str) -> None:
    class Down(Kms):
        def wrap(self, key: bytes) -> tuple[str, str]:
            if breaks == "wrap":
                raise ConnectionError("no route")
            return super().wrap(key)

        def unwrap(self, wrapped: str) -> bytes:
            raise PermissionError("not allowed to decrypt")

    store = Store()
    with pytest.raises(RuntimeError, match=r"encryption keys cannot be opened .*(no route|not allowed)"):
        started(store, settings(KEY), lambda _, key: Down(key))
    assert not store.keys  # nothing that later could not be opened


async def test_a_running_process_keeps_its_keys_when_the_store_is_away(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    store = Store()
    a = started(store, settings(refresh_seconds=0.01, activate_after_seconds=1))
    monkeypatch.setattr(ring.log, "exception", lambda *_: seen.append(1))
    seen: list[int] = []
    monkeypatch.setattr(store, "all", lambda: 1 / 0)
    watching = asyncio.create_task(a.watch())
    while len(seen) < 2:
        await asyncio.sleep(0.01)
    watching.cancel()
    assert a.cipher.decrypt(a.cipher.encrypt("x")) == "x"


@pytest.mark.parametrize(
    ("keys", "message"),
    [
        ({"store": "config", "wrap_key": "x"}, "locks stored keys"),
        ({"wrap": "vault"}, "wrap_key must name"),
        ({"refresh_seconds": 200}, "at least twice"),
    ],
)
def test_settings_that_cannot_be_meant_are_refused(keys: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        settings(**keys)
