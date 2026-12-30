# Encrypt passages

Uploaded files and conversations are encrypted by the application. Passages, the pieces of documents that a search finds, are not: whoever can read the vector store or the database can read them. Usually encrypted disks and a login of its own for the vector store are the better answer. When the rules you work under ask for more, `knowledge.encrypt_passages` encrypts them before they leave the application.

```yaml
knowledge:
  search: vector
  encrypt_passages: true
```

| | Off, the default | On |
|---|---|---|
| Text and heading in the vector store | readable | encrypted |
| Words in the table `passages` | readable | not stored |
| Passages that an answer names as its sources | readable | encrypted |
| Vectors | readable | **readable** |
| Names of files and documents, metadata, groups | readable | readable |
| Search by meaning, reranking, sources in answers | yes | yes |
| Search by words, `hybrid`, `neighbours` | yes | **no** |

What you give up is real: exact names, numbers and rare words are found worse without the search by words. Measure it before you decide: [measure the search alone](add-an-evaluation.md#measure-the-search-alone).

**Vectors are not random numbers.** With the same embedding model, somebody can tell what a passage is about, and models exist that write back a good part of a short text. They must stay readable to be compared. So this protects against somebody who reads the tables, not against somebody who takes the time.

## Switch it on

1. Set both values and start all processes again. Knowledge bases with a `search` of their own other than `vector` are refused when they are indexed: change them first.
2. Index every knowledge base again with `POST /v1/knowledge-bases/{id}/reindex`. Until then old passages are found as before, and stay readable in the store. With `milvus` take a new `vector.collection` first, because an old one has too little room for encrypted text.
3. Answers from before keep their sources as they were written.

Back again: set `encrypt_passages: false` and index again. Both forms can be read at any time, so nothing stops working in between.

## When the key changes

`rotate-key` encrypts the sources of answers again, but not what is in the vector store. Index the knowledge bases again before you remove the old key: [change-the-encryption-key.md](change-the-encryption-key.md).
