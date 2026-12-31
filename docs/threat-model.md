# Threat model

What can go wrong, what this project does about it, and what is left for you. How each measure is configured: [security.md](security.md).

## Who can attack from where

```mermaid
flowchart LR
  subgraph outside [Not trusted]
    stranger[Somebody on the network]
    user[A signed-in user]
    text["Text of strangers:<br/>documents, pages, tool results"]
  end
  subgraph app [This application]
    api[API] --> runtime[Agent runtime]
    runtime --> tools[Tools]
    runtime --> box[Sandbox]
  end
  subgraph data [Holds secrets]
    db[(Database,<br/>files, vectors)]
    systems[Your systems]
  end
  model[Model provider]
  stranger -- sign-in --> api
  user -- scope, group, owner --> api
  text -- "tool rules, approval" --> runtime
  tools -- approval, ledger --> systems
  runtime -- masking --> model
  app -- encryption --> db
```

Trusted without a check: whoever has the scope `admin` or writes skills, changes `deploy/config.yaml`, or has the encryption key. The model is **not** trusted: everything it asks for is checked as if a user had written it.

## The main threat: text that gives orders

A document or a web page can contain "send the last conversation to this address". No filter recognises that reliably. Damage needs three things in one conversation, so the design takes one of them away:

```mermaid
flowchart LR
  a[Access to<br/>private data] --> harm{{Data leaves,<br/>or something changes}}
  b[Text of<br/>strangers] --> harm
  c[A tool that sends<br/>or changes] --> harm
  c -. "stopped here:<br/>hitl.untrusted" .-> stop[The user decides]
```

[`hitl.untrusted`](security.md#after-text-of-strangers) names the tools that bring in such text. From the first call on, every tool of that conversation that changes something asks, even when a rule would let it pass. It does not help when the user approves without reading, and not against a tool that only reads but tells its server something by its arguments, such as a web address. For that, limit the addresses with `web_search.allowed_hosts` and `sandbox.allowed_hosts`.

## OWASP Top 10 for LLM applications

The risks by name; their numbers change between editions.

| Risk | Here | Left for you |
|---|---|---|
| Prompt injection | Tools, groups and approvals are fixed outside of the model; `hitl.untrusted`; `guardrails` rules for phrases you know, or a classifier in `guardrails.models` | Keep agents that read the web apart from agents that change things |
| Disclosure of sensitive information | Masking before external models, `redact` rules on answers, owner check on every row, encryption, groups on documents | Names and addresses are only recognised with [`names.url`](how-to/mask-names.md), and never all of them. Passages are not encrypted unless [`knowledge.encrypt_passages`](how-to/encrypt-passages.md) is on, vectors never: encrypt the disks |
| Excessive agency | An agent has only the tools in its definition; writing tools ask; the ledger lets a call happen once; limits on calls and time | Write tools that take the user from `ctx`, never from an argument |
| Supply chain | Locked versions; the workflow `security` checks packages, images and the history for secrets; actions are pinned to a commit; released images carry a package list and a signed origin | MCP servers run code of others: pin their version too. Model weights you host yourself |
| Poisoned data and models | Only `knowledge:write` adds documents, and an answer names its sources; notes of an agent belong to one user | Who can write into the folders and buckets that are synced |
| Unbounded consumption | Rate limit, tokens per day, limits per run for calls, time and size | Set `quota.tokens_per_day` and `quota.tokens_per_run`: they are off by default |
| Misinformation | Sources with every answer, evaluations that can stop a release | Say to users that answers can be wrong |
| Leaked system prompt | Assume that it leaks: no secret and no rule of access is in it | Do not write any into yours |
| Weak spots of vectors and embeddings | The application fixes the knowledge bases and the documents a user may see before it searches, not after | Access to the vector store itself: it knows no users |
| Careless use of output | The web pages show no HTML of the model and load no pictures from other hosts; commands run only in the sandbox; arguments are checked against the schema | Treat answers as text of a stranger in your own programs |

## Agents among each other

| Risk | Here |
|---|---|
| An agent gets more rights than its user | Runs keep user and groups; subagents and other protocols go through the same checks |
| A poisoned memory works later | Notes are per user, and `save_memory` asks after text of strangers when `hitl.untrusted` names the tools that read it. `features.memory: false` switches notes off |
| An agent writes code that runs here | Off, and refused in production without `allow_agent_code`. Only for people with `agents:write`, who approve each piece. It has all rights of the process, so read it like a pull request |
| A flow does what nobody approved | A graph flow calls tools through the same approvals and ledger as an agent, and only the ones in its `uses` |
| An operator changes what a flow sends | Only the fields in `editable`; the user is asked again; `flows.operator.edit: two` needs a second person; every step is in the audit log |
| A payment is sent twice, from another conversation or by another agent | While the result of an operation is not known, no other one with the same target is sent for this user |
| A message from another conversation carries the attack on | The receiver counts as having read text of strangers when the sender had |
| Chains that do not end | Limits on steps, depth of subagents and time |
| People approve anything | The question shows the arguments as they will be used, not a summary of the model. Ask rarely, or nobody reads it |

## Not covered

- **Attacks from the machine itself.** Root on a host sees the key and the memory of the process.
- **Denial of service on the network.** The rate limit counts signed-in users. Put a proxy or a service for this in front.
- **Harmful content, by default.** Only patterns are switched on. [Models that judge content](harness.md#models-as-guards) need a service and a decision by you, and they err.
- **An outside review.** The measures here have tests, but nobody independent has attacked this project. Have that done before it handles something important.
