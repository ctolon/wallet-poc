# The first hour

From an empty folder to an agent of your own. Nothing here needs Docker or an account.

```mermaid
flowchart LR
  run[1 Start] --> look[2 Look inside] --> agent[3 An agent] --> tool[4 A tool] --> know[5 Knowledge] --> model[6 A real model]
```

## 1. Start

```sh
make dev data=data/dev
```

The API and a worker run in one process with a PostgreSQL of their own. `data/dev` keeps everything for the next start; without `data` it is deleted at the end. The start prints an administrator key and what it found: agents, tools, features.

```sh
export ADMIN_KEY=abk_...        # the key that was printed
curl localhost:8000/v1/agents/assistant/invoke -H "X-API-Key: $ADMIN_KEY" -H "X-User-Id: ada" \
  -H "Content-Type: application/json" -d '{"input": "hello world to Ada"}'
```

`X-User-Id` says which user is talking. An administrator may speak for anybody; in production your application or an access token does.

## 2. Look inside

Open http://localhost:8000/playground and sign in with the key. Ask `Send ada@example.com the message "Hi"`. You see the tool call, the question whether it may run, and the answer. `make chat` shows the same in the terminal.


What you just used:

```mermaid
sequenceDiagram
  participant Y as You
  participant A as API
  participant H as Harness
  participant M as Model
  Y->>A: invoke
  A->>H: run
  H->>M: instructions, tools, question
  M-->>H: call send_message(to, text)
  H-->>Y: interrupted: may this run?
  Y->>A: resume: approve
  A->>H: go on from the checkpoint
  H->>H: send once, through the action ledger
  H->>M: result
  M-->>Y: answer
```

## 3. An agent

Agents are data, so this needs no code and no restart:

```sh
curl localhost:8000/v1/agents -H "X-API-Key: $ADMIN_KEY" -H "Content-Type: application/json" -d '{
  "slug": "greeter", "name": "Greeter",
  "config": {"system_prompt": "You greet people. Be brief.", "tools": ["hello_world"]}
}'
```

Now `/v1/agents/greeter/invoke` works. All fields: [agents.md](agents.md).

## 4. A tool

Copy `src/wallet_assistant/agent_runtime/tools/own/greeting.py` to a new file beside it, rename the function and change what it returns. Start again, or use `make dev reload=1 data=data/dev`. The new tool is in the list that the start prints; add its name to `tools` of an agent. More: [how-to/add-a-tool.md](how-to/add-a-tool.md).

## 5. Knowledge

Upload a file and let the agent search it: [add-a-knowledge-base.md](how-to/add-a-knowledge-base.md) has the five commands. Development uses the embedding `hash`, which matches words, so ask with words that are in the file.

## 6. A real model

`deploy/config.yaml` already names litellm and `go-deepseek-flash`. A key goes into `app.env` as `LLM_API_KEY`; while it is missing, a scripted model answers. Other providers: [adapters.md](adapters.md#models).

## Where to go from here

| You want to | Read |
|---|---|
| Understand what happens around the model | [harness.md](harness.md) |
| Let the agent remember | [memory.md](memory.md) |
| Have several of something | [how-to/have-several.md](how-to/have-several.md) |
| Build something bigger | [how-to/build-a-custom-harness.md](how-to/build-a-custom-harness.md) |
| Put it on a server | [operations.md](operations.md), [kubernetes.md](kubernetes.md) |
