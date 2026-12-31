# Graph flows

An agent decides itself what to do next. A flow does not: code says which step follows, and the model is asked only inside a step. This page helps to choose, and then to write one.

- [Flow or agent](#flow-or-agent)
- [Write one](#write-one)
- [What a step may do](#what-a-step-may-do)
- [Use it](#use-it)
- [When it waits or its process dies](#when-it-waits-or-its-process-dies)
- [When nobody knows what happened](#when-nobody-knows-what-happened)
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

Two libraries can run a flow, and one project can have flows of both:

| | pydantic-graph | LangGraph |
|---|---|---|
| Steps are | classes, and the type of `run` says what may follow | functions, joined by edges |
| Steps side by side | inside one step, with `asyncio.gather` | also as branches of the graph |
| State after each step | the last one | all of them: `GET /v1/flows/{id}/history` |
| Correct the state of a held flow | no | the fields in `editable` |
| State between requests of a conversation | no | with `keeps="conversation"` |

Import `Flow` from `wallet_assistant.agent_runtime.flows` for the first and from `wallet_assistant.agent_runtime.flows.langgraph` for the second. Both have the same `call`, `ask`, approvals and ledger.

### With pydantic-graph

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

### With LangGraph

It is a [`StateGraph`](https://docs.langchain.com/oss/python/langgraph/graph-api) of LangGraph. The state has `request`, what the user wrote, and `answer`, the result:

```python
async def write(state: State) -> dict[str, Any]:
    message = await steps().ask(f"Write the message this request asks for: {state.get('request')}", Message)
    return message.model_dump()


async def send(state: State) -> dict[str, Any]:
    try:
        sent = await steps().call("send_message", to=state["to"], text=state["text"])
    except Rejected:
        return {"why": "You did not approve it."}
    return {"answer": f"Sent. Reference: {sent['reference']}"}


def register(flows: Flows) -> None:
    graph = StateGraph(State)
    graph.add_node("write", write)
    ...
    flows.add(Flow("announce", "Write a message and send it once approved.", graph, uses=("send_message",)))
```

Add the graph as it is, without `compile`: the application decides where its steps are saved.

What the example does not show:

```python
Flow("send_money", "Send money to a person.", graph, uses=("find_person", "send_money"),
     editable=("text",),        # fields an operator may correct while the flow is held
     keeps="conversation")      # the next request in this conversation finds the state as the last one left it
```

A step may return only values that LangGraph can save: text, numbers, lists, objects of plain values, Pydantic models. Steps that are graphs of their own, and a `retry_policy`, are refused at the start, because their calls would have no lasting ids. Steps that run side by side may not ask the user; `flows.parallel_approvals: true` allows it, and the flow then goes on once every question is answered.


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
- When nobody knows whether a call was applied, `OutcomeUnknown` stops the flow. It is no `StepFailed`; let it pass.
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

`flows.save_by_name` sets it for single flows. With `restart` the steps run again after an approval, but the model is not asked again: they get the answers it gave before the flow waited. Its answers are saved at once, so the same holds after a crash. An approval counts for exactly the arguments the user saw.

A step that was interrupted runs again from its beginning. So:

- one changing call for each step, and nothing before it that may not happen twice;
- values the next step needs go into the state, not into variables of the module.

A call that is on the ledger is not sent again, whichever mode is set.

## When nobody knows what happened

A payment is on its way when the process dies, or the bank does not answer. Going on could pay twice, so the flow stops and is **held**:

```mermaid
flowchart LR
  call[Step calls a tool] --> known{Result known?}
  known -- yes --> next[Next step]
  known -- no --> look[Look it up with<br/>the idempotency key]
  look -- found --> next
  look -- not found --> held([Held])
  held --> op[Operator asks the<br/>other system, settles] --> again[New run goes on from<br/>the last saved step]
```

| Reason | What happened |
|---|---|
| `outcome_unknown` | A call left, and nobody knows whether it was applied |
| `arguments_changed` | The step ran again after a crash and wants something else than the first time |
| `action_unresolved` | An earlier call with the same target, perhaps from another conversation, has no known result |
| `run_failed` | The run ended while a call was under way |

The run fails with the code `needs_operator`, and the conversation stays usable. [Let a held flow go on](how-to/resume-a-held-flow.md) says what to do then.

`flows.changed_arguments` decides about the second case, but only if the first call certainly failed: `stop` (the default) waits for an operator, `ask_user` asks for an approval of the new call, `first_wins` keeps the first result and sends nothing. If the first call succeeded, or nobody knows, the flow always stops.

`GET /v1/flows` lists the flows of the user with their steps. With the scope `flows:read` it lists all of them, and `GET /v1/flows/{id}` shows the state with personal data hidden.

## Limits

- A flow cannot ask for approval in a one-off request without a conversation. It says so instead of running.
- Branching a conversation does not copy the state of its flows.
- `max_model_calls` of the agent also limits `ask`.
- Changing the steps of a flow while one is waiting: a removed or renamed step cannot be continued, and that run fails. Let waiting runs end first, or keep the old step.
- In Temporal a flow is one activity, however many steps it has. See [temporal.md](temporal.md).
