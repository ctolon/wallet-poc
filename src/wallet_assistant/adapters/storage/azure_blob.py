from __future__ import annotations

from contextlib import suppress

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import BlobServiceClient

from wallet_assistant.config.settings import StorageSettings
from wallet_assistant.domain.errors import NotFound


class AzureBlobStorage:
    def __init__(self, settings: StorageSettings) -> None:
        if not settings.connection_string:
            raise RuntimeError("storage.connection_string is required for azure_blob")
        self._service = BlobServiceClient.from_connection_string(
            settings.connection_string.get_secret_value()
        )
        self._container = self._service.get_container_client(settings.bucket)

    async def start(self) -> None:
        with suppress(ResourceExistsError):
            await self._container.create_container()

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        settings = ContentSettings(content_type=content_type)
        await self._container.upload_blob(key, data, overwrite=True, content_settings=settings)

    async def get(self, key: str) -> bytes:
        try:
            return await (await self._container.download_blob(key)).readall()
        except ResourceNotFoundError:
            raise NotFound("object not found") from None

    async def delete(self, key: str) -> None:
        with suppress(ResourceNotFoundError):
            await self._container.delete_blob(key)

    async def ping(self) -> None:
        await self._container.get_container_properties()

    async def close(self) -> None:
        await self._service.close()
