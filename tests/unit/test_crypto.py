"""Keys that name themselves, so that they can be changed."""

from __future__ import annotations

import base64

import pytest

from wallet_assistant.adapters.persistence.crypto import Cipher

A, B = (base64.b64encode(c * 32).decode() for c in (b"a", b"b"))


def test_the_first_key_encrypts_and_all_decrypt() -> None:
    old, both, new = Cipher(A), Cipher(B, [A]), Cipher(B)
    value, data = {"text": "ü", "n": 1}, b"\x00bytes"
    assert both.decrypt(old.encrypt(value)) == value == new.decrypt(both.encrypt(value))
    assert both.unseal(old.seal(data)) == data == new.unseal(both.seal(data))
    assert "ü" not in old.encrypt(value) and data not in old.seal(data)
    assert (
        both.is_current(new.seal(data)) and not both.is_current(old.seal(data)) and not both.is_current(data)
    )
    for unreadable in (
        lambda: new.decrypt(old.encrypt(value)),
        lambda: new.unseal(old.seal(data)),
        lambda: Cipher("").decrypt(old.encrypt(1)),
    ):
        with pytest.raises(ValueError, match="old_encryption_keys"):
            unreadable()


def test_without_a_key_nothing_changes_and_later_it_is_still_readable() -> None:
    none = Cipher("")
    assert (
        none.seal(b"x") == b"x"
        and Cipher(A).unseal(b"x") == b"x"
        and Cipher(A).decrypt(none.encrypt("x")) == "x"
    )
    with pytest.raises(ValueError, match="32 bytes"):
        Cipher(base64.b64encode(b"short").decode())
