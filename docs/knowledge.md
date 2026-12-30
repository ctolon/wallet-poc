# Knowledge

A knowledge base is a named set of documents. An agent that lists it can search it with the tool `search_knowledge` and names the documents it used. To set one up, follow [add-a-knowledge-base.md](how-to/add-a-knowledge-base.md); this page explains what happens and what can be tuned.

- [From a file to an answer](#from-a-file-to-an-answer)
- [What can be read](#what-can-be-read)
- [How text is cut](#how-text-is-cut)
- [How it is searched](#how-it-is-searched)
- [Several knowledge bases](#several-knowledge-bases)
- [Keeping it up to date](#keeping-it-up-to-date)
- [Better results](#better-results)
- [Change the embedding model](#change-the-embedding-model)
- [Where it is](#where-it-is)

## From a file to an answer

```mermaid
flowchart LR
  file[Upload] --> storage[(File storage)]
  source[Document source<br/>S3, Git, Drive, web] --> storage
  storage --> job[Job for a worker<br/>role documents]
  job --> text[Read] --> cut[Cut into passages] --> embed[Embedding model] --> vectors[(Vector store)]
  cut --> words[(Words<br/>in the database)]
  question[search_knowledge] --> vectors & words
  vectors & words --> merge[Merge,<br/>check rights] --> rank[Reranker,<br/>if set] --> answer[5 passages for the model,<br/>sources for the user]
```

A document goes through these states:

```mermaid
stateDiagram-v2
  [*] --> queued: added
  queued --> running: a worker takes it
  running --> ready: all passages stored
  running --> queued: worker died, or a service did not answer
  running --> failed: nothing to read, or runs.max_attempts reached
  ready --> queued: index again
  failed --> queued: index again
  ready --> [*]: deleted, with its passages
```

`error` says why a document failed.

## What can be read

| | Formats | Read by |
|---|---|---|
| Always | PDF with text, DOCX, PPTX, XLSX, HTML, CSV, TXT, MD | this application |
| With `knowledge.parser.url` | Scanned PDF, PNG, JPEG, TIFF, BMP, WebP, DOC, XLS, PPT, ODT, ODS, ODP, RTF, EPUB, EML | [docling-serve](https://github.com/docling-project/docling-serve), a server you run |

```mermaid
flowchart TB
  file[File] --> known{Format read here?}
  known -- yes --> here[Read it] --> text{Text in it?}
  text -- yes --> done([Passages])
  known -- no --> server{knowledge.parser.url set?}
  text -- no, a scan --> server
  server -- yes --> ocr[docling-serve:<br/>layout, tables, text recognition] --> done
  server -- no --> failed([failed, with the reason])
```

```yaml
knowledge:
  parser:
    url: http://docling:5001
    languages: [en, de]
    use: when_needed # always: also for PDFs with text, for better tables and headings
```

The server is part of this project: the service `docling` in Compose and in `kubernetes/base/docling.yaml`. The first file takes longer, because the models are loaded then. It needs 3 to 8 GB of memory and no network of its own.

Tables become lines with the name of each column, so a passage from the middle of a table still says what its numbers are.

## How text is cut

```yaml
knowledge:
  chunks: { size: 1200, overlap: 150, by_headings: true }
```

A passage has at most `size` characters. It ends at a heading, or else at the end of a paragraph, a sentence or a word, in this order. Every passage remembers its page and the headings above it; the model and the user see them as the source: `fees.pdf, page 3, Fees > Abroad`.

| | Try |
|---|---|
| Short facts, questions and answers, tables | `size: 600`, `overlap: 80` |
| Manuals and contracts | the default |
| Texts whose sections only make sense as a whole | `size: 2500` |

A knowledge base can have values of its own: `chunks` when it is created or with `PATCH /v1/knowledge-bases/{id}`.

## How it is searched

Two searches run at the same time over **all** passages of the knowledge bases, and their results are merged.

```mermaid
sequenceDiagram
  participant M as Model
  participant K as search_knowledge
  participant D as Database
  participant V as Vector store
  participant R as Reranker
  M->>K: "error E-4711 when paying", filter {"year": 2026}
  K->>D: which documents may this user see, and which fit the filter?
  par by meaning
    K->>V: vector of the question, only in these documents
    V-->>K: rerank.candidates passages
  and by words
    K->>D: E-4711, error, paying, only in these documents
    D-->>K: rerank.candidates passages
  end
  K->>K: merge with fusion and words_weight
  opt rerank.url is set
    K->>R: question and passages
    R-->>K: new order, or none when it is too slow
  end
  K->>D: check the rights again, fetch neighbours
  K-->>M: knowledge.passages passages, with source and knowledge base
```

The search by meaning finds "payment failed" for "could not pay". The search by words finds `E-4711`, names and article numbers, which an embedding hardly tells apart. Rare words count more than common ones. When the embedding service or the vector store does not answer, `hybrid` continues with the words alone and logs a warning.

Typing errors are not corrected: the model writes the query, and the search by meaning copes with most of them.

### The knobs

| `knowledge` | |
|---|---|
| `search` | `hybrid`, `vector` (only by meaning) or `words` (only by words: no embedding model is asked). With [`encrypt_passages`](how-to/encrypt-passages.md) only `vector` works |
| `words_weight` | `hybrid`: 0.5 treats both alike, 0.8 trusts the words more. For part numbers, codes and laws go up, for everyday questions down |
| `fusion: rank` | Adds up places. A passage that is good in both lists wins, and scores of different scales do not matter |
| `fusion: score` | Adds up scores, each list brought to 0 to 1. A clear winner of one search stays ahead, but one odd score moves everything |
| `rank_constant` | `fusion: rank`: 60 is the usual value; 10 makes the first places count much more |
| `passages` | How many the model gets. More cost tokens in every following step |
| `per_document` | Most passages from one document, so that a long manual does not push out everything else |
| `neighbours` | 1 to 3 passages before and after a hit come along. Search with small passages, answer with large ones. Does nothing with `search: vector`, because the neighbours come from the words in the database |
| `min_score` | Leaves out weak results of the search by meaning. Find the value with the search call; it depends on the model |
| `language: german` | PostgreSQL also finds other forms of a word. `simple`, the default, takes words as they are and fits mixed languages |

### Where to set them

The later one wins, value by value:

```mermaid
flowchart LR
  s[Settings<br/>knowledge.*] --> kb[Knowledge base<br/>search] --> agent[Agent<br/>config.knowledge] --> req[One request<br/>options]
```

| Where | Field | Everything but |
|---|---|---|
| Settings | `knowledge` | |
| Knowledge base | `search`, with `POST` or `PATCH /v1/knowledge-bases/{id}` | `passages`, `per_document` |
| Agent | `knowledge` in its `config` | `language` |
| Search call | `options` of `POST /v1/knowledge-bases/{id}/search` | `language` |

```json
{"name": "Spare parts", "search": {"search": "hybrid", "words_weight": 0.8, "language": "german"}}
```

A knowledge base only stores what its own `search` needs. Indexed with `words`, it has no vectors, so an agent cannot search it by meaning. Knowledge bases with different settings are each searched in their own way, and the results are merged by rank.

### Filters

Every document can have `metadata`: up to 50 fields with a text, a number, true or false, or a list of texts. Documents of [a source](how-to/add-a-document-source.md) get those of the source.

```sh
curl $A/knowledge-bases/$KB/documents -H "$H" -H "$J" -d '{"file_id": "'$FILE'", "metadata": {"product": "X200", "year": 2026, "tags": ["price"]}}'
curl $A/knowledge-bases/$KB/search -H "$H" -H "$J" -d '{"query": "price", "filter": {"product": ["X200", "X300"], "year": {"gte": 2025}}}'
```

| Filter | Fits when |
|---|---|
| `{"product": "X200"}` | It is this value. A field that is a list has to contain it |
| `{"product": ["X200", "X300"]}` | It is one of them |
| `{"year": {"gte": 2025, "lt": 2027}}` | It is in this range: `gt`, `gte`, `lt`, `lte`, for numbers and for texts such as `2026-03-01` |
| `{"product": {"not": "X200"}}` | It is not, or the document has no such field |
| `{"path": {"prefix": "contracts/"}}` | It begins with this |

All fields have to fit. `filename`, `source` and `path` are there without metadata. An agent uses filters in two ways:

```json
{"knowledge": {"filter": {"public": true}, "filter_fields": ["product", "year"]}}
```

`filter` always counts and the model cannot change it. `filter_fields` are the ones the model may add by itself, for "what did the X200 cost in 2025?"; it is told their names, so call them what they are.

The database finds the documents that fit, and the vector store gets their ids. When more than `knowledge.max_filtered_documents` fit, it is asked for ten times as many passages instead, which are filtered afterwards; a filter that leaves out nearly everything can then miss some.

## Several knowledge bases

There is no limit. Create one for each set of documents that belongs together, and combine them for each agent:

```mermaid
flowchart LR
  sales([Agent sales]) --> products[(Products)] & prices[(Prices<br/>group sales)]
  support([Agent support]) --> products & returns[(Returns)]
  hr([Agent hr<br/>group hr]) --> handbook[(Handbook)]
```

- **The model knows them.** It is told the name and the description of each. It searches all at once, or one by name, and every passage says which one it is from.
- **The user decides what counts.** Knowledge bases with `allowed_groups` that the user is not in are left out, and the model does not hear of them.
- Subagents search the same knowledge bases as the agent that called them.

| You want | Do |
|---|---|
| One assistant that knows everything | One agent with all knowledge bases |
| The same assistant, but some documents only for some people | `allowed_groups` on these knowledge bases |
| The same for single documents | `allowed_groups` on the documents |
| Only some documents of a large knowledge base for one agent | `knowledge.filter` in the agent |
| Documents nobody else should even know about | `allowed_groups` on the agent as well |
| Similar documents that get mixed up, such as two product versions | A knowledge base for each, with the version in the name |
| A source that is not files, such as a ticket system | A [tool](how-to/add-a-tool.md) or an [MCP server](how-to/add-an-mcp-server.md) that searches there |

### Documents for some people

`allowed_groups` works on a knowledge base and on a single document. A document without groups is for everybody who may use its knowledge base.

```sh
curl -X PATCH $A/knowledge-bases/$KB/documents/$DOC -H "$H" -H "$J" -d '{"allowed_groups": ["hr"]}'
```

- It counts from the next question on. Nothing is indexed again, because the database decides, not the vector store.
- The rights are checked twice: before the search, so that closed passages do not take the place of open ones, and on what was found.
- The search call shows everything to whoever has `knowledge:read`. With `"groups": ["sales"]` it shows what somebody in this group would get.
- Answers that were given before stay in the conversations of those who asked.

## Keeping it up to date

[A document source](how-to/add-a-document-source.md) follows a folder, a bucket, a repository, Google Drive or a website, and also deletes what is gone there.

When the way of reading, cutting or searching changes, documents that are already there stay as they are until you index them again:

```sh
curl -X POST localhost:8000/v1/knowledge-bases/$KB/reindex -H "X-API-Key: $ADMIN_KEY"
```

They are read again from the file storage, one after the other, and are found as before until their turn comes. Needed after a change of `chunks`, `parser` or `language`, and when `search` needs something that was not stored: vectors after `words`, words after `vector`. Weights, fusion, filters and rights need nothing.

## Better results

First look at what is found, with [the search call](how-to/add-a-knowledge-base.md#3-look-at-what-is-found) or in the playground, which shows the passages of every answer. Then, in this order:

1. **An embedding model that fits.** `hash` only matches words and is for development. See [adapters.md](adapters.md#embedding).
2. **The text itself.** Is it complete, and are tables readable? If not, `parser.use: always`.
3. **A reranker.** With `rerank.url` the merged list has `rerank.candidates` passages, and the reranker picks the best. This helps most when the right passage is found but not among the first five.
4. **Other passages.** Smaller ones when answers are mixed from unrelated parts; `neighbours: 1` or larger ones when they lack context.
5. **Filters**, when similar documents are mixed up, such as two years of the same price list.
6. **The weight**, when codes and names are missed (`words_weight` up) or other wordings are (down).
7. **The language** of the search by words, when all documents share one.

Change one thing at a time and ask the same questions again. `wallet-assistant-admin eval-search` does that for you and compares several ways: [measure the search alone](how-to/add-an-evaluation.md#measure-the-search-alone).

## Change the embedding model

Vectors of two models cannot be compared, so a change means a new collection:

1. Set the new `embedding` values and another `vector.collection`, then restart.
2. Index every knowledge base again with `…/reindex`.
3. Delete the old collection in the vector store.

Until step 2 is done, only the search by words finds something. Do it on a second installation first if that is a problem.

## Where it is

| | Place | Encrypted by this application |
|---|---|---|
| Names, states, sources | Database, `knowledge_bases`, `files`, `documents`, `source_states` | no |
| Words and passages | Database, `passages` | no: what is encrypted cannot be searched. Empty with `search: vector` |
| Uploaded files | `storage`, see [adapters.md](adapters.md#file-storage) | yes, with `storage.encrypt` |
| Passages and vectors | `vector`, one collection for all knowledge bases, see [adapters.md](adapters.md#vector-store) | the passages with [`knowledge.encrypt_passages`](how-to/encrypt-passages.md), the vectors never |

Encrypt the disks if the documents need it. For a single machine without other servers use `sqlite` or `filesystem` for `vector.backend` and `storage.backend`. `make dev data=data/dev` does that by itself.
