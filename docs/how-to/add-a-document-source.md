# Add a document source

A source keeps a knowledge base in step with a place outside: new files are added, changed ones are read again, and what is deleted there is deleted here.

```yaml
knowledge:
  sources:
    handbook:
      type: s3
      knowledge_base: Handbook # created if there is none
      bucket: company-docs
      path: handbook
      include: ["*.pdf", "*.docx"]
      exclude: ["drafts/*"]
      every_minutes: 60 # 0: only when asked
```

```mermaid
flowchart LR
  time[every_minutes<br/>or POST …/sync] --> list[List all files<br/>with their versions]
  list --> compare{Known?}
  compare -- new --> read[Read, cut, index]
  compare -- other version --> read
  compare -- same version --> skip[Nothing to do]
  compare -- gone there --> remove[Delete here]
```

## The types

| `type` | Needs | A changed file is noticed by |
|---|---|---|
| `filesystem` | `path`: a folder, such as a mounted network drive | size and time |
| `s3` | `bucket`; `path` as prefix; keys, or an IAM role; `url` for MinIO, Ceph and others. Extra `s3` | ETag |
| `github` | `repository: owner/name`, `ref`, `path`, `token` | Git hash |
| `gitlab` | `repository: group/project`, `ref`, `path`, `token`; `url` for your own server | Git hash |
| `google_drive` | `path`: the id of a folder that is shared with the service account; `credentials`: its JSON key. Extra `google_drive` | checksum, or time for Google's own formats |
| `web` | `urls`, `sitemaps` | content |

Secrets are references: `token: env:DOCS_TOKEN`, `credentials: file:/run/secrets/drive.json`. Give each only the right to read.

## Run it and look

```sh
curl -X POST localhost:8000/v1/document-sources/handbook/sync -H "X-API-Key: $ADMIN_KEY"
curl localhost:8000/v1/document-sources -H "X-API-Key: $ADMIN_KEY"
```

`counts` says how many files were added, updated, removed, unchanged and skipped. Skipped ones could not be taken; `problems` names the first of them and why, such as a format nobody can read or a file above `storage.max_file_mb`. One bad file does not stop the others. The admin console shows the same under Knowledge bases.

A worker with the role `scheduler` starts a sync, and one with the role `documents` does it.

**An empty place deletes nothing.** When a source that has documents here lists no file at all, the sync fails and the knowledge base stays: a wrong path or an unmounted drive looks the same as a folder somebody emptied. To really empty it, delete the knowledge base.

## Metadata and rights

```yaml
knowledge:
  sources:
    contracts:
      type: s3
      knowledge_base: Handbook
      bucket: company-docs
      path: contracts
      metadata: { kind: contract, public: false } # for filters
      allowed_groups: [legal] # only they get answers from these documents
```

Every document of the source gets both; a change counts from the next sync on, without reading the files again. The rights of single files in S3 or Drive are not taken over, so make one source for each audience. Several sources can fill one knowledge base. A [filter](../knowledge.md#filters) can also use `source` and `path`.

## A place of your own

A connector has three methods. Put it into `src/wallet_assistant/adapters/documents/sources.py`, below the others:

```python
@connector("notes_api")
class NotesApi:
    """Pages of our notes service."""

    def __init__(self, s: DocumentSourceSettings) -> None:
        token = s.token.get_secret_value() if s.token else ""
        self._http = httpx.AsyncClient(
            base_url=s.options["address"], timeout=s.timeout, headers={"Authorization": f"Bearer {token}"}
        )

    async def files(self) -> list[RemoteFile]:
        reply = (await self._http.get("/pages")).raise_for_status()
        return [RemoteFile(f"{p['title']}.md", version=p["updated_at"], address=p["id"]) for p in reply.json()]

    async def read(self, file: RemoteFile) -> bytes:
        return (await self._http.get(f"/pages/{file.address}/markdown")).raise_for_status().content

    async def close(self) -> None:
        await self._http.aclose()
```

```yaml
knowledge:
  sources:
    notes: { type: notes_api, knowledge_base: Notes, token: env:NOTES_TOKEN, options: { address: https://notes.example.com } }
```

- **`files` must raise when it cannot see everything.** What it leaves out is deleted. Follow every page of a list, and never return half of one after an error.
- `version` is any text that changes when the content does.
- `path` ends with the ending of the format, because that decides how the file is read. `include` and `exclude` look at it too.
- `address` is for you: whatever `read` needs to find the file again.
