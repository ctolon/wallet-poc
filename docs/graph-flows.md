# Graph flows

An agent decides itself what to do next. A flow does not: code says which step follows, and the model is asked only inside a step. This page helps to choose, and then to write one.

- [Flow or agent](#flow-or-agent)
- [Write one](#write-one)
- [What a step may do](#what-a-step-may-do)
- [Use it](#use-it)
- [When it waits or its process dies](#when-it-waits-or-its-process-dies)
- [Limits](#limits)

## Flow or agent

| | Agent | Flow |
|---|---|---|
| Order of the steps | the model decides | code decides |
| Good for | questions nobody can foresee | a process with rules: a payment, an application, a report |
| Model calls | one for each step and more | only where a step asks for one |
| A step can be left out | yes, the model may forget it | no |
| Changing it | the definition, without a deployment | code, with a deployment |

Take a flow when a missing step would be a mistake. Take an agent when you cannot draw the way.

Both together work in two directions, also at once:

| | Who leads | Example |
|---|---|---|
| Agent with a flow as a tool | the agent talks to the user and hands over the part with rules | a chat in which money can be sent |
| Flow with an agent in a step | code says what happens when, and one step looks around by itself: `ask(…, tools=[…])` | an application: check, let the agent research, decide, ask for approval |

```mermaid
flowchart LR
  q([Task]) --> a{Can you draw<br/>the way?}
  a -- no --> agent[Agent]
  a -- yes --> b{Must every step<br/>happen?}
  b -- no --> agent
  b -- yes --> c{Does it begin with<br/>a free conversation?}
  c -- yes --> both[Agent with the<br/>flow as a tool]
  c -- no --> flow[Agent with `flow`]
```

## Write one

One file in `src/wallet_assistant/agent_runtime/flows/own/`, found by itself. The example there, `announcement.py`, writes a message, asks the user, and sends it:

```mermaid
stateDiagram-v2
  [*] --> Write
  Write --> Send: fits
  Write --> Refuse: too long
  Send --> [*]: sent
  Send --> Refuse: not approved
  Refuse --> [*]
```

Steps are classes of [pydantic-graph](https://pydantic.dev/docs/ai/graph/); what `run` returns is the next one:

```python
@dataclass
class Write(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> Send | Refuse:
        message = ctx.state.message = await ctx.deps.ask(f"Write the message this request asks for: {ctx.deps.request}", Message)
        return Send() if len(message.text) <= 1000 else Refuse("The message would be too long.")


@dataclass
class Send(BaseNode[State, Steps, str]):
    async def run(self, ctx: Ctx) -> End[str] | Refuse:
        try:
            sent = await ctx.deps.call("send_message", to=ctx.state.message.to, text=ctx.state.message.text)
        except Rejected:
            return Refuse("You did not approve it.")
        return End(f"Sent. Reference: {sent['reference']}")


def register(flows: Flows) -> None:
    flows.add(Flow("announce", "Write a message and send it once approved.",
                   start=Write, steps=[Write, Send, Refuse], state=State, uses=("send_message",)))
```

The state is a dataclass or a Pydantic model whose fields have defaults. It and the fields of the steps are saved as JSON.

`wallet-assistant-admin flows announce` draws it from the code, so the picture in your documentation can be made again after a change. Switch flows on:

```yaml
features:
  graph_flows: true
```

## What a step may do

| | |
|---|---|
| `call("send_message", to=…, text=…)` | Calls a registered tool. Approval rules, the action ledger, the audit log and the metrics are the same as for an agent. The result comes back as a value |
| `ask("…", Message)` | Asks the model of the agent once. With a class, the answer is an object of it. Masking, fallback models, guardrails and quotas count |
| `ask("…", Report, tools=["search_knowledge"])` | The same as an agent of its own: the model calls these tools as often as it needs, then answers. They have to be in `uses`, and none may need an approval |
| `call("ask_user", question=…)` | Asks the user and returns what they write. Put `ask_user` into `uses` |

- A tool that is not in `uses` is refused. If one in `uses` is switched off, the flow is left out and the log says so.
- When the user does not approve, `call` raises `Rejected`; when a tool fails, `StepFailed`. A step can catch them. If none does, the flow ends and the message is its answer.
- Independent reading calls can run at the same time inside one step with `asyncio.gather`.

## Use it

**In place of the model.** The agent then has every way in that others have: `invoke`, `stream`, `runs`, the OpenAI API, schedules.

```json
{"slug": "announce", "name": "Announcements", "config": {"system_prompt": "You write short, friendly messages.", "flow": "announce"}}
```

`system_prompt`, `model` and the other model settings count for the steps that use `ask`. `tools`, `subagents`, `response_schema`, `rubric` and `routes` are refused, because nothing would use them. The flow gets the last message of the user, not the conversation before it.

**As a tool.** Name it in `tools` of an agent or a subagent, like any other tool. It gets one text, `request`.

Clients see each step as `tool.progress` and each call as `tool.started` and `tool.completed`.

## When it waits or its process dies

```mermaid
sequenceDiagram
  participant A as Process 1
  participant DB as Database
  participant U as User
  participant B as Process 2
  A->>DB: step 1 done, step 2 begins
  A->>DB: waits for approval
  Note over A: may end now
  U->>B: approve
  B->>DB: read step and state
  B->>B: step 2 again, now with the approval
  B->>DB: ledger: sent once
```

| `flows.save` | Kept | After a crash or an approval |
|---|---|---|
| `steps`, the default | the step and the state before each step | goes on with the step it was in |
| `restart` | what the user decided, and what the model answered up to then | starts again from the first step |

`flows.save_by_name` sets it for single flows. With `restart` the steps run again after an approval, but the model is not asked again: they get the answers it gave before the flow waited. After a crash it is asked again and may write something else; then the user is asked again as well, because an approval counts for exactly the arguments they saw.

A step that was interrupted runs again from its beginning. So:

- one changing call for each step, and nothing before it that may not happen twice;
- values the next step needs go into the state, not into variables of the module.

A call that is on the ledger is not sent again, whichever mode is set.

## Limits

- A flow cannot ask for approval in a one-off request without a conversation. It says so instead of running.
- `max_model_calls` of the agent also limits `ask`.
- Changing the steps of a flow while one is waiting: a removed or renamed step cannot be continued, and that run fails. Let waiting runs end first, or keep the old step.
- In Temporal a flow is one activity, however many steps it has. See [temporal.md](temporal.md).
