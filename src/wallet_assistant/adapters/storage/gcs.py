from __future__ import annotations

import asyncio
from contextlib import suppress

from google.api_core.exceptions import Conflict
from google.api_core.exceptions import NotFound as Missing
from google.auth.credentials import AnonymousCredentials
from google.cloud import storage

from wallet_assistant.config.settings import StorageSettings
from wallet_assistant.domain.errors import NotFound


class GcsStorage:
    """Google Cloud Storage with the application default credentials. `storage.endpoint_url` is for an emulator."""

    def __init__(self, settings: StorageSettings) -> None:
        self._s = settings

    async def start(self) -> None:
        if url := self._s.endpoint_url:
            self._client = storage.Client(
                project="local", credentials=AnonymousCredentials(), client_options={"api_endpoint": url}
            )
        else:
            self._client = await asyncio.to_thread(storage.Client)
        self._bucket = self._client.bucket(self._s.bucket)
        if not await asyncio.to_thread(self._bucket.exists):
            with suppress(Conflict):  # another process was faster
                await asyncio.to_thread(self._client.create_bucket, self._s.bucket)

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(self._bucket.blob(key).upload_from_string, data, content_type=content_type)

    async def get(self, key: str) -> bytes:
        try:
            return await asyncio.to_thread(self._bucket.blob(key).download_as_bytes)
        except Missing:
            raise NotFound("object not found") from None

    async def delete(self, key: str) -> None:
        with suppress(Missing):
            await asyncio.to_thread(self._bucket.blob(key).delete)

    async def ping(self) -> None:
        if not await asyncio.to_thread(self._bucket.exists):
            raise ConnectionError(f"bucket {self._s.bucket} does not exist")

    async def close(self) -> None:
        await asyncio.to_thread(self._client.close)
