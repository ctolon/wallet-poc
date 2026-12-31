# Change the encryption key

This page is for a key in the settings, the default. When the application keeps its keys itself, it is one command: [keep-keys-in-a-kms.md](keep-keys-in-a-kms.md#change-the-key).

Do it when somebody has seen the key who should not have, when a person with access leaves, or as often as your rules say. The application keeps running.

```mermaid
flowchart LR
  a["1. New key into<br/>old_encryption_keys,<br/>start everything again"] --> b["2. Swap them,<br/>start everything again"] --> c[3. rotate-key] --> d["4. Remove the old key,<br/>start everything again"]
```

Every encrypted value carries the name of its key, so several keys can be in use at once. `security.encryption_key` encrypts; that one and all of `security.old_encryption_keys` decrypt.

1. **Make the new key known.** Processes start one after the other, and one that still runs with the old settings has to read what a new one writes.

   ```sh
   umask 077; openssl rand -base64 32 > deploy/secrets/encryption_key_new
   ```

   ```yaml
   security:
     encryption_key: file:/run/secrets/encryption_key
     old_encryption_keys: ["file:/run/secrets/encryption_key_new"]
   ```

   Start all processes again. With a single process, or when a short stop does not matter, begin with step 2.

2. **Swap the two**, so that `encryption_key` names the new file and `old_encryption_keys` the old one. Start all processes again. From now on everything new has the new key.

3. **Encrypt again what is there:**

   ```sh
   wallet-assistant-admin rotate-key
   ```

   It prints how many values it changed in each place: the columns of [persistence.md](../persistence.md#database), checkpoints, notes of agents, uploaded files. It can run beside the application, and be stopped and started again. Run it a second time: when every number is 0, nothing has the old key any more.

4. **Remove the old key** from `old_encryption_keys` and start all processes again. Keep it with your backups: a dump from before today can only be read with it.

| | |
|---|---|
| New files under `deploy/secrets` | Compose: name them under `secrets` of `docker-compose.yml`, as `encryption_key` is. Kubernetes: `make k8s-secrets` puts the whole folder into `app-secrets` |
| An error that names `old_encryption_keys` | Something is encrypted with a key that is not in the settings. Add that key again |
| `api_key_pepper` | Is no encryption key and cannot be changed like this: every API key would stop working |
| Temporal with `temporal_mode: workflow` | It keeps conversations with the key they were written with. Remove the old key only when no run is waiting any more and `queue.contents_days` have passed |
| Live events | Those of a run that is under way are in the event bus and stay there for `eventbus.ttl_seconds`. Remove the old key after that time |

If the key has leaked, changing it protects what is written from now on and what is in the database now. Copies that somebody already has stay readable with it.
