# Add a way to sign in

This project has no table of users and no registration. People sign in where your organisation already manages them, and programs get a key.

```mermaid
flowchart TB
  who{Who calls?} -- a program that signed<br/>its users in itself --> act["API key with act_as<br/>X-User-Id, X-User-Groups"]
  who -- a program of its own --> key[API key with chat]
  who -- "people, over Keycloak, Entra ID, Okta, …" --> oidc[oidc]
  who -- people, with tokens you issue --> jwt[jwt]
  who -- a few people, for a test --> basic[basic]
```

## An API key

```sh
wallet-assistant-admin create-key reporting --scope chat --group finance
```

It is shown once. `POST /v1/admin/api-keys` does the same and takes `expires_at`; `…/rotate` replaces a key and lets the old one work for a while.

## An identity provider

```yaml
auth:
  methods: [api_key, oidc] # any number, side by side
  oidc:
    issuer: https://idp.example.com/realms/main
    audience: wallet_assistant
    user_claim: sub
    groups_claim: realm_access.roles
```

The keys of the provider are found over its discovery document. Register this service there as an API, and `audience` as its name. `jwt` takes a key directly instead, `oauth2` asks the provider about every token: [security.md](../security.md#sign-in).

## Groups

A group decides which [agents](add-an-agent.md) and [knowledge bases](add-a-knowledge-base.md) with `allowed_groups` somebody may use. The names are the ones your organisation has already.

| Way to sign in | Groups come from |
|---|---|
| `jwt`, `oidc`, `oauth2` | `groups_claim`, a list or words separated by spaces; `a.b` for a claim inside another |
| `basic` | `auth.basic.users.<name>.groups` |
| API key | `--group`; `*` means every group |
| API key with `act_as` | `X-User-Groups: finance, sales`. The key must have every group it names, otherwise the answer is 403. So a gateway for everybody needs `--group '*'` |

The web application is such a gateway. It reads the groups from the token of the user and sends them:

```sh
# .env
OIDC_GROUPS_CLAIM=realm_access.roles
OIDC_GROUPS_MATCH=agentburst-* # only these; the session cookie has room for about 2000 characters
```

Its key gets `--group '*'` when it is created. A key from an earlier version keeps the groups it had: withdraw `web` under `/v1/admin/api-keys` and start again, and `ensure-key` registers it anew. Groups are read at sign-in, so a change counts from the next one.

With `act_as` and no `X-User-Groups`, the user is in no group. The scope `admin` is in every group.

A schedule and a run in the background keep the groups its user had when it was created. When somebody leaves a group, new requests see that at once, and their schedules have to be deleted.

## Passwords

For a test or a handful of people. `wallet-assistant-admin hash-password` prints the hash for `auth.basic.users`. After `auth.basic.attempts` wrong passwords in `auth.basic.attempts_minutes`, that name has to wait at that address.

## A method that does not exist yet

A class with the methods of the port `Authenticator` turns a credential into a `Principal`: user, scopes, groups. Look at `src/wallet_assistant/adapters/auth/basic.py`, choose it in `src/wallet_assistant/adapters/auth/logins.py`, and add its name to `auth.methods` in `src/wallet_assistant/config/settings.py`. Often a proxy in front that signs people in and calls with `act_as` is less work.
