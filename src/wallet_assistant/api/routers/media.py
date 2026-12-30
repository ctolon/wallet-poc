"""Images for messages, speech to text and text to speech. The audio paths follow OpenAI's."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from fastapi.responses import StreamingResponse

from wallet_assistant.api.deps import C, require, run_limit
from wallet_assistant.api.schemas import ImageOut, SpeechRequest, Transcription
from wallet_assistant.domain.errors import PayloadTooLarge
from wallet_assistant.domain.models import Principal, Scope

images_router = APIRouter(prefix="/v1/images", tags=["images"])
audio_router = APIRouter(prefix="/v1/audio", tags=["audio"], dependencies=[Depends(run_limit)])
Chat = Annotated[Principal, require(Scope.CHAT)]
AUDIO = {
    "mp3": "audio/mpeg",
    "opus": "audio/ogg",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "wav": "audio/wav",
}


async def _all_of(file: UploadFile, max_mb: float) -> bytes:
    most = int(max_mb * 2**20)
    if len(data := await file.read(most + 1)) > most:
        raise PayloadTooLarge(f"the file can have {max_mb:g} MB")
    return data


@images_router.post("", response_model=ImageOut, status_code=201)
async def upload(c: C, p: Chat, file: Annotated[UploadFile, File()]) -> dict[str, Any]:
    """Name its id in `images` of a message within a day; then it stays as long as the conversation."""
    image = await c.images.add(p, await _all_of(file, c.settings.images.max_mb))
    return {k: getattr(image, k) for k in ("id", "content_type", "size", "created_at")}


@images_router.get("/{image_id}")
async def download(image_id: str, c: C, p: Chat) -> Response:
    image, data = await c.images.get(p, image_id)
    return Response(data, media_type=image.content_type, headers={"X-Content-Type-Options": "nosniff"})


@audio_router.post("/transcriptions", response_model=Transcription)
async def transcribe(
    c: C,
    p: Chat,
    file: Annotated[UploadFile, File()],
    language: Annotated[str | None, Form(max_length=20)] = None,
) -> dict[str, str]:
    """What was said. Other fields that OpenAI's clients send are ignored: the model is a setting."""
    data = await _all_of(file, c.settings.speech.transcription.max_mb)
    return {"text": await c.speech.transcribe(file.filename or "", data, file.content_type, language)}


@audio_router.post("/speech", response_class=StreamingResponse)
async def speak(body: SpeechRequest, c: C, p: Chat) -> Response:
    """The text as audio, sent while it is made."""
    format = body.response_format or c.settings.speech.synthesis.format
    return StreamingResponse(await c.speech.speak(body.input, body.voice, format), media_type=AUDIO[format])
