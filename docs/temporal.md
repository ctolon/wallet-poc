# Temporal

With `queue.backend: temporal` every job is a workflow. Temporal shows it in its web page, hands it to a worker, and keeps what happened. When a worker dies, the scheduler of the application starts the run again, [see below](#when-something-fails). `queue.temporal_mode` decides how much of a run it sees.

| | `job` (default) | `steps` |
|---|---|---|
| One activity is | the whole run | one answer of the model, or the tools that it called |
| The web page shows | that a run is going on, its attempts, how it ended | also every step, with the names of the tools, and how long each took |
| Another worker can take over | after a crash | after every step |
| `invoke` and `stream` | run in the API process, Temporal does not see them | go through Temporal as well, so workers must be running |
| History of an answer with 10 tool calls | about 1 KB, 11 events | about 8 KB, 71 events |
| Time added | none | about 0.07 seconds for each step, and the way through the queue at the start |

Take `job` unless you want to look at single steps, or answers are so long that a worker should not have to stay for all of them. Changing the mode needs no migration: runs that are under way end in either mode, and API and workers may differ for a while.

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

- `runs.timeout_seconds` holds for each step, not for the whole answer. The number of steps has its own limits.
- The metric for the duration of a run covers its last step.
- What a model thought before a tool call (`keep_reasoning`) is only in memory, so the next step does not have it. Use `job` if your models need it.
- When the answer is checked against a `rubric`, the count of revisions (`max_revisions`) starts again when the model calls tools in between. `max_model_calls` still ends it.

## When something fails

| What | Who notices | Then |
|---|---|---|
| A model or tool fails | The application | It repeats the call as with every queue, see `retries`. Temporal does not see it |
| A worker dies | The scheduler, when the lease ends (`runs.lease_seconds`) | It starts the run again as another workflow, which goes on after the last saved step. The first one ends by itself |
| The same after `runs.max_attempts` processes died in the same piece: the run, or with `steps` the step | The scheduler | The run fails with `worker_lost` |
| The database is away while a job is claimed | Temporal | It repeats the activity, up to `queue.max_deliveries` times |
| Temporal is away | The outbox | Jobs wait in the database and are handed over later |

Calls that change something are protected by the ledger, not by Temporal: after a crash the ledger knows whether the call was already made. See [architecture.md](architecture.md).

## Settings

| Setting | |
|---|---|
| `queue.url`, `queue.namespace`, `queue.api_key` | Where Temporal is. The key is for Temporal Cloud and switches TLS on |
| `queue.topic` | Start of the task queues: `<topic>-runs`, `<topic>-webhooks` and so on. Two installations in one namespace need different ones |
| `queue.temporal_mode` | `job` or `steps` |
| `queue.lost_after_seconds` | Silence after which Temporal gives an activity to another worker |
| `runs.worker_concurrency` | Activities of one worker at the same time |

The server in `docker-compose.yml` is Temporal's development server. For production take Temporal Cloud or a cluster of your own, and set how long the namespace keeps finished workflows.

## Test it

```sh
uv run pytest tests/contract/test_temporal.py       # starts a Temporal in Docker
TEST_STEPS=1 uv run pytest tests/integration        # every test, with every run cut into steps
```

## Why the agent does not run inside a workflow

There is a third way: the loop of the agent itself runs as workflow code, and each call of a model or a tool is an activity. Pydantic AI has `TemporalDurability` for it. We tried it and left it out:

- Every request to a model carries the conversation, so Temporal would store all of it, again for each step: 1 to 3 MB for 10 steps, 18 MB for 30. Temporal refuses payloads above 2 MB. It would take another store for large contents and an encryption of its own.
- Workflow code is replayed. A changed prompt, tool or library would break answers that are under way, unless every version is kept running beside the new one.
- Masking, guards, files and knowledge read databases while the agent runs. Each of them would have to become an activity.
`steps` gives what most ask for, single steps that can be seen and taken over, without these costs. What it does not give: each tool of an answer as an activity of its own, and the steps inside a subagent in the web page.
