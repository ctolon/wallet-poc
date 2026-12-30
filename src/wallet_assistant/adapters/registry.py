"""Maps a configured backend name to its adapter. Modules load on first use, so unused drivers stay optional."""

from __future__ import annotations

from importlib import import_module
from typing import Any

from wallet_assistant.adapters.extras import needs

ADAPTERS: dict[str, dict[str, str]] = {
    "keys": {
        "database": "keys.database:DatabaseKeys",
        "mongodb": "keys.mongodb:MongoKeys",
    },
    "audit": {
        "s3": "audit.s3:S3Audit",
        "postgres": "audit.postgres:PostgresAudit",
        "kafka": "audit.kafka:KafkaAudit",
    },
    "queue": {
        "nats": "queue.nats:NatsQueue",
        "postgres": "queue.postgres:PostgresQueue",
        "kafka": "queue.kafka:KafkaQueue",
        "rabbitmq": "queue.rabbitmq:RabbitQueue",
        "temporal": "queue.temporal:TemporalQueue",
        "sqs": "queue.sqs:SqsQueue",
        "pubsub": "queue.pubsub:PubSubQueue",
        "service_bus": "queue.service_bus:ServiceBusQueue",
        "redis": "queue.redis:RedisQueue",
        "sqlite": "queue.sqlite:SqliteQueue",
        "memory": "queue.memory:MemoryQueue",
    },
    "eventbus": {
        "redis": "eventbus.redis:RedisEventBus",
        "nats": "eventbus.nats:NatsEventBus",
        "postgres": "eventbus.postgres:PostgresEventBus",
        "rabbitmq": "eventbus.rabbitmq:RabbitEventBus",
        "kafka": "eventbus.kafka:KafkaEventBus",
        "sqlite": "eventbus.sqlite:SqliteEventBus",
        "memory": "eventbus.memory:MemoryEventBus",
    },
    "vector": {
        "milvus": "vector.milvus:MilvusStore",
        "pgvector": "vector.pgvector:PgVectorStore",
        "qdrant": "vector.qdrant:QdrantStore",
        "elasticsearch": "vector.elasticsearch:ElasticsearchStore",
        "opensearch": "vector.opensearch:OpenSearchStore",
        "weaviate": "vector.weaviate:WeaviateStore",
        "chroma": "vector.chroma:ChromaStore",
        "redis": "vector.redis:RedisVectorStore",
        "mongodb": "vector.mongodb:MongoVectorStore",
        "pinecone": "vector.pinecone:PineconeStore",
        "sqlite": "vector.sqlite:SqliteVectorStore",
        "filesystem": "vector.filesystem:FilesystemVectorStore",
        "memory": "vector.memory:MemoryVectorStore",
    },
    "storage": {
        "s3": "storage.s3:S3Storage",
        "azure_blob": "storage.azure_blob:AzureBlobStorage",
        "gcs": "storage.gcs:GcsStorage",
        "sqlite": "storage.sqlite:SqliteStorage",
        "filesystem": "storage.filesystem:FilesystemStorage",
        "memory": "storage.memory:MemoryStorage",
    },
    "embedding": {
        "openai_compatible": "embedding.service:ServiceEmbedder",
        "azure_openai": "embedding.service:ServiceEmbedder",
        "google_genai": "embedding.service:ServiceEmbedder",
        "bedrock": "embedding.service:ServiceEmbedder",
        "ollama": "embedding.service:ServiceEmbedder",
        "cohere": "embedding.service:ServiceEmbedder",
        "voyageai": "embedding.service:VoyageEmbedder",
        "hash": "embedding.hashing:HashEmbedder",
    },
}


def load(port: str, backend: str) -> Any:
    if backend not in ADAPTERS[port]:
        raise RuntimeError(
            f"{port} backend '{backend}' is not part of this project; there is: {', '.join(ADAPTERS[port]) or 'none'}"
        )
    module, _, name = ADAPTERS[port][backend].partition(":")
    with needs(f"{port} backend '{backend}'", backend):
        return getattr(import_module(f"wallet_assistant.adapters.{module}"), name)
