# Back up and restore

```mermaid
flowchart LR
  subgraph must [Back up]
    keys[Keys:<br/>encryption_key, api_key_pepper]
    db[(PostgreSQL)]
    files[(Uploaded files)]
    conf[config.yaml, app.env]
  end
  subgraph may [Comes back by itself]
    queue[Queue]
    bus[Event bus]
    vectors[(Vector store)]
  end
  db -- outbox --> queue
  files -- reindex --> vectors
```

| | Without it |
|---|---|
| `encryption_key` | Conversations, notes, uploaded files and images cannot be read. There is no way around it. With `security.keys` a KMS or stored keys take part, see [keep-keys-in-a-kms.md](keep-keys-in-a-kms.md#back-up). After [changing it](change-the-encryption-key.md), older backups need the older key |
| `api_key_pepper` | No API key works, and the audit chain no longer names the same pseudonyms |
| PostgreSQL | Everything is gone: agents, conversations, approvals, the action ledger |
| Uploaded files | Documents can still be searched, but not indexed again |
| Vector store | Nothing is lost, but indexing again takes time and calls to the embedding model |
| Queue, event bus | Nothing. Jobs are published again from the database |

Keep the keys apart from the dump. Whoever has both can read every conversation.

If `persistence.checkpoints` or `persistence.agent_files` is `filesystem`, the folder `persistence.path` belongs to the backup as well.

## Back up

Database first, files second. A file that came in between is then in the backup without its row, which harms nobody. The other way round, a document would have a row and no file.

```sh
umask 077; B=backup/$(date +%F); mkdir -p $B
docker compose exec -T postgres pg_dump -U wallet_assistant -Fc wallet_assistant > $B/database.dump
docker compose exec -T api tar -C /data/files -cf - . > $B/files.tar        # with storage.backend: filesystem
cp deploy/config.yaml app.env $B/
cp deploy/secrets/encryption_key deploy/secrets/api_key_pepper /somewhere/else/
```

`pg_dump` works while the application runs, and the dump shows one moment. For large installations use what your PostgreSQL offers: physical backups with a WAL archive bring back any minute, not only last night.

Files in a bucket need no copy of your own if the bucket keeps versions. The vector store has snapshots of its own; they are worth it when indexing again would take hours.

## Restore

```mermaid
flowchart LR
  stop[Stop API and workers] --> keys[Put the keys back] --> db[Restore into an<br/>empty database] --> migrate[migrate] --> check[dry-run,<br/>verify-audit]
  check --> files[Files] --> vectors[Index again] --> start[Start]
```

1. Stop everything that writes, and put `encryption_key` and `api_key_pepper` back into `deploy/secrets`.

   ```sh
   docker compose stop api worker     # with docker-compose.workers.yml also worker-documents, worker-webhooks and worker-scheduler
   ```

   In Kubernetes switch off the automatic sync of Argo CD first, which would start everything again, and delete the autoscalers. Then `kubectl scale deployment --all --replicas=0`. After the restore run the job `migrate` again and switch the sync on: it brings back the rest.
2. Restore into an empty database. Do not restore over the old one: rename it and look at it later.

   ```sh
   docker compose exec -T postgres psql -U wallet_assistant -d postgres -c 'ALTER DATABASE wallet_assistant RENAME TO agentburst_old' -c 'CREATE DATABASE wallet_assistant'
   docker compose exec -T postgres pg_restore -U wallet_assistant -d wallet_assistant --exit-on-error < $B/database.dump
   ```

3. Bring the schema to the version of the code, and check.

   ```sh
   docker compose run --rm api wallet-assistant-admin migrate
   docker compose run --rm api wallet-assistant-admin verify-audit
   docker compose run --rm api wallet-assistant-admin dry-run
   ```

4. Put the files back. `tar` runs as the user of the application here; files that `docker compose cp` brings belong to root, and the application could not change them.

   ```sh
   docker compose run --rm -T api tar -C /data/files -xf - < $B/files.tar
   ```

5. The vector store may be newer than the database and hold passages of documents the database does not know. Set another `vector.collection`, start, and index every knowledge base again with `POST /v1/knowledge-bases/{id}/reindex`. With a snapshot from the same time this step is not needed.

## What happened after the backup

The other systems did not go back in time. Before users return:

- **Actions.** What agents did after the backup is missing from the ledger. If a conversation repeats it, nothing recognises the second call. `wallet-assistant-admin actions` lists the calls that were open at the time of the backup; ask the other system and `settle` them.
- **Runs and approvals.** Runs that were under way continue, and an approval that was answered later waits again, until it expires.
- **Schedules.** The ones that were due in the meantime run once when the scheduler starts. Start the workers without the role `scheduler` if you want to look first.
- **Webhooks.** Deliveries that were open are sent again. Receivers recognise them by their id.
- **Deleted data.** Whoever was erased with `/v1/privacy/erase` after the backup is back. Keep a list of these requests outside the database and repeat them.

Practise it once on another machine. A backup nobody has restored is a hope.
