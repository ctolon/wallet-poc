"""One question to a model from outside an agent: no tools, no history, no guardrails, and nothing of it in the stream of the run."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Literal

from pydantic_ai.messages import InstructionPart, ModelMessage, ModelRequest, ModelResponse, TextPart
from pydantic_ai.models import ModelRequestParameters

from wallet_assistant.adapters.llm.factory import build_model
from wallet_assistant.config.settings import ModelSettings


@dataclass(frozen=True)
class Said:
    text: str
    input_tokens: int
    output_tokens: int


Ask = Callable[[str, list[tuple[Literal["user", "assistant"], str]]], Awaitable[Said]]
"""The instructions, which may be empty, and the messages."""


def asker(settings: ModelSettings) -> Ask:
    model = build_model(settings)

    async def ask(instructions: str, messages: list[tuple[Literal["user", "assistant"], str]]) -> Said:
        sent: list[ModelMessage] = [
            ModelRequest.user_text_prompt(text) if role == "user" else ModelResponse([TextPart(text)])
            for role, text in messages
        ]
        given = ModelRequestParameters(
            instruction_parts=[InstructionPart(content=instructions)] if instructions else None
        )
        async with model.request_stream(sent, None, given) as stream:
            async for _ in stream:
                pass
            reply = stream.get()
        text = "".join(p.content for p in reply.parts if isinstance(p, TextPart))
        return Said(text, reply.usage.input_tokens, reply.usage.output_tokens)

    return ask
