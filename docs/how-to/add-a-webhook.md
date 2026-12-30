# Add a webhook

Your program hears that a run has ended or waits for the user, without asking again and again.

```sh
curl localhost:8000/v1/webhooks -H "X-API-Key: $ADMIN_KEY" -H "Content-Type: application/json" -d '{
  "url": "https://example.com/hooks/agents",
  "events": ["run.succeeded", "run.failed", "run.interrupted"]
}'
```

The answer holds the `secret`, once. Events are `run.succeeded`, `run.failed`, `run.cancelled`, `run.expired` and `run.interrupted`.

```mermaid
sequenceDiagram
  participant W as Worker
  participant Y as Your program
  participant A as API
  W->>Y: POST {id, event, created_at, data}
  Y->>Y: check signature and time
  Y-->>W: 2xx within webhooks.timeout
  Y->>A: GET /v1/runs/{id}
  A-->>Y: the answer
  Note over W,Y: no 2xx: again, up to webhooks.max_attempts
```

`data` holds ids and a status, never the answer: fetch that with a key that may read it.

## Check that it is from here

```python
import hashlib
import hmac
import time


def genuine(secret: str, header: str, body: bytes) -> bool:
    """`header` is X-Webhook-Signature. Use the body as it came, before parsing it."""
    parts = dict(x.split("=", 1) for x in header.split(","))
    expected = hmac.new(secret.encode(), parts["t"].encode() + b"." + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, parts["v1"]) and abs(time.time() - int(parts["t"])) < 300
```

- The same delivery can come twice. Remember `X-Webhook-Id` and ignore a repetition.
- Answer first and work later; a slow answer counts as a failed one.
- Addresses in private networks are refused. For development set `webhooks.allow_private_networks: true`; production does not accept that.

## Another event

`WEBHOOK_EVENTS` in `src/wallet_assistant/application/admin.py` lists what can be subscribed. `queue_webhooks` in `src/wallet_assistant/application/runs.py` writes the delivery in the same transaction as the change it reports. Do the same with yours: then no event gets lost, and none is sent for a change that did not happen.
