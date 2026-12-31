"""The only model object agents see.

It masks personal data on the way out, restores it on the way back and falls back to the next model on
failure. This sits in the model rather than in a capability, so nothing that calls the model can go around it.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from datetime import datetime
from itertools import count
from typing import Any

from pydantic_ai.messages import (
    BinaryContent,
    ModelMessage,
    ModelResponse,
    ModelResponseStreamEvent,
    PartDeltaEvent,
    PartEndEvent,
    PartStartEvent,
    SystemPromptPart,
    TextContent,
    TextPart,
    TextPartDelta,
    ThinkingPart,
    ThinkingPartDelta,
    ToolCallPart,
    ToolCallPartDelta,
    ToolReturnPart,
    UserPromptPart,
)
from pydantic_ai.models import Model, ModelRequestParameters, StreamedResponse
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.wrapper import WrapperModel
from pydantic_ai.settings import ModelSettings

from wallet_assistant.agent_runtime import trace
from wallet_assistant.agent_runtime.budget import Budget, current_budget
from wallet_assistant.agent_runtime.guards import StreamGuard, current_guard
from wallet_assistant.agent_runtime.images import Ref, Shown, current_images
from wallet_assistant.config.settings import Backoff
from wallet_assistant.domain.pii import PiiVault, StreamUnmasker

current_vault: ContextVar[PiiVault | None] = ContextVar("current_vault", default=None)
kept_reasoning: ContextVar[dict[tuple[str, str], list[Any]] | None] = ContextVar(
    "kept_reasoning", default=None
)
"""What a model thought before a tool call, as its provider sent it, by model and call. Only for the answer being written: a
model writes masked text, so this holds nothing that it may not see, but no other model may get it."""

log = logging.getLogger(__name__)


def _content(value: Any, vault: PiiVault) -> Any:
    if isinstance(value, TextContent):
        return replace(value, content=vault.mask(value.content))
    if isinstance(value, list | tuple):
        return [_content(v, vault) for v in value]
    return vault.map(value, vault.mask)


def _args(part: ToolCallPart, vault: PiiVault | None) -> Any:
    if not vault:
        return part.args
    try:
        return vault.map(part.args_as_dict(raise_if_invalid=True), vault.mask)
    except ValueError:
        return vault.mask(str(part.args))


def _outgoing(
    message: ModelMessage,
    vault: PiiVault | None,
    thoughts: Mapping[tuple[str, str], list[Any]] | None = None,
    model: str = "",
) -> ModelMessage:
    if isinstance(message, ModelResponse):
        # Rebuilt from text and tool calls only: provider-specific parts would leak the originals and
        # break a fallback to another provider.
        parts: list[Any] = []
        for p in message.parts:
            if isinstance(p, TextPart):
                parts.append(TextPart(vault.mask(p.content) if vault else p.content))
            elif isinstance(p, ToolCallPart):
                parts = [*(thoughts or {}).get((model, p.tool_call_id), []), *parts]
                parts.append(ToolCallPart(p.tool_name, _args(p, vault), p.tool_call_id))
        return ModelResponse(parts=parts, timestamp=message.timestamp)
    if not vault:
        return message
    return replace(
        message,
        parts=[
            replace(p, content=_content(p.content, vault)) if hasattr(p, "content") else p  # type: ignore[call-arg]
            for p in message.parts
        ],
        instructions=vault.mask(message.instructions) if message.instructions else None,
    )


class _Listening(PiiVault):
    """Notes which texts would be masked, so that names can be looked for in them first."""

    def __init__(self) -> None:
        super().__init__()
        self.heard: list[str] = []

    def mask(self, text: str) -> str:
        self.heard.append(text)
        return text


def _images_of(content: Any) -> list[Ref]:
    return (
        [ref for x in content if isinstance(x, TextContent) for ref in (x.metadata or {}).get("images", [])]
        if isinstance(content, list)
        else []
    )


def _with_images(message: ModelMessage, shown: Shown) -> ModelMessage:
    """What the runtime noted beside the text becomes part of the message."""
    if isinstance(message, ModelResponse) or not any(
        isinstance(p, UserPromptPart) and _images_of(p.content) for p in message.parts
    ):
        return message
    parts: list[Any] = []
    for p in message.parts:
        if isinstance(p, UserPromptPart) and not isinstance(p.content, str):
            content: list[Any] = []
            for x in p.content:
                refs = _images_of([x])
                content += [x] if getattr(x, "content", True) or not refs else []
                for ref in refs:
                    image = shown.get(ref["id"], "")
                    content.append(
                        image
                        if isinstance(image, str)
                        else BinaryContent(image, media_type=ref["content_type"])
                    )
            parts.append(replace(p, content=content))
        else:
            parts.append(p)
    return replace(message, parts=parts)


def _readable(messages: list[ModelMessage], params: ModelRequestParameters) -> Iterator[tuple[str, str]]:
    if params.instruction_parts:
        yield "system", "\n\n".join(p.content for p in params.instruction_parts)
    for m in messages:
        for p in m.parts:
            if isinstance(p, ToolCallPart):
                yield "assistant", f"{p.tool_name}({p.args_as_json_str()})"
            elif isinstance(p, ToolReturnPart):
                yield "tool", p.model_response_str(wrap_if_error=False)
            elif isinstance(p, UserPromptPart):
                content = [p.content] if isinstance(p.content, str) else p.content
                yield (
                    "user",
                    "\n".join(
                        f"[{x.media_type}]" if isinstance(x, BinaryContent) else str(getattr(x, "content", x))
                        for x in content
                    ),
                )
            elif isinstance(p, TextPart | SystemPromptPart):
                yield "assistant" if isinstance(p, TextPart) else "system", p.content


def _tools(params: ModelRequestParameters) -> Iterator[str]:
    for t in [*params.function_tools, *params.output_tools]:
        yield f"{t.name}{t.description or ''}{t.parameters_json_schema}"


def _new_text(event: Any) -> str:
    match event:
        case PartStartEvent(part=TextPart(content=text) | ThinkingPart(content=text)):
            return text
        case PartDeltaEvent(delta=TextPartDelta(content_delta=text) | ThinkingPartDelta(content_delta=text)):
            return text or ""
        case (
            PartStartEvent(part=ToolCallPart(args=args))
            | PartDeltaEvent(delta=ToolCallPartDelta(args_delta=args))
        ):
            return args if isinstance(args, str) else str(args or "")
    return ""


@dataclass
class _Restored(StreamedResponse):
    """A model's stream with personal data put back, reduced to plain text and tool calls."""

    source: StreamedResponse
    vault: PiiVault | None
    call: trace.ModelCall
    guard: StreamGuard | None = None
    budget: Budget | None = None
    thoughts: dict[tuple[str, str], list[Any]] | None = None
    _open: dict[tuple[str, int], StreamUnmasker] = field(default_factory=dict, init=False)
    _writing: int = field(default=0, init=False)

    def _feed(self, kind: str, index: int, text: str) -> str:
        if not self.vault or not text:
            return text
        return self._open.setdefault((kind, index), StreamUnmasker(self.vault)).feed(text)

    def _call_args(self, index: int, args: Any) -> Any:
        if isinstance(args, dict):
            return self.vault.map(args, self.vault.unmask) if self.vault else args
        return self._feed("args", index, args or "")

    async def _emit(self, kind: str, index: int, text: str) -> list[ModelResponseStreamEvent]:
        if not text:
            return []
        if kind == "text" and self.guard:
            self._writing = index
            text = await self.guard.feed(text)
            return self._text(index, text)
        if kind == "thinking":
            self.call.thought(text)
            return []
        if kind == "text":
            return list(self._parts_manager.handle_text_delta(vendor_part_id=index, content=text))
        return list(self._parts_manager.handle_tool_call_delta_events(vendor_part_id=index, args=text))

    def _text(self, index: int, text: str) -> list[ModelResponseStreamEvent]:
        return list(self._parts_manager.handle_text_delta(vendor_part_id=index, content=text)) if text else []

    async def _finish_text(self) -> list[ModelResponseStreamEvent]:
        """What the guard still holds back. All of the text belongs before a call that follows it."""
        return self._text(self._writing, await self.guard.flush()) if self.guard else []

    async def _map(self, event: Any) -> list[ModelResponseStreamEvent]:
        if isinstance(event, PartStartEvent) and isinstance(event.part, ToolCallPart):
            written = await self._finish_text()
            return written + await self._mapped(event)
        return await self._mapped(event)

    async def _mapped(self, event: Any) -> list[ModelResponseStreamEvent]:
        call = isinstance(getattr(event, "part", None), ToolCallPart) or isinstance(
            getattr(event, "delta", None), ToolCallPartDelta
        )
        if call and self.guard and self.guard.refused:
            return []  # an answer that was refused does nothing any more either
        match event:
            case PartStartEvent(index=i, part=TextPart(content=text)):
                return await self._emit("text", i, self._feed("text", i, text))
            case PartDeltaEvent(index=i, delta=TextPartDelta(content_delta=text)):
                return await self._emit("text", i, self._feed("text", i, text))
            case PartStartEvent(index=i, part=ToolCallPart() as part):
                return list(
                    self._parts_manager.handle_tool_call_delta_events(
                        vendor_part_id=i,
                        tool_name=part.tool_name,
                        args=self._call_args(i, part.args),
                        tool_call_id=part.tool_call_id,
                    )
                )
            case PartDeltaEvent(index=i, delta=ToolCallPartDelta() as delta):
                return list(
                    self._parts_manager.handle_tool_call_delta_events(
                        vendor_part_id=i,
                        tool_name=delta.tool_name_delta,
                        args=self._call_args(i, delta.args_delta) or None,
                        tool_call_id=delta.tool_call_id,
                    )
                )
            case (
                PartStartEvent(index=i, part=ThinkingPart(content=text))
                | PartDeltaEvent(index=i, delta=ThinkingPartDelta(content_delta=text))
            ):
                self.call.thought(self._feed("thinking", i, text or ""))
            case PartEndEvent(index=i):
                return await self._flush(i)
        return []

    async def _flush(self, index: int | None = None) -> list[ModelResponseStreamEvent]:
        done = [k for k in self._open if index is None or k[1] == index]
        return [e for k in done for e in await self._emit(*k, self._open.pop(k).flush())]

    async def _get_event_iterator(self) -> AsyncIterator[ModelResponseStreamEvent]:
        async for event in self.source:
            self._usage = self.source.usage
            if self.budget:
                self.budget.wrote(_new_text(event))
            for e in await self._map(event):
                yield e
        for e in [*await self._flush(), *await self._finish_text()]:
            yield e
        self._usage, self.finish_reason = self.source.usage, self.source.finish_reason
        self.call.finished(self._usage.input_tokens, self._usage.output_tokens)
        if self.budget:
            self.budget.done(self._usage.input_tokens, self._usage.output_tokens)
        if self.thoughts is not None:
            said = self.source.get().parts
            if first := next((x.tool_call_id for x in said if isinstance(x, ToolCallPart)), None):
                self.thoughts[self.model_name, first] = [x for x in said if isinstance(x, ThinkingPart)]

    async def close_stream(self) -> None:
        await self.source.close_stream()

    @property
    def model_name(self) -> str:
        return self.source.model_name

    @property
    def provider_name(self) -> str | None:
        return self.source.provider_name

    @property
    def provider_url(self) -> str | None:
        return self.source.provider_url

    @property
    def timestamp(self) -> datetime:
        return self.source.timestamp


def _broken(e: Exception) -> bool:
    """The connection was lost after the request was accepted. The clients of the providers repeat only what fails before that."""
    return any(
        c.__name__ == "TransportError" and c.__module__.startswith("httpx") for c in type(e).__mro__
    )  # httpx or httpx2


class GuardedModel(WrapperModel):
    def __init__(
        self, wrapped: Model, mask: bool, retries: int, backoff: Backoff, keep_reasoning: bool = False
    ) -> None:
        super().__init__(wrapped)
        self._mask, self._retries, self._backoff, self._keep = mask, retries, backoff, keep_reasoning

    async def request(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
    ) -> ModelResponse:
        async with self.request_stream(messages, model_settings, model_request_parameters) as stream:
            async for _ in stream:
                pass
            return stream.get()

    @asynccontextmanager
    async def request_stream(
        self,
        messages: list[ModelMessage],
        model_settings: ModelSettings | None,
        model_request_parameters: ModelRequestParameters,
        run_context: Any = None,
    ) -> AsyncGenerator[StreamedResponse]:
        vault = (current_vault.get() or PiiVault()) if self._mask else None
        params = model_request_parameters
        if vault:
            listening = _Listening()
            for m in messages:
                _outgoing(m, listening)
            await vault.learn([*listening.heard, *(p.content for p in params.instruction_parts or ())])
        if vault and params.instruction_parts:
            masked = [replace(p, content=vault.mask(p.content)) for p in params.instruction_parts]
            params = replace(params, instruction_parts=masked)
        refs = [
            ref
            for m in messages
            for p in m.parts
            if isinstance(p, UserPromptPart)
            for ref in _images_of(p.content)
        ]
        images = current_images.get()
        shown = await images.shown(refs, self._mask) if images and refs else {}
        thoughts = kept_reasoning.get() if self._keep else None
        outgoing = [_with_images(_outgoing(m, vault, thoughts, self.model_name), shown) for m in messages]
        budget = current_budget.get()
        for attempt in count(1):
            if budget:
                budget.ask([*(text for _, text in _readable(outgoing, params)), *_tools(params)])
            call = trace.ModelCall(
                self.model_name,
                lambda: _readable(outgoing, params),
                lambda: [t.name for t in params.function_tools],
                self._mask,
            )
            guard = run_guard.stream() if (run_guard := current_guard.get()) else None
            answering = False
            try:
                async with self.wrapped.request_stream(
                    outgoing, model_settings, params, run_context
                ) as stream:
                    answering = True
                    yield _Restored(
                        model_request_parameters=model_request_parameters,
                        source=stream,
                        vault=vault,
                        call=call,
                        guard=guard,
                        budget=budget,
                        thoughts=thoughts,
                    )
                return
            except Exception as e:
                call.failed(e)
                if answering or not _broken(e) or attempt > self._retries:
                    raise
                log.warning(
                    "the answer of the model broke off, trying again",
                    extra={"attempt": attempt, "reason": type(e).__name__},
                )
            await asyncio.sleep(self._backoff.wait(attempt))


class AsideModel(WrapperModel):
    """A model that a part of the agent asks, such as a judge or whoever writes the summary. It counts for the limits as well."""

    async def request(self, *args: Any, **kwargs: Any) -> ModelResponse:
        response = await self._asked(*args, **kwargs)
        trace.used(response.usage.input_tokens, response.usage.output_tokens)
        return response

    async def _asked(self, *args: Any, **kwargs: Any) -> ModelResponse:
        return await self.wrapped.request(*args, **kwargs)


def guarded(models: Sequence[tuple[Model, bool, bool]], retries: int, backoff: Backoff) -> Model:
    """Models in order of preference, each with whether its input must be masked and whether it gets its thinking back.

    The next one is tried only until the first text arrives. Switching later would show the user two answers.
    """
    first, *others = [GuardedModel(m, mask, retries, backoff, keep) for m, mask, keep in models]
    return FallbackModel(first, *others, fallback_on=(Exception,)) if others else first
