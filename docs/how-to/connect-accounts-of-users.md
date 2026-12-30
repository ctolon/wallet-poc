# Connect accounts of users

An MCP server for a calendar or a CRM should act for the person in the conversation. `mcp_servers.<name>.auth` says how it learns who that is.

```mermaid
flowchart TD
  q1{Does the server know<br/>your users?} -- no --> app[client_credentials<br/>or a fixed header]
  q1 -- yes --> q2{Same company sign-in<br/>here and there?}
  q2 -- yes --> ex[token_exchange<br/>no click for the user]
  q2 -- no --> q3{Does the server<br/>offer OAuth?}
  q3 -- yes --> oauth[oauth<br/>user signs in once]
  q3 -- no --> key[user_key<br/>user pastes a key]
```

## Users sign in at the server

```yaml
mcp_servers:
  calendar:
    url: https://calendar.example.com/mcp
    tools: [list_events, add_event]
    definitions: config/calendar-tools.json # the server shows its tools only to signed-in users
    auth:
      type: oauth
      redirect_uri: https://app.example.com/mcp/callback
      issuer: https://login.example.com
      client_id: wallet_assistant
      client_secret: env:CALENDAR_CLIENT_SECRET
```

```mermaid
sequenceDiagram
  actor U as User
  participant W as Your application
  participant A as This API
  participant L as Sign-in service
  participant S as MCP server
  U->>W: What is on my calendar?
  W->>A: run
  A-->>W: run waits: connect "calendar", with a url
  W-->>U: Sign in at login.example.com
  U->>L: signs in and agrees
  L-->>W: back to redirect_uri with a code
  W->>A: POST /v1/mcp/callback, as the same user
  A->>L: code for tokens
  A->>A: tokens stored encrypted
  U->>W: Done
  W->>A: resume
  A->>S: call with the token of the user
```

1. Register your application at the sign-in service with the `redirect_uri`. Services that accept a Client ID Metadata Document need no registration: publish the document and set `client_metadata_url`. With neither, the application tries to register itself, which many services refuse.
2. The page at `redirect_uri` sends its whole address on:

   ```bash
   curl -X POST "$API/v1/mcp/callback" -H "X-API-Key: $KEY" -H "X-User-Id: ann" -H "Content-Type: application/json" \
     -d '{"url": "https://app.example.com/mcp/callback?code=…&state=…"}'
   ```

   The web client has this page at `/mcp/callback`.

   For the playground set `redirect_uri` to its own address, such as `http://localhost:8000/playground`.

3. The user goes back to the conversation and answers "Done". The run goes on where it stopped.

Only the user who started a sign-in can finish it. A link that somebody else sends them connects nothing. Refresh tokens are used on their own; when the service refuses one, the next call asks the user to sign in again.

## Users enter a key

For servers without OAuth, where users create a key in their profile:

```yaml
    auth: { type: user_key, header: X-API-Key, prefix: "", hint: "Create a key at crm.example.com under Profile, API keys" }
```

The first call of a user makes the run wait with the hint. The client stores the key with `PUT /v1/mcp/servers/crm/key` and answers "Done". The key never goes through the conversation, so neither the model nor the history sees it.

## The sign-in of your company

`token_exchange` trades the token the user came with for one that is meant for the server. Nobody clicks anything, and the server sees the user:

```yaml
    auth:
      type: token_exchange
      issuer: https://sso.example.com/realms/staff
      client_id: wallet_assistant
      client_secret: env:SSO_CLIENT_SECRET
      scopes: [crm.read]
      audience: crm
```

`exchange: entra` uses the on-behalf-of request of Microsoft Entra ID instead of RFC 8693. The clients have to send the user's own bearer token (`auth.jwt`). The traded token belongs to that sign-in: a run that comes without a token, such as one of a schedule, does not get it and the tool says so. Runs in the background keep the header encrypted until they end.

## The application signs in

`client_credentials` gets a token for the application and renews it. The server sees one caller for all users, so the same caution holds as for a fixed header.

```yaml
    auth: { type: client_credentials, issuer: "https://login.example.com", client_id: wallet_assistant, client_secret: "env:REPORTS_SECRET", scopes: [reports.read] }
```

## What the API offers

| | |
|---|---|
| `GET /v1/mcp/servers` | Each server with `connected` for this user; `null` when users have nothing to connect |
| `POST /v1/mcp/servers/{name}/connect` | Start a sign-in without a conversation; answers with the `url` |
| `POST /v1/mcp/callback` | Finish it |
| `PUT /v1/mcp/servers/{name}/key` | Store a key |
| `DELETE /v1/mcp/servers/{name}/connection` | Forget tokens or key. Tokens are also withdrawn at the sign-in service if it offers that. A key stays valid until the user deletes it in their account there |

Tokens and keys are in the table `credentials`, encrypted like messages ([keys](keep-keys-in-a-kms.md)). `POST /v1/privacy/erase` deletes them, and the export leaves them out.

## Try it without a service

`tests/integration/test_mcp.py` starts a small sign-in service and a protected server, and goes through all four types. For a server on your own machine without TLS set `allow_http: true`. Production does not start with it.
