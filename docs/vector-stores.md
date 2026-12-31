# Settings of the vector store

Which store to take is in [adapters.md](adapters.md#vector-store). This page is about what can be set in it. Nothing has to be set: without settings every store gets an approximate index that fits most projects, compared by cosine.

| Setting | What it is | Counts |
|---|---|---|
| `index_type` | The kind of index, in the words of the database; upper and lower case do not matter | when the collection is created |
| `index_params` | How the index is built | when the collection is created |
| `metric` | How two vectors are compared: `cosine`, `dot` or `l2` | when the collection is created |
| `collection_params` | Shards, replicas, consistency, storage | when the collection is created |
| `search_params` | How much work a search does to find the best passages | after a restart |
| `timeout`, `pool_size`, `cert_file`, `key_file`, `tls_verify`, `client_options` | The connection | after a restart |

The four maps `index_params`, `search_params`, `collection_params` and `client_options` go to the database or its Python client under the names used there, so the manual of the database applies. A name or value that the store does not know stops the start with a message. Wrong values in `search_params` are the exception with Milvus and Redis: they are looked at only when there are passages. `sqlite`, `filesystem` and `memory` have no index and no server: they compare every passage by cosine and read only `path` and `collection`.

## Which index

```mermaid
flowchart TD
  start([Passages in the whole collection]) --> few{Fewer than<br/>about 50 000?}
  few -->|yes| flat[flat: exact, nothing to tune]
  few -->|no| ram{Do the vectors fit<br/>into memory?}
  ram -->|yes| hnsw[HNSW: the default<br/>of most stores]
  ram -->|almost| small[HNSW with quantized vectors]
  ram -->|no| disk[An index on disk,<br/>or more shards]
```

Memory for the vectors is about passages x dimensions x 4 bytes: a million passages with 1024 dimensions need 4 GB, and the graph of HNSW comes on top. A document of ten pages is about 25 passages.

| Index | Finds | Costs | Main settings |
|---|---|---|---|
| Flat | Always the best passages | Time grows with the number of passages | none |
| HNSW, a graph | Nearly always the best | Memory, and time to build | Build: links of a passage (`m`), candidates while building (`ef_construction`). Search: candidates (`ef`) |
| IVF, groups of similar passages | Often the best | Little memory, fast to build. The groups are made from the passages that are there when it is built | Build: number of groups (`lists`, `nlist`). Search: groups to look into (`probes`, `nprobe`) |
| Quantized (`sq`, `int8`, `pq`, `bbq`, `rabitq`) | A little less than the same index without it | A quarter to a thirtieth of the memory | Search: compare more candidates again with the full vectors (`oversampling`, `rescore`) |
| On disk (DiskANN) | Nearly always the best | Little memory, needs a fast SSD | Search: candidates |

When good passages are missing, raise the search setting first: it needs only a restart. A search for `limit` passages needs at least that many candidates, and with `rerank.url` the limit is `rerank.candidates`. The start values of the databases are good; build settings are worth a change from about a million passages.

## Metric and scores

`cosine` is right for nearly every embedding model. `dot` is for models that say so; when the vectors have length 1, as those of most models, it gives the same order as `cosine`. `l2` is the distance in a straight line.

A higher score is better with every store and metric, and a score means the same in all of them:

| `metric` | Score |
|---|---|
| `cosine` | The cosine, from -1 to 1 |
| `dot` | The dot product |
| `l2` | 1 / (1 + squared distance), from 0 to 1 |

Quantized indexes may report scores that are slightly off. A collection that was created with another metric is refused at the start. pgvector can compute every metric on any table, so there it is only a warning that the index is not used.

## Connection

```yaml
tls: { ca_file: /etc/ssl/company-ca.pem } # trusted for every connection of the application
vector:
  url: https://vectors.example.com:6333
  api_key: env:VECTOR_API_KEY
  timeout: 10 # seconds for one request
  pool_size: 20 # connections of one process
  cert_file: /run/secrets/client.pem # only when the server asks for a certificate
  key_file: /run/secrets/client.key
```

`client_options` go to the client as they are, so a reference such as `env:NAME` is not looked up there. Put a secret among them into the secrets file, which has the same form, or into the variable `VECTOR__CLIENT_OPTIONS` as JSON.

| `vector.backend` | `timeout` | `pool_size` | `cert_file` | `tls_verify: false` | Login |
|---|---|---|---|---|---|
| `milvus` | yes | no: one gRPC connection | yes | no | `api_key`, or `username` and `password` |
| `pgvector` | yes, not for building an index | yes | in `url` | in `url` | in `url` |
| `qdrant` | yes, whole seconds | yes | yes | yes | `api_key` |
| `elasticsearch` | yes | yes | yes | yes | `api_key`, or `username` and `password` |
| `opensearch` | yes | yes | yes | yes | `username` and `password` |
| `weaviate` | yes | yes | no | no | `api_key`, or `username` and `password` |
| `chroma` | yes | yes | no | yes | `api_key` |
| `redis` | yes | yes | yes | yes | in `url`, or `username` and `password` |
| `mongodb` | yes | yes | yes, with the key in the same file | yes | in `url`, or `username` and `password` |
| `pinecone` | yes | yes | no | no | `api_key` |

"No" means that the Python client of the store has no such option; the setting is then refused.

## Milvus

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| `AUTOINDEX` (default) | | `ef` on your own server, `level` on Zilliz Cloud |
| `FLAT` | | |
| `HNSW` | `M`, `efConstruction` | `ef` |
| `HNSW_SQ`, `HNSW_PQ`, `HNSW_PRQ` | those of `HNSW`, and `sq_type`, or `m`, `nbits` and `nrq`; `refine`, `refine_type` | `ef`, `refine_k` |
| `IVF_FLAT`, `IVF_SQ8` | `nlist` | `nprobe` |
| `IVF_PQ` | `nlist`, `m`, `nbits` | `nprobe` |
| `IVF_RABITQ` | `nlist`, `refine`, `refine_type` | `nprobe`, `rbq_bits_query`, `refine_k` |
| `SCANN` | `nlist`, `with_raw_data` | `nprobe`, `reorder_k` |
| `DISKANN` | none; the server has them in `milvus.yaml` | `search_list` |
| Others, such as `GPU_CAGRA` | see the manual of Milvus | see the manual of Milvus |

Every index also takes `mmap.enabled` in `index_params` and `hints` in `search_params`. `M` and `m` are two different things here. For the types under "Others" the names of the parameters are not checked, and Milvus says nothing about wrong ones.

`collection_params`: `num_shards`, `consistency_level` (`Strong` by default, so that an answer sees the newest upload; `Bounded` and `Eventually` are faster), `properties` such as `{mmap.enabled: true}`, and for loading `replica_number`, `resource_groups` and `priority`. The loading ones apply to an existing collection too, once it was released.
`client_options`: `db_name`, `server_name`, `server_pem_path`, `secure`, `grpc_options`, `grpc_compression`.

```yaml
vector:
  index_type: HNSW
  index_params: { M: 32, efConstruction: 400 }
  search_params: { ef: 200 }
  collection_params: { num_shards: 2, replica_number: 2 }
```

## pgvector

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| `hnsw` (default) | `m`, `ef_construction` | `ef_search`, `iterative_scan`, `max_scan_tuples`, `scan_mem_multiplier` |
| `ivfflat` | `lists` | `probes`, `iterative_scan`, `max_probes` |
| `diskann`, from the extension `vectorscale` | `num_neighbors`, `search_list_size`, `storage_layout` and others | `query_search_list_size`, `query_rescore` |
| `flat`: no index | | |

`collection_params`: `type` is `vector` (default) or `halfvec`, which halves the storage with 16-bit numbers. Everything else is a storage parameter of the table, such as `fillfactor`.
`client_options`: arguments of SQLAlchemy's `create_async_engine`, for example `pool_timeout`, `pool_recycle` or `connect_args`. Settings of the database go there as `connect_args: {options: "-c maintenance_work_mem=2GB"}`.

**Length of the vectors.** An `hnsw` or `ivfflat` index holds 2000 dimensions with `vector` and 4000 with `halfvec`; `diskann` holds 16000. Without `index_type`, longer vectors are stored without an index and a warning is written at the start: every search then reads all passages of its knowledge bases. With `index_type` the start fails.

**ivfflat needs passages first.** It makes its groups when it is created, and at that moment the table is empty. Upload the documents, then run `REINDEX INDEX CONCURRENTLY ix_agentburst_chunks_ivfflat`, and again when the number of passages has grown several times. `lists` is about passages / 1000, and `probes` about the square root of `lists`. `hnsw` has no such step.

Indexes on `bit` and `sparsevec`, and those on an expression such as `binary_quantize`, are not used by the application.

```yaml
vector: # for a model with 3072 dimensions
  collection_params: { type: halfvec }
  index_params: { m: 24, ef_construction: 128 }
  search_params: { ef_search: 100 }
```

## Qdrant

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| `hnsw` (default) | `m`, `ef_construct`, `full_scan_threshold`, `max_indexing_threads`, `on_disk`, `payload_m` and others of `hnsw_config` | `hnsw_ef`, `exact`, `quantization`, `indexed_only`, `consistency` |
| `flat`: no graph | | `quantization`, `consistency` |

`collection_params`: `shard_number`, `replication_factor`, `write_consistency_factor`, `on_disk_payload`, `optimizers_config`, `wal_config`, `quantization_config` (`scalar`, `product`, `binary`), `strict_mode_config`, and for the vectors themselves `on_disk` and `datatype` (`float32`, `float16`).
`client_options`: arguments of `AsyncQdrantClient`, for example `prefer_grpc`, `grpc_port`, `headers`, `http2`. With `prefer_grpc` a `cert_file` is shown only on the HTTP connection.

Qdrant searches small collections and rare knowledge bases exactly by itself, so `flat` is seldom needed.

```yaml
vector: # vectors on disk, small copies in memory
  collection_params:
    on_disk: true
    quantization_config: { scalar: { type: int8, always_ram: true } }
    replication_factor: 2
  search_params: { hnsw_ef: 128, quantization: { rescore: true, oversampling: 2 } }
```

## Elasticsearch

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| empty (default) | none: Elasticsearch chooses a quantized HNSW by the number of dimensions | `num_candidates`, `rescore_vector`, `boost` |
| `hnsw` | `m`, `ef_construction` | the same |
| `int8_hnsw`, `int4_hnsw`, `bbq_hnsw` | `m`, `ef_construction`, `rescore_vector` | the same |
| `flat`, `int8_flat`, `int4_flat`, `bbq_flat` | `rescore_vector` for the quantized ones | the same |
| `bbq_disk` | `cluster_size`, `rescore_vector` | also `visit_percentage` |

`bbq_disk` needs more than the basic license of Elastic: with that one the start succeeds, but every upload fails. `num_candidates` is counted per shard; without it the application takes ten times the passages it wants, at least 100.
`collection_params`: settings of the index, for example `number_of_shards`, `number_of_replicas`, `refresh_interval`.
`client_options`: arguments of `AsyncElasticsearch`, for example `max_retries`, `retry_on_timeout`, `http_compress`, `ssl_assert_fingerprint`, `headers`.

`metric: dot` is `max_inner_product`, which takes vectors of any length.

```yaml
vector:
  index_type: bbq_hnsw
  index_params: { m: 24, ef_construction: 200 }
  search_params: { num_candidates: 300, rescore_vector: { oversample: 3 } }
  collection_params: { number_of_shards: 3, number_of_replicas: 1 }
```

## OpenSearch

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| `hnsw` (default) | `engine` (`lucene` by default, or `faiss`), `m`, `ef_construction`, `encoder`, `compression_level`, `mode` | `ef_search`, `rescore`; `ef_search` needs `faiss` |
| `flat` | | |
| `ivf` | `model_id` of a model you trained | `nprobes`, `rescore` |
| `disk_ann` | needs the plugin `opensearch-jvector` | |

With `compression_level` (`2x` to `32x`) the engine is `faiss`, unless `engine` says otherwise.
`ivf` has to be trained with your own vectors before the index exists: train a model with the API of OpenSearch and give its id as `index_params: {model_id: ...}`. The model then holds the metric; `metric` must name the same one, which cannot be checked at the start.
`collection_params`: settings of the index, for example `number_of_shards`, `number_of_replicas`, `knn.memory_optimized_search`.
`client_options`: arguments of `AsyncOpenSearch` and its connection, for example `max_retries`, `retry_on_timeout`, `http_compress`, `ssl_assert_hostname`. Signing requests for AWS is not supported.

```yaml
vector:
  index_params: { engine: faiss, m: 24, ef_construction: 200 }
  search_params: { ef_search: 200 }
  collection_params: { number_of_shards: 3, number_of_replicas: 1 }
```

## Weaviate

The names are those of the arguments in the Python client (`Configure.VectorIndex`), not the ones in JSON.

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| `hnsw` (default) | `ef_construction`, `max_connections`, `cleanup_interval_seconds`, `quantizer` | `ef`, `dynamic_ef_min`, `dynamic_ef_max`, `dynamic_ef_factor`, `flat_search_cutoff`, `filter_strategy`, `vector_cache_max_objects` |
| `flat` | `quantizer` | `vector_cache_max_objects` |
| `dynamic`: flat until `threshold` passages, then HNSW | `threshold`, `hnsw: {...}`, `flat: {...}`; the server needs `ASYNC_INDEXING=true` | `hnsw: {...}` |
| `hfresh`: groups on disk | `max_posting_size_kb`, `replicas`, `quantizer` | `search_probe` |

`quantizer` is `{type: rq}`, `pq`, `bq` or `sq` with its own arguments, for example `{type: rq, bits: 8, rescore_limit: 100}`.
`collection_params`: `replication` (`factor`, `async_enabled`), `sharding` (`desired_count`), `inverted_index`, and `consistency_level` (`ONE`, `QUORUM`, `ALL`) for reading and writing.
`client_options`: `timeout` (`query`, `insert`, `init`), `connection`, `headers`, `proxies`, `trust_env`, `skip_init_checks`, `channel_options` for gRPC. When `tls.ca_file` is set, the client also takes proxies from the environment.

Weaviate keeps the search parameters in the index. When they change, the start writes them there, for all processes; for a moment the collection takes no writes, and an upload in that moment is tried again by the queue.

```yaml
vector:
  index_params: { ef_construction: 256, max_connections: 32, quantizer: { type: rq, bits: 8 } }
  search_params: { ef: 200 }
  collection_params: { replication: { factor: 3 }, consistency_level: QUORUM }
```

## Chroma

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| `hnsw` (default) | `max_neighbors`, `ef_construction` | `ef_search`, `num_threads`, `batch_size`, `sync_threshold`, `resize_factor` |
| `spann`, only on Chroma Cloud and distributed Chroma | `write_nprobe`, `ef_construction`, `max_neighbors` and others | `search_nprobe`, `ef_search` |

`collection_params`: none.
`client_options`: `tenant`, `database`, and the settings of the client, for example `chroma_http_keepalive_secs`, `chroma_client_auth_provider` and `chroma_client_auth_credentials`.

Chroma keeps the search parameters in the index. When they change, the start writes them there, for all processes.

Its index is approximate. Among hundreds of nearly identical passages it can miss one for good, whatever `ef_search` is.

```yaml
vector:
  index_params: { max_neighbors: 32, ef_construction: 200 }
  search_params: { ef_search: 200 }
```

## Redis

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| `hnsw` (default) | `M`, `EF_CONSTRUCTION`, `EF_RUNTIME`, `INITIAL_CAP` | `EF_RUNTIME` |
| `flat` | `INITIAL_CAP`, `BLOCK_SIZE` | |
| `svs-vamana`, a graph that can compress | `GRAPH_MAX_DEGREE`, `CONSTRUCTION_WINDOW_SIZE`, `COMPRESSION`, `REDUCE`, `TRAINING_THRESHOLD` | `SEARCH_WINDOW_SIZE`, `USE_SEARCH_HISTORY`, `SEARCH_BUFFER_CAPACITY` |

The Intel compressions `LVQ...` and `LeanVec...` become a plain one with 8 bits on other processors and in Redis Open Source. All three also take `TYPE` in `index_params`: `FLOAT32` (default), `FLOAT16` for half the memory, or `FLOAT64`; and `HYBRID_POLICY` and `BATCH_SIZE` in `search_params`. Upper and lower case do not matter.
`collection_params`: none; persistence and replicas are settings of the server. The index must be in database 0. A Redis cluster is not supported.
`client_options`: arguments of `Redis.from_url`, for example `socket_connect_timeout`, `health_check_interval`, `client_name`. What the address says wins over them.

```yaml
vector:
  index_params: { TYPE: FLOAT16, M: 32, EF_CONSTRUCTION: 300 }
  search_params: { EF_RUNTIME: 100 }
```

## MongoDB

| `index_type` | `index_params` | `search_params` |
|---|---|---|
| `hnsw` (default) | `hnswOptions: {maxEdges, numEdgeCandidates}`, `quantization` (`none`, `scalar`, `binary`) | `numCandidates`, `exact` |
| `flat`, for many small knowledge bases | `quantization` | `numCandidates`, `exact` |

Without `numCandidates` the application takes twenty times the passages it wants, at least 100. `exact: true` compares every passage and needs no other setting. `binary` quantization needs a number of dimensions that 8 divides, and `scalar` reports rough scores while there are only a few passages.
`collection_params`: other parts of the index definition, for example `storedSource`. Shards and replicas are settings of the cluster; write and read concerns belong into the address.
`client_options`: arguments of `AsyncMongoClient`, for example `minPoolSize`, `maxIdleTimeMS`, `retryWrites`, `appname`.

`metric: dot` needs vectors of length 1.

```yaml
vector:
  index_params: { quantization: scalar, hnswOptions: { maxEdges: 32, numEdgeCandidates: 200 } }
  search_params: { numCandidates: 400 }
```

## Pinecone

Pinecone chooses and tunes the index itself, so `index_type` and `index_params` are refused.

`search_params`: `scan_factor` and `max_candidates`, only for indexes on dedicated read nodes.
`collection_params`: `deletion_protection`, `tags`, and `spec` in place of `region`, for example with dedicated read nodes, pods or your own cloud.
`client_options`: arguments of `AsyncPinecone`, for example `proxy_url`, `additional_headers`, `source_tag`.

```yaml
vector:
  region: aws/eu-west-1
  collection_params: { deletion_protection: enabled, tags: { team: support } }
```

## Change an index

A collection keeps the index it was created with. When the settings say something else, the start writes a warning that names the differences and goes on with the old index. Settings a store does not tell about are not compared. Of an index in Pinecone only the metric is compared.

The way that works with every store:

1. Set the new index settings and another `vector.collection`, then restart. The new collection is created empty.
2. Index every knowledge base again with `POST /v1/knowledge-bases/{id}/reindex`. Until that is done, only the search by words finds everything.
3. Delete the old collection in the store.

**pgvector** can replace the index of a filled table while it is used. Then set the same values in the configuration:

```sql
CREATE INDEX CONCURRENTLY ix_agentburst_chunks_hnsw2 ON agentburst_chunks USING hnsw (vector vector_cosine_ops) WITH (m = 24, ef_construction = 128);
DROP INDEX CONCURRENTLY ix_agentburst_chunks_hnsw;
```

The class behind the column is `vector_cosine_ops`, `vector_ip_ops` or `vector_l2_ops`, and `halfvec_...` for the type `halfvec`.

**Milvus** builds another index from the stored vectors: release the collection, drop the index on the field `vector`, and restart with the new settings. The start creates the missing index.

**Qdrant** changes `hnsw_config`, `quantization_config` and `optimizers_config` of a collection in use with `PATCH /collections/agentburst_chunks`, and builds the index again in the background.

**MongoDB** builds another index beside the old one after `updateSearchIndex("vectors", ...)`, and then takes its place.

