"""Resolves secret references in the configuration.

`env:NAME`, `file:/run/secrets/name`, `vault:path#field`, `aws:name#field`, `azure:name#field` and `gcp:name#field` are
looked up, as far as the project includes the store; any other value is used as it is. `#field` picks a field of a JSON secret.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, SecretStr

from wallet_assistant.adapters.extras import needs
from wallet_assistant.adapters.tls import trust
from wallet_assistant.config.settings import (
    AwsSecretsSettings,
    AzureSecretsSettings,
    GcpSecretsSettings,
    Settings,
    VaultSettings,
)

EXTRAS = {"vault": "vault", "aws": "aws", "azure": "azure_secrets", "gcp": "gcp_secrets"}


class EnvSecrets:
    async def get(self, reference: str) -> str:
        if reference not in os.environ:
            raise RuntimeError(f"environment variable {reference} is not set")
        return os.environ[reference]


class FileSecrets:
    async def get(self, reference: str) -> str:
        return (await asyncio.to_thread(Path(reference).read_text)).strip()


def _field(name: str, value: str, key: str) -> str:
    if not key:
        return value
    data = json.loads(value)
    if key not in data:
        raise RuntimeError(f"secret {name} has no field '{key}'")
    return data[key]


class VaultSecrets:
    """HashiCorp Vault KV version 2."""

    def __init__(self, settings: VaultSettings) -> None:
        import hvac

        if not settings.url or not settings.token:
            raise RuntimeError("a vault: secret is configured but vault.url or vault.token is missing")
        self._mount = settings.mount
        self._client = hvac.Client(
            url=settings.url, token=settings.token.get_secret_value(), timeout=int(settings.timeout)
        )

    async def get(self, reference: str) -> str:
        path, _, key = reference.partition("#")
        reply = await asyncio.to_thread(
            self._client.secrets.kv.v2.read_secret_version,
            path=path,
            mount_point=self._mount,
            raise_on_deleted_version=True,
        )
        data = reply["data"]["data"]
        if key not in data:
            raise RuntimeError(f"vault secret {path} has no field '{key}'")
        return data[key]


class AwsSecrets:
    """AWS Secrets Manager."""

    def __init__(self, settings: AwsSecretsSettings) -> None:
        import boto3

        self._client = boto3.client(
            "secretsmanager", region_name=settings.region, endpoint_url=settings.endpoint_url
        )

    async def get(self, reference: str) -> str:
        name, _, key = reference.partition("#")
        reply = await asyncio.to_thread(self._client.get_secret_value, SecretId=name)
        return _field(name, reply["SecretString"], key)


class AzureSecrets:
    """Azure Key Vault."""

    def __init__(self, settings: AzureSecretsSettings) -> None:
        from azure.identity import DefaultAzureCredential
        from azure.keyvault.secrets import SecretClient

        if not settings.url:
            raise RuntimeError("an azure: secret is configured but azure_secrets.url is missing")
        self._client = SecretClient(settings.url, DefaultAzureCredential())

    async def get(self, reference: str) -> str:
        name, _, key = reference.partition("#")
        return _field(name, (await asyncio.to_thread(self._client.get_secret, name)).value or "", key)


class GcpSecrets:
    """Google Secret Manager. Reads the latest version."""

    def __init__(self, settings: GcpSecretsSettings) -> None:
        from google.cloud.secretmanager_v1 import SecretManagerServiceClient

        if not settings.project:
            raise RuntimeError("a gcp: secret is configured but gcp_secrets.project is missing")
        self._project, self._client = settings.project, SecretManagerServiceClient()

    async def get(self, reference: str) -> str:
        name, _, key = reference.partition("#")
        path = f"projects/{self._project}/secrets/{name}/versions/latest"
        reply = await asyncio.to_thread(self._client.access_secret_version, name=path)
        return _field(name, reply.payload.data.decode(), key)


async def resolve_secrets(settings: Settings) -> Settings:
    """Replace every secret reference with its value. The token of a secret store may itself use env: or file:."""
    if settings.tls.ca_file:  # here, because every command comes by before its first connection
        trust(settings.tls.ca_file)
    stores: dict[str, Any] = {
        "env": EnvSecrets,
        "file": FileSecrets,
        "vault": lambda: VaultSecrets(settings.vault),
        "aws": lambda: AwsSecrets(settings.aws_secrets),
        "azure": lambda: AzureSecrets(settings.azure_secrets),
        "gcp": lambda: GcpSecrets(settings.gcp_secrets),
    }
    open_: dict[str, Any] = {}

    async def lookup(value: str) -> str:
        scheme, sep, reference = value.partition(":")
        if not sep or scheme not in stores:
            return value
        if scheme not in open_:
            with needs(f"a secret in {scheme}:", EXTRAS.get(scheme)):
                open_[scheme] = stores[scheme]()
        return await open_[scheme].get(reference)

    async def walk(node: Any) -> Any:
        if isinstance(node, SecretStr):
            return SecretStr(await lookup(node.get_secret_value()))
        if isinstance(node, dict):
            return {k: await walk(v) for k, v in node.items()}
        if isinstance(node, list):
            return [await walk(v) for v in node]
        if isinstance(node, BaseModel):
            return node.model_copy(
                update={name: await walk(getattr(node, name)) for name in type(node).model_fields}
            )
        return node

    settings = settings.model_copy(update={"vault": await walk(settings.vault)})
    return await walk(settings)
