"""Images in messages. A message holds references only; the bytes have a table of their own and join what the model is sent."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from wallet_assistant.application.ports import UnitOfWork, UowFactory
from wallet_assistant.application.runs import user_of
from wallet_assistant.domain.errors import BadRequest, NotFound, PayloadTooLarge, ValidationFailed
from wallet_assistant.domain.models import Image, Principal, now

KINDS = ("image/png", "image/jpeg", "image/gif", "image/webp")
UNUSED = timedelta(hours=24)


def kind_of(data: bytes) -> str:
    """From the content, because a name or a header can say anything."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    raise ValidationFailed(f"this is not an image the models read; use {', '.join(KINDS)}")


def from_data_url(url: str) -> bytes:
    head, comma, body = url.partition(",")
    if not (comma and head.startswith("data:") and head.endswith(";base64")):
        raise ValidationFailed("an image is the id of an uploaded one or a data: URL with base64")
    try:
        return base64.b64decode(body, validate=True)
    except binascii.Error:
        raise ValidationFailed("the image is not valid base64") from None


class ImageService:
    def __init__(self, uow: UowFactory, settings: Callable[[], Any]) -> None:
        """`settings` answers with all settings; they may change while the application runs."""
        self._uow, self._settings = uow, settings

    def _made(self, user: str, data: bytes, thread_id: str | None = None) -> Image:
        s = self._settings()
        if not s.features.images:
            raise BadRequest("images are not accepted here; features.images turns them on")
        if len(data) > s.images.max_mb * 2**20:
            raise PayloadTooLarge(f"an image can have {s.images.max_mb:g} MB")
        return Image(user, kind_of(data), len(data), base64.b64encode(data).decode(), thread_id)

    async def add(self, principal: Principal, data: bytes) -> Image:
        """Belongs to nothing until a message names it."""
        image = self._made(user_of(principal), data)
        async with self._uow() as uow:
            await uow.images.add(image)
            await uow.commit()
        return image

    async def get(self, principal: Principal, image_id: str) -> tuple[Image, bytes]:
        async with self._uow() as uow:
            image = await uow.images.get(image_id, user_id=user_of(principal))
        if not image:
            raise NotFound("image not found")
        return image, base64.b64decode(image.data)

    async def attach(
        self, uow: UnitOfWork, user: str, thread_id: str, messages: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        """The messages with a reference in place of each id and data: URL. From now on the images live as long as the conversation."""
        out = []
        for message in messages:
            refs = []
            for given in message.get("images") or []:
                if given.startswith("data:"):
                    image = await uow.images.add(self._made(user, from_data_url(given), thread_id))
                else:
                    found = await uow.images.get(given, user_id=user)
                    if not found:
                        raise ValidationFailed(f"there is no image {given[:64]}")
                    if found.thread_id not in (None, thread_id):
                        raise ValidationFailed(
                            "an image belongs to one conversation; upload it again for another one"
                        )
                    image = (
                        found
                        if found.thread_id
                        else await uow.images.cas(given, {"user_id": user}, thread_id=thread_id) or found
                    )
                refs.append({"id": image.id, "content_type": image.content_type})
            rest = {k: v for k, v in message.items() if k != "images"}
            out.append({**rest, "images": refs} if refs else rest)
        return out

    async def load(self, user: str, image_id: str) -> bytes | None:
        async with self._uow() as uow:
            image = await uow.images.get(image_id, user_id=user)
        return base64.b64decode(image.data) if image else None

    async def cleanup(self) -> None:
        """Uploads that no message ever named."""
        async with self._uow() as uow:
            await uow.images.delete(thread_id=None, created_at__lt=now() - UNUSED)
            await uow.commit()
