# Add an adapter

An adapter connects a port, an interface in `src/wallet_assistant/application/ports`, with a real system. The rest of the code knows only the port, so nothing else changes.

```mermaid
flowchart LR
  config[deploy/config.yaml<br/>backend: name] --> literal[Literal in settings.py<br/>is the name allowed?]
  literal --> registry[adapters/registry.py<br/>name to class]
  registry -- imported when it is used --> adapter[Your class]
  adapter -. keeps the contract of .-> port[Port]
  port --- use[Use cases]
```

| Port | Setting | Look at |
|---|---|---|
| `MessageQueue` | `queue.backend` | `src/wallet_assistant/adapters/queue/postgres.py` |
| `EventBus` | `eventbus.backend` | `src/wallet_assistant/adapters/eventbus/redis.py` |
| `VectorStore` | `vector.backend` | `src/wallet_assistant/adapters/vector/memory.py` |
| `ObjectStorage` | `storage.backend` | `src/wallet_assistant/adapters/storage/filesystem.py` |
| `Embedder` | `embedding.provider` | `src/wallet_assistant/adapters/embedding/hashing.py` |
| `KeyStore` | `security.keys.store` | `src/wallet_assistant/adapters/keys/database.py` |
| `AuditSink` | `audit.copy_to.backend` | `src/wallet_assistant/adapters/audit/s3.py` |

Read the docstrings of the port first. They say what the contract tests check: that a failed job comes back, for example, or that an event stream continues after a given id.

## Steps

1. **Write the class.** It gets its settings, and for some backends a shared connection. Import the package of the backend inside this module only.
2. **Register it** in `ADAPTERS` in `src/wallet_assistant/adapters/registry.py`: `"name": "folder.module:Class"`.
3. **Allow the name** in the `Literal` of its settings in `src/wallet_assistant/config/settings.py`. Settings that only this backend needs go there too, with a `description`.
4. **Name the package** in `pyproject.toml` as an extra with the name of the backend, then `uv lock`. When it is missing, the error tells which `uv sync --extra` helps.
5. **Test it.** `tests/unit/test_ports.py` compares the methods with the port, without a server. The tests in `tests/contract` run for every queue, event bus, vector store and file storage in the registry; add how to start the server, then `make contract`.
6. **Document it**: a row in `docs/adapters.md`, and `python docs/tables.py` for the settings. `tests/unit/test_docs.py` fails when one is missing.

## Example: embeddings from Text Embeddings Inference

[TEI](https://github.com/huggingface/text-embeddings-inference) serves open embedding models. It needs no package beside httpx, so step 4 is not needed.

```python
# src/wallet_assistant/adapters/embedding/tei.py
"""Text Embeddings Inference of Hugging Face, over its own API."""

from __future__ import annotations

import httpx

from wallet_assistant.adapters.embedding.texts import outgoing
from wallet_assistant.config.settings import EmbeddingSettings


class TeiEmbedder:
    def __init__(self, settings: EmbeddingSettings) -> None:
        self._s, self.dimensions = settings, settings.dimensions
        self._url = f"{(settings.base_url or 'http://localhost:8080').rstrip('/')}/embed"

    async def embed(self, texts: list[str], query: bool = False) -> list[list[float]]:
        inputs, size, vectors = outgoing(self._s, texts, query), self._s.batch, list[list[float]]()
        async with httpx.AsyncClient(timeout=60) as http:
            for i in range(0, len(inputs), size):
                reply = await http.post(self._url, json={"inputs": inputs[i : i + size], "truncate": True})
                vectors += reply.raise_for_status().json()
        return vectors
```

```diff
# src/wallet_assistant/adapters/registry.py
         "hash": "embedding.hashing:HashEmbedder",
+        "tei": "embedding.tei:TeiEmbedder",
```

In `src/wallet_assistant/config/settings.py`, `"tei"` joins the `Literal` of `EmbeddingSettings.provider`.

`query` says whether the texts are questions or passages. `outgoing` puts the matching prefix before them and removes personal data unless `external: false`, as in every embedder. A document can have more passages than the server takes at once, so they go in parts of `embedding.batch`; TEI takes 32 unless `--max-client-batch-size` says otherwise. A name without an extra also goes into the set `core` in `tests/unit/test_extras.py`.

```yaml
embedding: { provider: tei, base_url: "http://tei:8080", dimensions: 1024, batch: 32, external: false }
```

The length of the vectors belongs to the collection, so a change of the model needs [a new collection](../knowledge.md#change-the-embedding-model).

## Models, secrets, sandboxes

These are not in the registry:

- **A model provider**: most speak the API of OpenAI, so `provider: openai_compatible` with a `base_url` is enough. Otherwise add a branch to `build_model` in `src/wallet_assistant/adapters/llm/factory.py`.
- **A source of secrets**: `src/wallet_assistant/adapters/secrets/providers.py`.
- **A sandbox**: a module in `src/wallet_assistant/agent_runtime/sandbox` with a provider that opens, finds and closes machines. A machine that can only run commands extends `ShellMachine` and implements `_run`.
