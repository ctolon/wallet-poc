# Let a held flow go on

A graph flow stops by itself when going on could do something twice. Its run ends with the code `needs_operator`, the alert `FlowsHeld` fires, and the user reads that somebody has to look at it. The conversation can be used in the meantime.

```mermaid
flowchart TD
  held([Flow is held]) --> why{Why?}
  why -- outcome_unknown --> ask[Ask the other system:<br/>was it applied?]
  why -- arguments_changed --> first[The first call has a result.<br/>Does it count?]
  why -- action_unresolved --> other[Settle the earlier call<br/>with the same target]
  ask --> settle[Settle the call]
  first -- yes --> accept[Settle it as `accept`]
  first -- no --> close[Give the flow up]
  settle --> ok{Is its state right?}
  accept --> ok
  other --> ok
  ok -- no --> edit[Correct a field] --> go
  ok -- no --> close
  ok -- yes --> go[Let it go on]
```

You need a key with the scopes `flows:read` and `flows:write`, or a shell on the server. The web application has the same under **Administration, Flows**.

1. **Find it.**

   ```bash
   wallet-assistant-admin flow-runs --status held
   wallet-assistant-admin flow-run show FLOW
   ```

   `unresolved` lists what keeps it from going on, `warnings` what was done already.

2. **Ask the other system** what became of the call. Its idempotency key is `flow:` and the id of the call.

3. **Record the answer.** With `--value` the next step goes on as if the other system had answered that:

   ```bash
   wallet-assistant-admin flow-run settle FLOW CALL succeeded --note "in their list, 12:03" --value '{"reference": "TR-7"}'
   wallet-assistant-admin flow-run settle FLOW CALL failed --note "they never got it"
   ```

   After `failed` the step gets a failure. The flow does not send the call again. If it is still wanted, the user asks again and approves it again.

4. **Correct the state**, if that is what is wrong. Only in flows written with LangGraph, only fields that the flow names in `editable`, and only if the same steps follow:

   ```bash
   wallet-assistant-admin flow-run edit FLOW --values '{"text": "corrected"}' --reason "a typo"
   ```

5. **Let it go on**, or give it up:

   ```bash
   wallet-assistant-admin flow-run resume FLOW --reason "settled with the bank"
   wallet-assistant-admin flow-run close FLOW --reason "the customer does not want it any more"
   ```

It goes on from the last saved step, in a new run of the same conversation. Steps that are done are not repeated. What the user approved for a call that was not sent counts no more, so they are asked again.

## Who may do it

```yaml
flows:
  operator: { edit: two, resume: two } # off, one (the default) or two
```

With `two`, `edit` and `resume` make a proposal, and somebody else approves it: `wallet-assistant-admin flow-run approve PROPOSAL --by bob`. Any change to the flow in between makes the proposal void. On the command line `--by` says who you are, and nobody checks it: whoever has a shell there can do more than this anyway. Over the API the key or the token tells.

Every look at the state, every settled call and every change is in the audit log under `flow:FLOW`.

## Keep in mind

- **Headers of the client are missing** when an operator lets a flow go on. A tool of an MCP server with `forward_headers` works again once the user has approved something, because their request brings the headers.
- A flow whose code has changed since may not find its step. Then close it.
