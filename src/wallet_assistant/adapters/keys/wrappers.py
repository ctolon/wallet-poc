"""Services that lock the data keys: a KMS, or a key of the configuration. Each needs the right to encrypt and to decrypt.

The data keys travel, never the data. Libraries are blocking and rarely used, so callers put them into a thread.
"""

from __future__ import annotations

import base64
from collections.abc import Callable

from wallet_assistant.adapters.extras import needs
from wallet_assistant.adapters.persistence.crypto import Cipher
from wallet_assistant.application.ports import KeyWrapper
from wallet_assistant.config.settings import Settings


class ConfigKey:
    """`security.encryption_key`. The old ones still open."""

    def __init__(self, s: Settings, key: str) -> None:
        self._cipher = Cipher.of(s.security)
        if not self._cipher.name:
            raise RuntimeError("security.keys.wrap is config, which needs security.encryption_key")

    def wrap(self, key: bytes) -> tuple[str, str]:
        return self._cipher.encrypt(base64.b64encode(key).decode()), ""

    def unwrap(self, wrapped: str) -> bytes:
        return base64.b64decode(self._cipher.decrypt(wrapped))


class AwsKms:
    """`wrap_key` is the id, ARN or alias of a symmetric key. Region and credentials are those of `aws_secrets`."""

    def __init__(self, s: Settings, key: str) -> None:
        import boto3
        from botocore.config import Config

        config = Config(
            connect_timeout=s.security.keys.timeout,
            read_timeout=s.security.keys.timeout,
            retries={"mode": "standard"},
        )
        self._key = key
        self._client = boto3.client(
            "kms",
            region_name=s.aws_secrets.region,
            endpoint_url=s.security.keys.endpoint_url or s.aws_secrets.endpoint_url,
            config=config,
        )

    def wrap(self, key: bytes) -> tuple[str, str]:
        reply = self._client.encrypt(KeyId=self._key, Plaintext=key)
        return base64.b64encode(reply["CiphertextBlob"]).decode(), reply[
            "KeyId"
        ]  # an alias may later name another key

    def unwrap(self, wrapped: str) -> bytes:
        return self._client.decrypt(KeyId=self._key, CiphertextBlob=base64.b64decode(wrapped))["Plaintext"]


class AzureKeyVault:
    """`wrap_key` is the name of an RSA key in the vault of `azure_secrets.url`, or the whole address of a key."""

    def __init__(self, s: Settings, key: str) -> None:
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.keys import KeyClient
        from azure.keyvault.keys.crypto import CryptographyClient

        seconds = s.security.keys.timeout
        who, limits = DefaultAzureCredential(), {"connection_timeout": seconds, "read_timeout": seconds}
        if not key.startswith("https://"):
            if not s.azure_secrets.url:
                raise RuntimeError(
                    "security.keys.wrap is azure, which needs azure_secrets.url or the address of the key in wrap_key"
                )
            found = KeyClient(s.azure_secrets.url, who, **limits).get_key(key).id
            if not found:
                raise RuntimeError(f"Key Vault has no id for the key {key}")
            key = found
        self._client = CryptographyClient(key, who, **limits)

    def wrap(self, key: bytes) -> tuple[str, str]:
        from azure.keyvault.keys.crypto import KeyWrapAlgorithm

        reply = self._client.wrap_key(KeyWrapAlgorithm.rsa_oaep_256, key)
        return base64.b64encode(
            reply.encrypted_key
        ).decode(), reply.key_id or ""  # with the version, which opening needs

    def unwrap(self, wrapped: str) -> bytes:
        from azure.keyvault.keys.crypto import KeyWrapAlgorithm

        return self._client.unwrap_key(KeyWrapAlgorithm.rsa_oaep_256, base64.b64decode(wrapped)).key


class GcpKms:
    """`wrap_key` is projects/<id>/locations/<place>/keyRings/<ring>/cryptoKeys/<key>."""

    def __init__(self, s: Settings, key: str) -> None:
        from google.cloud.kms_v1 import KeyManagementServiceClient

        self._key, self._client, self._seconds = key, KeyManagementServiceClient(), s.security.keys.timeout

    def wrap(self, key: bytes) -> tuple[str, str]:
        reply = self._client.encrypt(name=self._key, plaintext=key, timeout=self._seconds)
        return base64.b64encode(reply.ciphertext).decode(), self._key

    def unwrap(self, wrapped: str) -> bytes:
        return self._client.decrypt(
            name=self._key, ciphertext=base64.b64decode(wrapped), timeout=self._seconds
        ).plaintext


class VaultTransit:
    """`wrap_key` is the name of a key in the transit engine. Address and token are those of `vault`."""

    def __init__(self, s: Settings, key: str) -> None:
        import hvac

        if not s.vault.url or not s.vault.token:
            raise RuntimeError("security.keys.wrap is vault, which needs vault.url and vault.token")
        client = hvac.Client(
            url=s.vault.url, token=s.vault.token.get_secret_value(), timeout=int(s.vault.timeout)
        )
        self._key, self._mount, self._transit = key, s.vault.transit_mount, client.secrets.transit

    def wrap(self, key: bytes) -> tuple[str, str]:
        reply = self._transit.encrypt_data(
            self._key, plaintext=base64.b64encode(key).decode(), mount_point=self._mount
        )
        return reply["data"]["ciphertext"], self._key

    def unwrap(self, wrapped: str) -> bytes:
        reply = self._transit.decrypt_data(self._key, ciphertext=wrapped, mount_point=self._mount)
        return base64.b64decode(reply["data"]["plaintext"])


WRAPPERS: dict[
    str, tuple[Callable[[Settings, str], KeyWrapper], str | None]
] = {  # and the extra with its package
    "config": (ConfigKey, None),
    "aws": (AwsKms, "aws"),
    "azure": (AzureKeyVault, "azure_secrets"),
    "gcp": (GcpKms, "gcp_secrets"),
    "vault": (VaultTransit, "vault"),
}


def wrapper(s: Settings, kind: str, key: str) -> KeyWrapper:
    if kind not in WRAPPERS:
        raise RuntimeError(f"'{kind}' cannot lock keys in this project; there is: {', '.join(WRAPPERS)}")
    make, extra = WRAPPERS[kind]
    with needs(f"security.keys.wrap '{kind}'", extra):
        return make(s, key)
