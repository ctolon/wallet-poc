# Add a schedule

A schedule asks an agent the same question again and again, for one user.

```sh
curl localhost:8000/v1/schedules -H "X-API-Key: $KEY" -H "X-User-Id: ada" -H "Content-Type: application/json" -d '{
  "agent": "assistant",
  "cron": "0 9 * * 1-5",
  "timezone": "Europe/Berlin",
  "input": "What changed since yesterday?"
}'
```

`cron` has five fields: minute, hour, day, month, weekday. Every time starts a new conversation. Find the results with `GET /v1/runs`, or let [a webhook](add-a-webhook.md) tell you.

```mermaid
flowchart LR
  scheduler[Worker, role scheduler<br/>is it time?] --> lock[One process<br/>takes the turn] --> run[New conversation<br/>and run] --> worker[Worker, role runs]
  run -. a tool asks .-> wait[Waits for the user]
```

- It runs as the user who created it, with the groups they had then. Nobody can be asked at three in the morning, so a person who leaves a group keeps its agents in their schedules.
- `agents.schedule_days` limits that: after so many days a schedule stops until its user switches it on again with `{"enabled": true}`. That takes over the groups they have now. The default 0 never stops one. When somebody leaves the company, `POST /v1/privacy/erase` for them removes their schedules too.
- A tool that asks still asks. Give an agent for schedules only tools that read, or the run waits until it expires.
- `PATCH /v1/schedules/{id}` with `{"enabled": false}` pauses it. A user can have `agents.max_schedules`.

## By the agent itself

Give an agent the tools `create_schedule`, `list_schedules` and `cancel_schedule`. Then "remind me on Friday at nine" makes a schedule for this user with this agent. They are ordinary schedules: the same limits hold, and the user sees and stops them with `/v1/schedules`.

A schedule with `at` in place of `cron` runs once:

```json
{"agent": "assistant", "at": "2027-01-08T09:00:00", "timezone": "Europe/Berlin", "input": "Remind me of the report."}
```

Creating one asks the user first, unless `hitl` says otherwise.

For work without an agent, such as cleaning up, write [a periodic job](add-a-periodic-job.md).
