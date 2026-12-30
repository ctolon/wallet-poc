"""Packages of adapters that are not used may be missing; the ones that are used say how to install them."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from wallet_assistant.adapters.extras import MissingPackage, needs

PROBE = """
import importlib.abc, json, sys

DRIVERS = {"nats", "aiokafka", "aio_pika", "temporalio", "aiobotocore", "boto3", "botocore", "azure", "pymilvus", "pgvector",
           "qdrant_client", "elasticsearch", "opensearchpy", "weaviate", "chromadb", "redisvl", "pymongo", "pinecone", "hvac", "langfuse",
           "pypdf", "docx", "langchain_anthropic", "langchain_google_genai", "langchain_aws", "langchain_ollama", "voyageai", "cohere",
           "docker", "opensandbox", "openshell", "k8s_agent_sandbox", "boxlite", "microsandbox", "e2b", "daytona", "modal", "runloop_api_client"}


class Blocked(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        # Other packages of the google namespace belong to the A2A library.
        if name.split(".")[0] in DRIVERS or name.startswith(("google.cloud", "google.genai", "google.auth")):
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, Blocked())
import wallet_assistant.api.main, wallet_assistant.worker.main, wallet_assistant.bootstrap
from wallet_assistant.adapters.registry import ADAPTERS, load

out = {}
for port, names in ADAPTERS.items():
    for name in names:
        try:
            load(port, name)
            out[f"{port} {name}"] = ""
        except Exception as e:
            out[f"{port} {name}"] = f"{type(e).__name__}: {e}"
print(json.dumps(out))
"""


def test_the_application_starts_without_the_drivers() -> None:
    done = subprocess.run(
        [sys.executable, "-c", PROBE], capture_output=True, text=True, timeout=120, check=False
    )
    assert done.returncode == 0, done.stderr[-3000:]
    found = json.loads(done.stdout.splitlines()[-1])
    assert found["queue memory"] == found["eventbus redis"] == ""
    failed = {k: v for k, v in found.items() if v}
    for name, message in failed.items():
        extra = name.split()[1]
        assert message.startswith("MissingPackage: ") and message.endswith(f"uv sync --extra {extra}"), (
            message
        )


def test_every_named_extra_exists() -> None:
    import tomllib

    from wallet_assistant.adapters.llm import factory
    from wallet_assistant.adapters.registry import ADAPTERS
    from wallet_assistant.adapters.secrets import providers

    known = tomllib.loads(Path("pyproject.toml").read_text())["project"]["optional-dependencies"]
    assert set(providers.EXTRAS.values()) - set(known) <= {"vault", "aws", "azure_secrets", "gcp_secrets"}
    for provider, extra in factory.EXTRAS.items():
        assert extra in known or provider not in Path("deploy/config.yaml").read_text()
    core = {
        "database",
        "postgres",
        "redis",
        "memory",
        "filesystem",
        "hash",
        "openai_compatible",
        "azure_openai",
        "google_genai",
        "bedrock",
        "ollama",
        "cohere",
        "voyageai",
    }
    assert {n for names in ADAPTERS.values() for n in names} - core <= set(known)


def test_only_import_errors_of_others_are_translated() -> None:
    with (
        pytest.raises(MissingPackage, match=r"secrets need|a thing needs .*\(nope\): uv sync --extra x"),
        needs("a thing", "x"),
    ):
        import nope  # type: ignore[import-not-found]  # noqa: F401
    with pytest.raises(ModuleNotFoundError), needs("a thing", "x"):
        import wallet_assistant.nope  # type: ignore[import-not-found]  # noqa: F401
    with pytest.raises(ValueError, match="other"), needs("a thing", "x"):
        raise ValueError("other")


@pytest.mark.parametrize("suffix", ["json", "yaml"])
def test_settings_and_secrets_from_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    from wallet_assistant.config import Settings

    config, secrets = tmp_path / f"config.{suffix}", tmp_path / f"secrets.{suffix}"
    config.write_text(
        json.dumps({"api": {"port": 9001, "max_body_kb": 5}, "auth": {"api_key_pepper": "public"}})
    )
    secrets.write_text(json.dumps({"auth": {"api_key_pepper": "from-secrets"}}))
    monkeypatch.setenv("AGENTBURST_CONFIG", str(config))
    monkeypatch.setenv("AGENTBURST_SECRETS", str(secrets))
    monkeypatch.setenv("API__PORT", "9002")
    s = Settings(_env_file=None)  # type: ignore[call-arg]
    assert (s.api.port, s.api.max_body_kb) == (9002, 5)
    assert s.auth.api_key_pepper.get_secret_value() == "from-secrets" and "from-secrets" not in repr(s)
    monkeypatch.setenv("AGENTBURST_SECRETS", str(tmp_path / "none.json"))
    with pytest.raises(RuntimeError, match="AGENTBURST_SECRETS names a file that does not exist"):
        Settings(_env_file=None)  # type: ignore[call-arg]
