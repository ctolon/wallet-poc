# React to an incident

A secret has leaked, an agent does harm, or an account was taken over. First stop it, then find out what happened, then repair. Try the commands once before you need them.

`$KEY` is an administrator key, and `api` the address of the API.

## Stop it

| What | How | Works |
|---|---|---|
| One agent | `curl -X PATCH api/v1/agents/{id} -H "X-API-Key: $KEY" -H "Content-Type: application/json" -d '{"allowed_groups": ["nobody"]}'`, with a group that nobody is in. Its conversations stay | For the next message |
| One answer | `POST /v1/runs/{id}/cancel` | At once; a call that was already sent to another system comes to its end |
| One tool, everywhere | Take it out of the settings, or let it wait for the user with `hitl.tools`: [live-configuration.md](../live-configuration.md) | For the next answer |
| One API key | `DELETE /v1/admin/api-keys/{id}`; `GET /v1/admin/api-keys` lists them | At once |
| One user | At your identity provider, or at the gateway | When their token expires |
| Everything | Stop `api` and all workers. Nothing is lost: open answers go on later | At once |

## A secret has leaked

| Secret | Replace it | What stops working |
|---|---|---|
| An API key | `POST /v1/admin/api-keys/{id}/rotate` with `{"grace_seconds": 0}` | Programs with the old key, until they have the new one |
| `web_api_key`, the key of the web application | Delete `deploy/secrets/web_api_key`, run `deploy/init.sh`, start `migrate` and `web` again. **Then revoke the old key**, which is named `web`: a new one does not end it | Nothing, if you revoke last |
| `web_session_secret` | The same without the revoking | Everybody signs in again |
| `encryption_key` | [change-the-encryption-key.md](change-the-encryption-key.md) | Nothing. Copies that somebody already has stay readable with it |
| `api_key_pepper` | Alone it opens nothing: it is only useful together with the database. A new one makes every API key invalid, so create new keys right after it | Every API key. In the audit log, the same person has another pseudonym from then on |
| Password of PostgreSQL, Redis or the queue | Create a second user, change the setting, restart, delete the first user | Nothing |
| Key of a model provider | At the provider; then `app.env` or the secret manager, and restart | Answers, between the two steps |

In Kubernetes change the Secret `app-secrets` or `app-env`, then `kubectl rollout restart deploy`.

## Find out what happened

- `GET /v1/admin/audit-logs?action=…&resource=…`: who did what. `wallet-assistant-admin verify-audit` shows whether somebody changed the log.
- `wallet-assistant-admin actions`: calls to other systems whose outcome is not known. Ask the other system, then `settle` them.
- `wallet-assistant-admin flow-runs --status held`: graph flows that stopped because of such a call. [Let them go on](resume-a-held-flow.md) or close them.
- `GET /v1/admin/usage`: runs and tokens for each day and agent. A stolen key shows up as a jump.
- The logs have an `X-Request-ID` for each request, which every answer of the API also carries.
- The alert `SignInsRefused` and the metric `agentburst_sign_ins_refused_total`: somebody was guessing.

## Repair

1. Undo in the other systems what an agent did. The action ledger has the results of each call, and the approvals have the arguments.
2. Look at the notes of the users concerned (`/v1/memories`): text of a stranger that got in there works in every later conversation.
3. Delete the document that carried the instructions, if there was one.
4. Close the way it came in: name the tool in `hitl.untrusted`, or add [a guard](add-a-guard.md). [threat-model.md](../threat-model.md) lists the usual ways.
5. Add the case to your evaluations, so that it is noticed when it comes back.
