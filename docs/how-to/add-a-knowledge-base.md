# Add a knowledge base

A knowledge base is data, so nothing is deployed and nothing restarts. How it works inside: [knowledge.md](../knowledge.md).

```mermaid
flowchart LR
  create[1. Create it] --> fill{2. Where are<br/>the documents?}
  fill -- a few files --> upload[Upload them]
  fill -- "S3, Git, Drive, a website" --> source[A document source<br/>keeps it in step]
  upload & source --> look[3. Look at what is found] --> agent[4. Name it in an agent]
```

## 1. Create it

```sh
A=http://localhost:8000/v1; H="X-API-Key: $ADMIN_KEY"; J="Content-Type: application/json"

curl $A/knowledge-bases -H "$H" -H "$J" -d '{
  "name": "Returns",
  "description": "How customers send things back",
  "allowed_groups": ["support"],
  "chunks": {"size": 800, "overlap": 100}
}'
```

Only `name` is required. The model reads `name` and `description` to choose between several knowledge bases, so say what is in this one and not in the others. `allowed_groups` limits who gets answers from it, see [below](#who-may-use-it). `chunks` replaces single values of `knowledge.chunks` for this one, and `search` the way it is searched, such as `{"words_weight": 0.8, "language": "german"}`: [all of them](../knowledge.md#where-to-set-them).

## 2. Fill it

```sh
curl $A/files -H "$H" -F "file=@returns.pdf"
curl $A/knowledge-bases/$KB/documents -H "$H" -H "$J" -d '{"file_id": "'$FILE'"}'
curl $A/knowledge-bases/$KB/documents -H "$H"      # until the status is `ready`
```

`$KB` and `$FILE` are the `id` of the answers before. The admin console does the same with a form. For more than a few files, or files that change, use [a document source](add-a-document-source.md) and leave this step out.

Two optional fields per document, which `PATCH $A/knowledge-bases/$KB/documents/$DOC` changes later without indexing again:

```json
{"file_id": "…", "metadata": {"product": "X200", "year": 2026}, "allowed_groups": ["support"]}
```

`metadata` is for [filters](../knowledge.md#filters), `allowed_groups` for [documents that not everybody may see](../knowledge.md#documents-for-some-people).

## 3. Look at what is found

```sh
curl $A/knowledge-bases/$KB/search -H "$H" -H "$J" -d '{"query": "free returns", "limit": 5}'
curl $A/knowledge-bases/$KB/search -H "$H" -H "$J" -d '{"query": "free returns", "filter": {"year": 2026}, "options": {"words_weight": 0.8}, "groups": ["support"]}'
```

These are the passages an agent would get, without a model. The second call tries a filter, other weights and the rights of a group. Ask five real questions. If the right passage is missing here, no prompt will repair the answer: see [better results](../knowledge.md#better-results).

## 4. Give it to an agent

```sh
curl -X PATCH $A/agents/$AGENT -H "$H" -H "$J" -d '{"config": {
  "system_prompt": "You answer questions about orders. Search before you answer, and name the document.",
  "tools": ["search_knowledge"],
  "knowledge_base_ids": ["'$KB'", "'$OTHER_KB'"],
  "knowledge": {"passages": 8, "filter": {"public": true}, "filter_fields": ["product", "year"]}
}}'
```

Only the fields in `config` that you send are changed. `knowledge` is optional: this agent only sees documents with `public: true`, and the model may narrow a search by product and year. There is no limit for the number of knowledge bases. `search_knowledge` searches all of them, or the one the model names; every passage says which one it is from.

## Who may use it

| `allowed_groups` of the agent | of the knowledge base | A user outside of the group |
|---|---|---|
| empty | empty | gets everything |
| empty | `["support"]` | may use the agent, and gets nothing from this knowledge base |
| `["support"]` | empty | is told that there is no such agent |

Where the groups of a user come from: [add-a-sign-in.md](add-a-sign-in.md#groups).

## Take it away

`DELETE /v1/knowledge-bases/{id}` removes the passages, the vectors and what a document source brought. Files that somebody uploaded stay until they are deleted with `DELETE /v1/files/{id}`. A source that still names the knowledge base creates it again, so remove the source first.
