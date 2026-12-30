"""Builds Pydantic AI models from configuration.

Addresses are always explicit: otherwise variables such as OPENAI_BASE_URL could redirect user data.
Packages load on first use, so only the ones of the configured providers have to be installed.
"""

from __future__ import annotations

from typing import Any, cast

from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings as RequestSettings
from pydantic_ai.settings import ThinkingEffort

from wallet_assistant.adapters.extras import needs
from wallet_assistant.config.settings import OPENAI_COMPATIBLE, ModelSettings

EXTRAS = {"google_genai": "google", "bedrock": "bedrock"}


def build_model(
    s: ModelSettings, temperature: float | None = None, thinking: ThinkingEffort | None = None
) -> Model:
    settings = RequestSettings(max_tokens=s.max_tokens)
    if temperature is not None:  # some models reject the parameter, so it is only sent when configured
        settings["temperature"] = temperature
    if thinking:
        settings["thinking"] = thinking
    with needs(f"the {s.provider} provider", EXTRAS.get(s.provider)):
        if s.provider == "fake":
            from wallet_assistant.adapters.llm.fake import ScriptedChatModel

            return ScriptedChatModel()
        if s.provider == "anthropic":
            return _anthropic(s, settings)
        if s.provider == "google_genai":
            return _google(s, settings)
        if s.provider == "bedrock":
            return _bedrock(s, settings)
        return _openai(s, settings)


def _key(s: ModelSettings) -> str | None:
    return s.api_key.get_secret_value() if s.api_key else None


def _openai(s: ModelSettings, settings: RequestSettings) -> Model:
    from openai import AsyncAzureOpenAI, AsyncOpenAI
    from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel, OpenAIResponsesModelSettings
    from pydantic_ai.profiles.openai import OpenAIModelProfile
    from pydantic_ai.providers.openai import OpenAIProvider

    options: Any = {"timeout": s.timeout, "max_retries": s.max_retries}
    if s.provider == "azure_openai":
        client: AsyncOpenAI = AsyncAzureOpenAI(
            azure_endpoint=s.base_url or "",
            api_key=_key(s),
            api_version=s.api_version or "2024-10-21",
            **options,
        )
    else:
        # vLLM, LiteLLM, Ollama and most hosted providers speak the chat completions API.
        local = "http://localhost:11434/v1" if s.provider == "ollama" else "https://api.openai.com/v1"
        address = s.base_url or OPENAI_COMPATIBLE.get(s.provider, local)
        if s.provider == "ollama" and not address.rstrip("/").endswith("/v1"):
            address = address.rstrip("/") + "/v1"
        client = AsyncOpenAI(
            base_url=address, api_key=_key(s) or (None if s.provider == "openai" else "not-needed"), **options
        )
    # Everybody but OpenAI itself knows the older `max_tokens` parameter.
    own = s.provider in ("openai", "azure_openai")
    profile = (
        OpenAIModelProfile() if own else OpenAIModelProfile(openai_chat_supports_max_completion_tokens=False)
    )
    if (
        "thinking" in settings
    ):  # without this the level is dropped silently for every name the library does not know
        profile["supports_thinking"] = True
    if s.uses_responses_api:
        # OpenAI keeps nothing. Reasoning is not sent back either: agent_runtime/model.py rebuilds messages from text and calls.
        stateless = OpenAIResponsesModelSettings(**cast(Any, settings), openai_store=False)
        return OpenAIResponsesModel(
            s.model,
            provider=OpenAIProvider(openai_client=client),
            profile=profile or None,
            settings=stateless,
        )
    return OpenAIChatModel(
        s.model, provider=OpenAIProvider(openai_client=client), profile=profile or None, settings=settings
    )


def _anthropic(s: ModelSettings, settings: RequestSettings) -> Model:
    from anthropic import AsyncAnthropic
    from pydantic_ai.models.anthropic import AnthropicModel, AnthropicModelSettings
    from pydantic_ai.providers.anthropic import AnthropicProvider

    client = AsyncAnthropic(
        api_key=_key(s), base_url=s.base_url or "https://api.anthropic.com", timeout=s.timeout, max_retries=s.max_retries
    )  # fmt: skip
    # Anthropic caches the unchanged start of a request when asked to; that makes long chats cheaper.
    own = AnthropicModelSettings(**cast(Any, settings), anthropic_cache=s.prompt_caching)
    return AnthropicModel(s.model, provider=AnthropicProvider(anthropic_client=client), settings=own)


def _google(s: ModelSettings, settings: RequestSettings) -> Model:
    from google.genai import Client  # pyright: ignore[reportMissingImports]
    from google.genai.types import HttpOptions, HttpRetryOptions  # pyright: ignore[reportMissingImports]
    from pydantic_ai.models.google import GoogleModel
    from pydantic_ai.providers.google import GoogleProvider

    options = HttpOptions(
        base_url=s.base_url or "https://generativelanguage.googleapis.com",
        timeout=int(s.timeout * 1000),
        retry_options=HttpRetryOptions(attempts=s.max_retries + 1),
    )
    client = Client(vertexai=False, api_key=_key(s), http_options=options)
    return GoogleModel(s.model, provider=GoogleProvider(client=client), settings=settings)


def _bedrock(s: ModelSettings, settings: RequestSettings) -> Model:
    """Credentials come from the usual AWS places: environment, profile or role."""
    import boto3  # pyright: ignore[reportMissingImports]
    from botocore.config import Config  # pyright: ignore[reportMissingImports]
    from pydantic_ai.models.bedrock import BedrockConverseModel
    from pydantic_ai.providers.bedrock import BedrockProvider

    config = Config(read_timeout=s.timeout, retries={"max_attempts": s.max_retries + 1})
    client = boto3.client("bedrock-runtime", region_name=s.region, endpoint_url=s.base_url, config=config)
    return BedrockConverseModel(s.model, provider=BedrockProvider(bedrock_client=client), settings=settings)
