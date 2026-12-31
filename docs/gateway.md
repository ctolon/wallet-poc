# Sign-in at a gateway

Many companies let a gateway in front of all applications sign people in: it checks a session or a JWT and passes on who the user is. The application can use that identity in two ways.

| | API key with `act_as` | The method `gateway` |
|---|---|---|
| What the gateway sends | `X-API-Key` and `X-User-Id` | Only the user's id, under a name you choose |
| How the application knows that it is the gateway | The key | The address it connects from, and a shared secret if you set one |
| Rights | Those of the key | `chat`, nothing else |
| Choose it when | The gateway can add a secret header | The gateway only passes on identity headers |

With the first one a leaked address is worth nothing, so prefer it where you can. Both work with real users in production.

```mermaid
flowchart LR
  user([User]) -- session or JWT --> gw[Gateway<br/>checks it, removes X-User-Id,<br/>writes its own]
  gw -- X-User-Id: ada --> api[API]
  other([Anybody else]) -. X-User-Id: ada .-> api
  api -. 401 .-> other
```

## With an API key

```sh
wallet-assistant-admin create-key gateway --scope chat --scope act_as --group '*'
```

The gateway adds the key as `X-API-Key`, and the user as `X-User-Id`. `X-User-Groups` narrows the groups of the key to those of the user.

## With the method `gateway`

```yaml
auth:
  methods: [gateway, api_key]   # api_key for administrators and programs
  gateway:
    addresses: [10.0.3.0/24]    # where the gateway connects from
    user_header: X-User-Id
    groups_header: X-User-Groups  # optional, separated by commas
    secret: env:GATEWAY_SECRET    # optional, sent as X-Gateway-Secret
```

- Without `addresses` the application does not start. A range that contains every address is refused in production.
- What counts is the address of the connection itself. `X-Forwarded-For` cannot change that, whatever `FORWARDED_ALLOW_IPS` says.
- The identity headers of anybody else are ignored, so their request is answered with 401.
- A request with two values for the user is refused: then the gateway has added its own next to the one of the client.
- Administration needs an API key or a token with `admin`. A gateway user never gets it.
- If the gateway keeps people signed in with a cookie, another website could send requests in their name. `api.csrf` refuses those; name your own website in `api.cors_origins` if it has another address than the API.

### What the gateway has to do

1. Check the signature, the issuer, the audience and the lifetime of the token.
2. **Remove** the identity headers that a client sends, and only then write its own. Otherwise everybody can be anybody.
3. Pass `text/event-stream` on without buffering, and allow long answers: `runs.timeout_seconds` is 300.

### What the network has to do

Nobody but the gateway may reach the port of the API. In Kubernetes, name the gateway in `kubernetes/base/network-policy.yaml`. If other pods share the address range, set `secret` as well: addresses alone do not tell them apart.

## An example with Envoy

`make gateway` runs it: `docker-compose.gateway.yml` and `deploy/gateway/envoy.yaml`, with a key and tokens made by `scripts/gateway_token.py`. In outline:

Envoy checks the JWT, takes the claim `sub` and writes it over whatever the client sent:

```yaml
http_filters:
  - name: envoy.filters.http.jwt_authn
    typed_config:
      "@type": type.googleapis.com/envoy.extensions.filters.http.jwt_authn.v3.JwtAuthentication
      providers:
        company:
          issuer: https://login.example.com/
          audiences: [wallet_assistant]
          remote_jwks:
            http_uri: { uri: https://login.example.com/jwks.json, cluster: login, timeout: 5s }
          claim_to_headers: [{ header_name: x-user-id, claim_name: sub }]
      rules: [{ match: { prefix: / }, requires: { provider_name: company } }]
```

`claim_to_headers` replaces a header that is there already. Check that for every other gateway with this request, which has to end in the conversations of the token's user and not in those of `somebody-else`:

```sh
curl https://chat.example.com/v1/threads -H "Authorization: Bearer $TOKEN" -H "X-User-Id: somebody-else"
```
