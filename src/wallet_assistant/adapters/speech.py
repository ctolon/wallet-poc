"""Speech to text and text to speech, over the audio API of OpenAI, which many servers offer: Speaches, vLLM, LiteLLM, Kokoro, Groq."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx
from pydantic import SecretStr

from wallet_assistant.config.settings import SpeechSettings
from wallet_assistant.domain.errors import PayloadTooLarge, Unavailable, ValidationFailed
from wallet_assistant.domain.pii import redact


def _client(base_url: str, api_key: SecretStr | None, timeout: float) -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {api_key.get_secret_value()}"} if api_key else {}
    return httpx.AsyncClient(base_url=base_url.rstrip("/") + "/", headers=headers, timeout=timeout)


class HttpSpeech:
    def __init__(self, settings: SpeechSettings) -> None:
        self._in, self._out = settings.transcription, settings.synthesis
        self._listening = (
            _client(self._in.base_url, self._in.api_key, self._in.timeout) if self._in.base_url else None
        )
        self._speaking = (
            _client(self._out.base_url, self._out.api_key, self._out.timeout) if self._out.base_url else None
        )

    @property
    def listens(self) -> bool:
        return self._listening is not None

    @property
    def speaks(self) -> bool:
        return self._speaking is not None

    async def transcribe(
        self, name: str, data: bytes, content_type: str | None = None, language: str | None = None
    ) -> str:
        if not self._listening:
            raise ValidationFailed(
                "speech is not understood here; speech.transcription.base_url names a service"
            )
        if len(data) > self._in.max_mb * 2**20:
            raise PayloadTooLarge(f"a recording can have {self._in.max_mb:g} MB")
        form: dict[str, Any] = {"response_format": "json"} | (
            {"model": self._in.model} if self._in.model else {}
        )
        if spoken := language or self._in.language:
            form["languages[]" if self._in.model.startswith("gpt-transcribe") else "language"] = spoken
        file = (name or "audio.webm", data, content_type or "application/octet-stream")
        answer = await self._send(
            self._listening,
            self._listening.build_request("POST", "audio/transcriptions", data=form, files={"file": file}),
        )
        await answer.aread()
        return str(answer.json()["text"]).strip()

    async def speak(
        self, text: str, voice: str | None = None, format: str | None = None
    ) -> AsyncIterator[bytes]:
        if not self._speaking:
            raise ValidationFailed("nothing is read aloud here; speech.synthesis.base_url names a service")
        if len(text) > self._out.max_chars:
            raise ValidationFailed(f"a text to read aloud can have {self._out.max_chars} characters")
        body = {
            "model": self._out.model, "voice": voice or self._out.voice, "response_format": format or self._out.format,
            "input": redact(text) if self._out.external else text,
        }  # fmt: skip
        answer = await self._send(
            self._speaking,
            self._speaking.build_request("POST", "audio/speech", json={k: v for k, v in body.items() if v}),
        )

        async def pieces() -> AsyncIterator[bytes]:
            try:
                async for piece in answer.aiter_bytes():
                    yield piece
            finally:
                await answer.aclose()

        return pieces()

    @staticmethod
    async def _send(client: httpx.AsyncClient, request: httpx.Request) -> httpx.Response:
        try:
            answer = await client.send(request, stream=True)
        except httpx.HTTPError as e:
            raise Unavailable(f"the speech service did not answer ({type(e).__name__})") from e
        if answer.is_success:
            return answer
        await answer.aclose()
        if answer.status_code in (400, 413, 415, 422):
            raise ValidationFailed(f"the speech service refused this input ({answer.status_code})")
        raise Unavailable(f"the speech service answered {answer.status_code}")

    async def close(self) -> None:
        for client in (self._listening, self._speaking):
            if client:
                await client.aclose()
