"""Stored keys with the real services that keep them and that lock them."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any

import pytest

from tests.conftest import KEY
from tests.contract.containers import http_service, mongodb
from wallet_assistant.adapters.keys.ring import KeyRing
from wallet_assistant.config import Settings

pytestmark = [pytest.mark.contract, pytest.mark.timeout(180)]


class Shelf:
    """A store without a server, for the tests that are about the lock."""

    def __init__(self) -> None:
        self.keys: list[Any] = []

    def all(self) -> list[Any]:
        return [*self.keys]

    def add(self, key: Any) -> bool:
        self.keys.append(key)
        return True

    def replace(self, key: Any, wrapped: str, wrapped_by: str) -> bool:
        from dataclasses import replace

        self.keys[self.keys.index(key)] = replace(key, wrapped=wrapped, wrapped_by=wrapped_by)
        return True

    def close(self) -> None: ...


def locks_and_opens(**raw: Any) -> Shelf:
    s, shelf = Settings(_env_file=None, **raw), Shelf()
    first = KeyRing(s, shelf)
    first.start()
    sealed = first.cipher.encrypt("data")
    again = KeyRing(s, shelf)
    again.start()
    assert again.cipher.decrypt(sealed) == "data" and again.rewrap() == 1
    third = KeyRing(s, shelf)
    third.start()
    assert third.cipher.decrypt(sealed) == "data"
    return shelf


def test_mongodb_keeps_the_keys() -> None:
    from wallet_assistant.adapters.keys.mongodb import MongoKeys

    with mongodb() as url:
        raw: Any = {"security": {"encryption_key": KEY, "keys": {"store": "mongodb", "url": url}}}
        s = Settings(_env_file=None, **raw)

        def start(_: int) -> KeyRing:
            ring = KeyRing(s)
            ring.start()
            return ring

        with ThreadPoolExecutor(6) as pool:
            rings = list(pool.map(start, range(6)))
        store = MongoKeys(s)
        (key,) = store.all()
        assert key.active_from.tzinfo and rings[0].cipher.name
        assert rings[1].rewrap() == 1 and store.all()[0].wrapped != key.wrapped
        assert not store.replace(key, "x", "y")  # changed in the meantime
        assert rings[2].new() and [k.number for k in store.all()] == [1, 2]
        sealed = rings[0].cipher.encrypt("data")
        assert start(0).cipher.decrypt(sealed) == "data"
        for r in rings:
            r.close()
        store.close()


def test_vault_transit_locks_the_keys() -> None:
    import hvac

    with http_service(
        "hashicorp/vault:2.2.3",
        8200,
        "/v1/sys/health",
        env={"VAULT_DEV_ROOT_TOKEN_ID": "root"},
        cap_add=["IPC_LOCK"],
    ) as url:
        client = hvac.Client(url=url, token="root")
        client.sys.enable_secrets_engine("transit")
        client.secrets.transit.create_key("wallet_assistant")
        raw: Any = {
            "vault": {"url": url, "token": "root"},
            "security": {"keys": {"store": "database", "wrap": "vault", "wrap_key": "wallet_assistant"}},
        }
        shelf = locks_and_opens(**raw)
        assert shelf.keys[0].wrapped_by == "vault:wallet_assistant" and shelf.keys[0].wrapped.startswith(
            "vault:v1:"
        )
        client.secrets.transit.rotate_key("wallet_assistant")  # what was locked before still opens
        ring = KeyRing(Settings(_env_file=None, **raw), shelf)
        ring.start()
        ring.rewrap()
        assert shelf.keys[0].wrapped.startswith("vault:v2:")
        raw["vault"]["token"] = "wrong"
        with pytest.raises(RuntimeError, match=r"cannot be opened .*Forbidden"):
            KeyRing(Settings(_env_file=None, **raw), shelf).start()


def test_aws_kms_locks_the_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    import boto3

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    with http_service("motoserver/moto:5.2.4", 5000, "/moto-api/") as url:
        kms = boto3.client("kms", region_name="us-east-1", endpoint_url=url)
        arn = kms.create_key()["KeyMetadata"]["Arn"]
        kms.create_alias(AliasName="alias/wallet_assistant", TargetKeyId=arn)
        raw: Any = {
            "security": {
                "keys": {
                    "store": "database",
                    "wrap": "aws",
                    "wrap_key": "alias/wallet_assistant",
                    "endpoint_url": url,
                }
            }
        }
        assert locks_and_opens(**raw).keys[0].wrapped_by == f"aws:{arn}"
        raw["security"]["keys"]["wrap_key"] = "alias/nothing"
        with pytest.raises(RuntimeError, match=r"cannot be opened .*NotFound"):
            KeyRing(Settings(_env_file=None, **raw), Shelf()).start()


def test_azure_key_vault_locks_the_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """There is no emulator: the client works with a key of its own, without the service."""
    from azure.keyvault.keys import JsonWebKey, KeyClient
    from azure.keyvault.keys.crypto import CryptographyClient
    from cryptography.hazmat.primitives.asymmetric import rsa

    numbers = rsa.generate_private_key(65537, 2048).private_numbers()
    parts = {
        "n": numbers.public_numbers.n,
        "e": 65537,
        "d": numbers.d,
        "p": numbers.p,
        "q": numbers.q,
        "dp": numbers.dmp1,
        "dq": numbers.dmq1,
        "qi": numbers.iqmp,
    }
    kid = "https://x.vault.azure.net/keys/wallet_assistant/v1"
    jwk = JsonWebKey(
        kid=kid,
        kty="RSA",
        key_ops=["wrapKey", "unwrapKey"],
        **{k: v.to_bytes((v.bit_length() + 7) // 8, "big") for k, v in parts.items()},
    )
    opened: list[str] = []

    def client(key: str, *_: Any, **__: Any) -> Any:
        opened.append(key)
        return CryptographyClient.from_jwk(jwk)

    monkeypatch.setattr(KeyClient, "get_key", lambda self, name: SimpleNamespace(id=kid))
    monkeypatch.setattr("azure.keyvault.keys.crypto.CryptographyClient", client)
    raw: Any = {
        "azure_secrets": {"url": "https://x.vault.azure.net"},
        "security": {"keys": {"store": "database", "wrap": "azure", "wrap_key": "wallet_assistant"}},
    }
    assert locks_and_opens(**raw).keys[0].wrapped_by == f"azure:{kid}" and set(opened) == {kid}


def test_google_kms_locks_the_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """There is no emulator, so only the client is replaced."""
    name = "projects/p/locations/eu/keyRings/r/cryptoKeys/k"

    class Fake:
        def encrypt(self, *, name: str, plaintext: bytes, timeout: float) -> Any:
            return SimpleNamespace(ciphertext=name.encode() + plaintext)

        def decrypt(self, *, name: str, ciphertext: bytes, timeout: float) -> Any:
            return SimpleNamespace(plaintext=ciphertext.removeprefix(name.encode()))

    monkeypatch.setattr("google.cloud.kms_v1.KeyManagementServiceClient", Fake)
    raw: Any = {"security": {"keys": {"store": "database", "wrap": "gcp", "wrap_key": name}}}
    assert locks_and_opens(**raw).keys[0].wrapped_by == f"gcp:{name}"
