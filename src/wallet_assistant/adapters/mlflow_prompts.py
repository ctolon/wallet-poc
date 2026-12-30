"""Prompts from the MLflow Prompt Registry. An alias such as @production decides which version is used."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import time
from typing import Any

from wallet_assistant.adapters.extras import needs
from wallet_assistant.config.settings import MlflowSettings

log = logging.getLogger(__name__)


class MlflowPrompts:
    """Each prompt becomes a snippet that the prompts of agents take in with `include`."""

    def __init__(self, s: MlflowSettings) -> None:
        # MLflow reads these when it is imported. By itself it would try for minutes and report its use to its makers.
        for name, value in (("MAX_RETRIES", "1"), ("TIMEOUT", str(math.ceil(s.timeout)))):
            os.environ.setdefault(f"MLFLOW_HTTP_REQUEST_{name}", value)
        os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
        os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
        with needs("features.mlflow", "mlflow"):
            from mlflow import MlflowClient
        self._client: Any = MlflowClient(tracking_uri=s.tracking_uri, registry_uri=s.tracking_uri)
        self._s, self._found, self._next = s, dict[str, str](), 0.0
        self.versions: dict[str, str] = {}
        """What is in use, for people."""

    def _load(self) -> tuple[dict[str, str], dict[str, str]]:
        texts, versions = {}, {}
        for name, place in self._s.prompts.items():
            prompt = self._client.load_prompt(f"prompts:/{place}", cache_ttl_seconds=0)
            if not isinstance(prompt.template, str):
                raise RuntimeError(f"the MLflow prompt {place} is a list of messages; only text can be used")
            texts[name], versions[name] = prompt.template, f"{prompt.name} version {prompt.version}"
        return texts, versions

    async def load(self) -> dict[str, str]:
        """Asks again after `refresh_seconds`. While MLflow does not answer, the last ones stay in use."""
        if time.monotonic() < self._next:
            return self._found
        self._next = time.monotonic() + self._s.refresh_seconds
        try:
            async with asyncio.timeout(self._s.timeout):
                found, versions = await asyncio.to_thread(self._load)
        except Exception as e:
            if not self._found:
                self._next = 0
                raise RuntimeError(
                    f"the prompts could not be read from MLflow: {type(e).__name__}: {e}"[:500]
                ) from e
            log.warning(
                "the prompts could not be read from MLflow; the last ones stay",
                extra={"reason": f"{type(e).__name__}: {e}"[:300]},
            )
            return self._found
        if versions != self.versions:
            log.info("prompts from MLflow", extra={"prompts": versions})
        self._found, self.versions = found, versions
        return found
