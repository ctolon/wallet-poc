# Adapters

An adapter connects a port of the application with a product. The name in the configuration chooses it, `src/wallet_assistant/adapters/registry.py` maps the name to a class, and the class and its package are only loaded when it is chosen.

```mermaid
flowchart LR
  config["queue: { backend: nats }"] --> registry[registry.py<br/>nats: queue.nats:NatsQueue] --> module[adapters/queue/nats.py] --> package[Package of the extra nats]
  package -. missing .-> error[Error at the start:<br/>uv sync --extra nats]
```

**Extra** in the tables is the name of the optional dependency in `pyproject.toml`. The Compose image contains all of them unless `EXTRAS` in `.env` names fewer. Adapters without an extra are always installed. All settings are in [configuration.md](configuration.md).

## Queue

Carries the ids of jobs from the scheduler to the workers, at least once. Each role of the worker has a queue of its own, `<queue.topic>-<role>`. A job that fails is delivered again; after `queue.max_deliveries` it is put aside as a dead letter. The queue is not the memory of the system: a job that gets lost is published again from the database.

| `queue.backend` | Take it when | Extra | Good to know |
|---|---|---|---|
| `nats` | You start from nothing: one small server that can also be the event bus | `nats` | JetStream work queue; dead letters are kept for 30 days |
| `postgres` | You want no other server | | A table and `SKIP LOCKED`. Asks every 0.2 seconds, which is plenty for a few hundred jobs a minute |
| `redis` | Redis is there anyway | | Streams with a consumer group; a job of a dead worker is taken over after 10 seconds |
| `kafka` | Kafka is your company's standard | `kafka` | 12 partitions. Kafka cannot redeliver one record, so a failing job holds up its partition while it is repeated |
| `rabbitmq` | RabbitMQ is there anyway | `rabbitmq` | Quorum queue |
| `temporal` | You want to see and restart jobs in Temporal's web page | `temporal` | Each job is a workflow. Only ids reach Temporal. `namespace`, `api_key` for Temporal Cloud. `temporal_mode: steps` shows every step, `workflow` every call: [temporal.md](temporal.md) |
| `sqs` | AWS | `sqs` | Standard queue; `region`. An `http` address in `url` names another server, such as ElasticMQ |
| `pubsub` | Google Cloud | `pubsub` | `project`; uses the default credentials |
| `service_bus` | Azure | `service_bus` | The queues must exist, one for each role; `url` is the connection string. Set their maximum delivery count above `queue.max_deliveries` |
| `sqlite` | One machine and no server | | `queue.path`. Several processes can share the file. Asks every 0.2 seconds |
| `memory` | Tests and `make dev` | | One process only; refused in production |

## Event bus

Carries the live events of a run to whoever listens, in order and with a replay for `eventbus.ttl_seconds`. The content is encrypted before it leaves the process.

| `eventbus.backend` | Take it when | Extra | Good to know |
|---|---|---|---|
| `redis` | Default | | One stream for each run. Uses `redis.url`; every open stream of a client holds one connection |
| `nats` | NATS is the queue already | `nats` | One JetStream stream, a subject for each run |
| `postgres` | Few conversations at a time and no other server | | A table and `NOTIFY`; every piece of an answer is a transaction |
| `rabbitmq` | RabbitMQ is there anyway | `rabbitmq` | A stream queue. Every process follows the whole log and keeps it in memory |
| `kafka` | Kafka is there anyway | `kafka` | One partition. Every process follows the whole log and keeps it in memory |
| `sqlite` | One machine and no server | | `eventbus.path`. Several processes can share the file; events of another process arrive up to 0.05 seconds later |
| `memory` | Tests and `make dev` | | One process only; refused in production |

Free to choose: take `redis` or `nats`. They read only the run a client asks for.

## Vector store

Holds the passages of uploaded documents. Every store is filtered by knowledge base and compares by cosine, unless `vector.metric` says otherwise. Index type, build and search parameters, timeout, connection pool, TLS and replicas: [vector-stores.md](vector-stores.md).

| `vector.backend` | Take it when | Extra | Good to know |
|---|---|---|---|
| `milvus` | Many millions of passages | `milvus` | |
| `pgvector` | You want no other server | `pgvector` | `vector.url` may be the application's database; it needs the extension `vector` |
| `qdrant` | One small server only for vectors | `qdrant` | |
| `elasticsearch` | Elasticsearch is there anyway | `elasticsearch` | `username` and `password`, or `api_key` |
| `opensearch` | OpenSearch is there anyway | `opensearch` | `username` and `password` |
| `weaviate` | Weaviate is there anyway | `weaviate` | Needs its gRPC port too: `?grpc_port=` in the address, 50051 when missing |
| `chroma` | Small installations | `chroma` | |
| `redis` | Redis 8 is there and the vectors fit into memory | `redis` | Uses `vector.url`, not `redis.url` |
| `mongodb` | MongoDB is there anyway | `mongodb` | Atlas, or a server with `mongot`. A new passage is found after some seconds |
| `pinecone` | You want a cloud service | `pinecone` | `api_key`, and `region` for a new index. A knowledge base is a namespace |
| `sqlite` | One machine and up to some hundred thousand passages | `sqlite` | `vector.path`. [sqlite-vec](https://github.com/asg017/sqlite-vec) compares with every passage of the knowledge bases, without an index |
| `filesystem` | One machine and up to a few thousand passages | | `vector.path`. No server and no index: a search compares with every passage, which are all kept in memory |
| `memory` | Tests and `make dev` | | One process only; refused in production |

A search returns `rerank.candidates` passages to the reranker when `rerank.url` is set: any server with a Cohere-style `/rerank` API (vLLM, LiteLLM, Jina, Cohere). If the reranker does not answer in time, the order of the vector store counts.

## Embedding

| `embedding.provider` | Take it when | Good to know |
|---|---|---|
| `openai_compatible` | OpenAI, vLLM, LiteLLM and others with `/v1/embeddings` | `base_url`; OpenAI when empty |
| `azure_openai` | Azure | `base_url`, `api_version`; `model` is the deployment |
| `google_genai` | Google | |
| `bedrock` | AWS | `region`, credentials from the usual places |
| `ollama` | Your own machine | `base_url`; set `external: false` |
| `cohere`, `voyageai` | Their models | |
| `hash` | Tests | Matches words, not meaning; refused in production |

**Length.** `dimensions` is the length of the vectors, and the collection is created with it. Some models can shorten their vectors, others have one length:

| Model | What happens to `dimensions` |
|---|---|
| `text-embedding-3-*`, at any provider | The model is asked for this length |
| Google, Voyage, Titan V2 on Bedrock, Cohere's `embed-v4…` | The model is asked for this length; it accepts certain values |
| Cohere's `embed-english-…` and `embed-multilingual-…`, Titan V1 | One length. Write that one |
| Everything else, such as models on vLLM, LiteLLM or Ollama | Not asked, because many refuse the question. `send_dimensions: true` asks |

A vector of another length stops indexing and searching with an error that names both numbers.

**Prefixes.** Many open models want to know what a text is. Google, Cohere, Voyage and Cohere on Bedrock are told by themselves; for the others the model's card says what to write:

```yaml
embedding: { provider: openai_compatible, base_url: "http://vllm:8000/v1", model: intfloat/multilingual-e5-large, dimensions: 1024, external: false, query_prefix: "query: ", document_prefix: "passage: " }
```

Without them such a model still answers, only worse, and nothing tells you.

After a change of model, `dimensions` or `document_prefix`, the documents have to be indexed again: [knowledge.md](knowledge.md#change-the-embedding-model).

## Document sources and formats

`knowledge.sources` names places that knowledge bases follow, any number of them side by side: `filesystem`, `s3`, `github`, `gitlab`, `google_drive`, `web`, or a type of your own. What each needs: [how-to/add-a-document-source.md](how-to/add-a-document-source.md#the-types).

Common formats are read by the application. `knowledge.parser` adds a docling-serve server for scans, pictures and more formats: [knowledge.md](knowledge.md#what-can-be-read).

## File storage

| `storage.backend` | Take it when | Extra | Good to know |
|---|---|---|---|
| `filesystem` | One machine, or a shared NFS mount | | `path` must be the same folder for the API and the workers |
| `sqlite` | One machine, and everything in one file | | `path` is the folder of `files.db`. Deleted files leave room for new ones; the file does not get smaller |
| `s3` | AWS, MinIO, Ceph and others with an S3 interface | `s3` | `endpoint_url` for everything but AWS. Without keys the IAM role counts |
| `azure_blob` | Azure | `azure_blob` | `connection_string`; `bucket` is the container |
| `gcs` | Google Cloud | `gcs` | Default credentials |
| `memory` | Tests and `make dev` | | One process only; refused in production |

## State of agents

Checkpoints and the files of agents are in the database. `persistence.checkpoints` and `persistence.agent_files` also take `sqlite`, for a [file of their own](persistence.md#everything-in-sqlite), and `filesystem`, for [folders](persistence.md#in-folders-instead-of-the-database).

## Models

`llm.models` names as many models as you like. An agent picks one with `model` and others with `fallback_models`.

| `provider` | Extra | Good to know |
|---|---|---|
| `openai` | | Uses the Responses API; `responses_api: false` for the older one |
| `anthropic` | | `prompt_caching` is on |
| `azure_openai` | | `base_url` is the endpoint, `model` the deployment, `api_version` |
| `google_genai` | `google` | |
| `bedrock` | `bedrock` | `region`; credentials from the usual AWS places |
| `ollama` | | Not masked, because it runs with you |
| `vllm` | | `base_url` with `/v1`. Not masked. The server needs a tool parser that fits the model |
| `litellm` | | `base_url` with `/v1`. Masked unless `external: false` |
| `openai_compatible` | | Any other server with `/v1/chat/completions` |
| `deepseek`, `fireworks`, `groq`, `mistral`, `openrouter`, `together`, `xai` | | The address is known; only `model` and `api_key` |
| `fake` | | Answers by keyword, for tests; refused in production |

The packages of `openai` and `anthropic` are always installed.

Reasoning is shown when the server sends it, also as `reasoning_content` or `reasoning` as vLLM and others do. `thinking` of an agent asks for it.

Some models go on better after a tool call when they get their own thinking back. `keep_reasoning: true` beside a model in `llm.models` does that:

- Only the same model gets it, only within the same answer, in the form its provider sent, with the signature. Other models and later answers never see it.
- It is held in memory and never saved. After a crash or an approval, the model goes on without it.
- It costs input tokens for every tool call.
- Leave it off for models that ignore their earlier thinking. Try it with your model before you rely on it: the tests here use a stand-in, not a real provider.

## Guards

A guard of `guardrails.models` is a chat model from [Models](#models) or a classifier with an HTTP endpoint. What they are for: [harness.md](harness.md#models-as-guards).

| `api` | `url` | `labels` | Good to know |
|---|---|---|---|
| `tei` | `http://…/predict` of [Text Embeddings Inference](https://github.com/huggingface/text-embeddings-inference) | Names of the model, with the score from which they count | Runs on a CPU. A text that is too long for the model is an error, so set `max_chars` to fit: about three characters for each token |
| `vllm` | `http://…/classify` of vLLM | Numbers of the classes, such as `1`, as in `id2label` of the model. vLLM names only the likeliest one | `model` is the name vLLM serves |
| `moderations` | `https://api.openai.com/v1/moderations`, or a service with the same API | Empty: what the service flags. Otherwise its categories with a score | `api_key`, `model` |
| `litellm` | `http://…/guardrails/apply_guardrail` of a LiteLLM proxy | | `model` is the name of the guardrail there, so every provider LiteLLM knows can be used: [how](how-to/connect-a-guardrail-service.md) |
| `guardrail` | `http://…/beta/litellm_basic_guardrail_api` of a service with LiteLLM's generic guardrail API | | A small service of your own can have it: [the contract](how-to/connect-a-guardrail-service.md#a-service-of-your-own) |

| For `type: safety` | `llm.models` |
|---|---|
| Llama Guard on vLLM | `provider: vllm`, `base_url`, the name of the model and `max_tokens: 100`. The server adds the instructions of the model by itself |
| Llama Guard on Ollama | `provider: ollama`, `model: llama-guard3` |

`ignore: [S6]` leaves out categories that do not fit, such as specialised advice in a project that gives it.

## Speech

`speech.transcription` and `speech.synthesis` each name a service with OpenAI's audio API, such as Speaches, Kokoro-FastAPI, vLLM or LiteLLM: [how-to/add-images-and-speech.md](how-to/add-images-and-speech.md#speech).

## Web search

| `web_search.provider` | Good to know |
|---|---|
| `searxng` | Open source, on your own server; `url` is required and the format `json` must be on |
| `tavily`, `brave` | `api_key` |

## Sources of skills

`skills.sources` adds to the folders in the code. Each source needs only the right to read. A name may exist once over all sources; two skills with the same name stop the start.

| `type` | Settings |
|---|---|
| `github` | `repository: owner/name`, `ref`, `path`, `token`; `url` for GitHub Enterprise |
| `gitlab` | `repository: group/project`, `ref`, `path`, `token`; `url` for your own server |
| `s3` | `bucket`, `path` as prefix, `region`, keys or an IAM role; `url` for another server |
| `postgres` | none: the table `skills`, filled by `wallet-assistant-admin skills --put <folder>` |

## Rate limits, telemetry, secrets

- `rate_limit.backend`: `redis` counts for all processes together, `sqlite` for those of one machine, `memory` for each one.
- Metrics are always there for Prometheus. Langfuse gets traces with `features.langfuse`. `telemetry.otlp_endpoint` sends OpenTelemetry traces. See [operations.md](operations.md#observability).
- Names and addresses in texts are found by a Presidio analyzer, `names.url`: [how-to/mask-names.md](how-to/mask-names.md).
- Secrets come from environment variables and files, and from the stores in [configuration.md](configuration.md#references-to-secrets).

## Copy of the audit trail

`audit.copy_to.backend`, empty by default. The settings and how to check a copy are in [operations.md](operations.md#audit-trail).

| | When |
|---|---|
| `s3` | A bucket with object lock keeps it from everybody, also from you |
| `postgres` | A database whose administrators are other people |
| `kafka` | A system that watches security already reads from there |

## Encryption keys

| `security.keys.store` | Extra | Good to know |
|---|---|---|
| `config` | | `encryption_key` and `old_encryption_keys` in the settings |
| `database` | | A table beside the data |
| `mongodb` | `mongodb` | A collection in a server of its own |

What locks the stored keys, `security.keys.wrap`, is `config`, `aws`, `azure`, `gcp`, `vault`: [how-to/keep-keys-in-a-kms.md](how-to/keep-keys-in-a-kms.md).

## Trying an adapter

`tests/contract` runs the same tests against every adapter in the registry, with the real server in a container:

```sh
uv run --all-extras pytest tests/contract/test_queues.py -k postgres
```
