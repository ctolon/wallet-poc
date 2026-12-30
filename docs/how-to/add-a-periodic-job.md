# Add a periodic job

Jobs that repeat are functions in `src/wallet_assistant/worker/periodic.py`. APScheduler starts them in every worker with the role `scheduler`.

```mermaid
flowchart LR
  time[Interval or cron] --> scheduler[Role scheduler] --> job{Long work?}
  job -- no --> here[Do it here,<br/>behind a lock if needed]
  job -- yes --> run[Start a run or a job] --> worker[Any worker]
```

```python
    async def forget_old_feedback() -> None:
        async with c.uow() as uow:
            await uow.feedback.delete(created_at__lt=now() - timedelta(days=365))
            await uow.commit()

    return [
        ...,
        Periodic("forget_old_feedback", forget_old_feedback, "0 4 * * 0"),  # Sundays at 04:00 UTC
    ]
```

`c` is the container of `bootstrap.py`, with all use cases and the database. The third value is a number of seconds or a cron expression in UTC. The configuration can replace it: `worker.jobs: { forget_old_feedback: "0 5 * * *" }`.

- **More than one process may run the job at the same time.** A delete like the one above can bear that. If yours cannot, take a lock first and look whether the work is still there:

  ```python
        async with c.uow() as uow:
            await uow.lock("report")
            ...
            await uow.commit()
  ```

- A job that is still running is not started a second time in the same process. Times that were missed are made up for once.
- An exception is logged, and the job runs again at its next time.
- For long work start a run or a job from here and return. The scheduler also publishes the outbox, and must not wait.

To ask an agent something regularly, no code is needed: `POST /v1/schedules` with an agent, a cron expression and a question.
