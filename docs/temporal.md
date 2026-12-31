# Temporal

With `queue.backend: temporal` every job is a workflow. Temporal shows it in its web page, hands it to a worker, and keeps what happened. When a worker dies, the scheduler of the application starts the run again, [see below](#when-something-fails). `queue.temporal_mode` decides how much of a run it sees.

| | `job` (default) | `steps` | `workflow` (experimental) |
|---|---|---|---|
| One activity is | the whole run | one answer of the model, or the tools that it called | one request to a model, or one tool |
| The web page shows | that a run is going on, its attempts, how it ended | also every step, with the names of the tools, and how long each took | also what subagents, guards and summaries do, each on its own |
| Temporal keeps of the conversation | nothing | nothing | all of it, encrypted. Large pieces go to your database or file storage |
| Another worker can take over | after a crash | after every step | at any time: a new worker reads what was done and goes on |
| `invoke` and `stream` | run in the API process, Temporal does not see them | go through Temporal as well, so workers must be running | as in `steps` |
| An update of the application | does not matter | does not matter | may break off answers that are being written, [see below](#updates) |
| Time added | none | about 0.07 seconds for each step, and the way through the queue at the start | 0.3 to 0.5 seconds for each answer |

Take `job` unless you want to look at single steps, or answers are so long that a worker should not have to stay for all of them; then take `steps`. `workflow` is for those who want to see and repeat every single call. Changing the mode needs no migration: runs that are under way end in either mode, and API and workers may differ for a while.

```yaml
queue:
  backend: temporal
  temporal_mode: steps
```

## What happens in `steps`

```mermaid
sequenceDiagram
  participant T as Temporal
  participant W as Any worker
  participant D as Database
  T->>W: activity "run.execute"
  W->>D: claim the run, read its checkpoint
  W->>W: the model answers with a tool call
  W->>D: save the step, give the run back
  W-->>T: "tools: search_documents"
  T->>W: activity "tools: search_documents"
  W->>D: claim, run the tool, save, give back
  W-->>T: "model"
  T->>W: activity "model"
  W->>D: claim, last answer, run ends
  W-->>T: nothing follows
```

The workflow is a loop: call the activity until it says that nothing follows. It decides nothing about the agent, so a new version of an agent, a prompt or this application never breaks a workflow that is under way.

- **The checkpoint is the truth, Temporal the clock.** A step reads the conversation from the encrypted checkpoints and writes it back there. Temporal gets ids, kinds of jobs and names of tools, nothing of the conversation.
- **A run given back is `queued` for a moment.** Its lease goes with it. A process that stalled and comes back holds an old lease, so its tools are refused and its result is not saved.
- **Limits count the whole answer.** `max_model_calls`, `max_tool_calls`, `max_delegations`, `max_same_calls`, the token limit and `cancel` work as in one piece. After a summary of a long conversation has replaced earlier messages, only the calls that are left count.
- **Approvals end the workflow.** Nothing waits in Temporal for a person. The decision starts another workflow for the same run.

### Where a step ends

After an answer of the model that calls tools, and after those tools. All tools of one answer belong to one step, because stopping while one of them still runs could cut off a call that changes something. A subagent belongs to the step of the call that started it; its own steps are saved, so after a crash it continues instead of starting again.

### What is different

- `watch_every`, `verify_commands`, `background_tools` and a `remind_every` above 1 of an agent count or wait within one process. Every step begins anew, so an agent that asks for them is refused.
- `judge_calls`: when the token limit is reached while the judge is asked, its call is blocked, and the answer ends without it.
- `runs.timeout_seconds` holds for each step, not for the whole answer. The number of steps has its own limits.
- The metric for the duration of a run covers its last step.
- What a model thought before a tool call (`keep_reasoning`) is only in memory, so the next step does not have it. Use `job` if your models need it.
- When the answer is checked against a `rubric`, the count of revisions (`max_revisions`) starts again when the model calls tools in between. `max_model_calls` still ends it.

## What happens in `workflow`

```mermaid
sequenceDiagram
  participant A as API
  participant J as Worker, job
  participant T as Temporal
  participant W as Worker, agent
  A->>T: job "run.execute", through outbox and queue
  T->>J: activity "run.execute"
  J->>J: claim the run
  J->>T: start the workflow of the agent, wait for it
  T->>W: the agent thinks
  W->>T: activity: request to the model
  W-->>A: text, as it is written, over the event bus
  W->>T: activity: a tool
  W->>T: activity: save the conversation
  T-->>J: the workflow ended
  J->>J: record the answer, or ask the user
```

The capability `TemporalDurability` of Pydantic AI turns requests to a model and calls of toolsets into activities. `agent_runtime/durable.py` adds what it leaves open: models chosen while the agent runs, delegation, and parts of the harness that read files.

- **A workflow ends with the answer, or with a question to the user.** The conversation is saved then, in the same place as in the other modes. The decision of the user starts another workflow, `<topic>-agents-<run>-<n>`.
- **Limits, masking, guards, approvals and the ledger are the same.** They work inside the activities.
- **Everything the agent reads or writes is an activity**, also memories, skills, files and prompts, because a repetition must see what the first attempt saw. A tool of your own needs nothing special: it runs in an activity and may use the network.
- **Your own hooks and middleware run in the workflow.** They must not read a clock, a file or a network by themselves. `await outside("name", str, call)` from `agent_runtime/outside.py` does it for them; in the other modes it simply calls.
- **The history of a conversation** (`/v1/threads/{id}/history`) has one entry for each answer, not for each step.

It does not work with `writes_capabilities`, `writes_answer_formats`, `background_tools` and `stale_files` of an agent, and an application or agent that asks for it is refused.

A graph flow is one activity here, so Temporal shows none of its steps. Flows written with LangGraph need `flows.experimental_temporal_workflow: true`; without it the application does not start with `features.graph_flows` in this mode. Try it with your own flows before you rely on it.
### What Temporal keeps

Every payload is encrypted with the key of the application, so its web page shows types, names and times, and no text. `security.encryption_key` or a key service is therefore required. Pieces above `queue.contents_over_kb` stay outside of Temporal, in the table `run_contents` or in the file storage (`queue.contents`), also encrypted.

Deleting a conversation deletes these pieces at once and tells Temporal to delete the workflows. Temporal does that in the background, for one that has just ended after up to a few minutes. `queue.contents_days` deletes what is left of conversations that stay; it must be at least as long as the namespace keeps finished workflows.

### Updates

A workflow is rebuilt by running its code again and comparing. If a new version of the application, of a library or of its settings does something else, Temporal refuses to go on with an answer that is half written. Then:

- if the agent has not changed anything yet, the answer starts again by itself;
- if a tool that changes something has already run, the run fails with `unavailable`, because starting again could do it twice. The [ledger](architecture.md) says what was done.

Answers that wait for the user are not concerned, since no workflow is open. To lose nothing, let the workers finish before an update: `runs.shutdown_seconds` is how long they wait.

## When something fails

| What | Who notices | Then |
|---|---|---|
| A model or tool fails | The application | It repeats the call as with every queue, see `retries`. Temporal does not see it |
| A worker dies | The scheduler, when the lease ends (`runs.lease_seconds`) | It starts the run again as another workflow, which goes on after the last saved step. The first one ends by itself |
| A worker dies, with `workflow` | Temporal, after `queue.lost_after_seconds` | It repeats the activity that was under way on another worker. What was done stays done |
| The same after `runs.max_attempts` processes died in the same piece: the run, or with `steps` the step | The scheduler | The run fails with `worker_lost` |
| The database is away while a job is claimed | Temporal | It repeats the activity, up to `queue.max_deliveries` times |
| Temporal is away | The outbox | Jobs wait in the database and are handed over later |

Calls that change something are protected by the ledger, not by Temporal: after a crash the ledger knows whether the call was already made. See [architecture.md](architecture.md).

## Settings

| Setting | |
|---|---|
| `queue.url`, `queue.namespace`, `queue.api_key` | Where Temporal is. The key is for Temporal Cloud and switches TLS on |
| `queue.topic` | Start of the task queues: `<topic>-runs`, `<topic>-webhooks` and so on. Two installations in one namespace need different ones |
| `queue.temporal_mode` | `job`, `steps` or `workflow` |
| `queue.tls` | For a server of your own. With `queue.api_key`, as for Temporal Cloud, it is always on |
| `queue.contents`, `queue.contents_over_kb`, `queue.contents_days` | `workflow` only: where large pieces are, from which size, and for how long |
| `queue.lost_after_seconds` | Silence after which Temporal gives an activity to another worker |
| `runs.worker_concurrency` | Activities of one worker at the same time |

The server in `docker-compose.yml` is Temporal's development server. For production take Temporal Cloud or a cluster of your own, and set how long the namespace keeps finished workflows.

## Test it

```sh
uv run pytest tests/contract/test_temporal.py       # starts a Temporal in Docker
uv run pytest tests/contract/test_workflows.py      # the same for `workflow`, with a worker that is killed
TEST_STEPS=1 uv run pytest tests/integration        # every test, with every run cut into steps
TEST_WORKFLOWS=localhost:7233 uv run pytest tests/integration   # every test, with the agents inside workflows
```
