# Add a sandbox

A sandbox is a machine of its own for each conversation, where an agent runs commands and works on files. Which providers there are and how strong their walls are: [sandbox.md](../sandbox.md).

## 1. Switch it on

```yaml
sandbox:
  provider: docker
  keep: conversation # run: a new machine for every answer. persistent: files stay until the conversation is deleted (docker, pod)
  lifetime_seconds: 3600
  command_seconds: 120
```

```json
{ "sandbox": true, "allowed_commands": ["python", "ls", "cat"] }
```

One provider serves the whole installation. An agent only says whether it has a sandbox.

## 2. Your own image

Agents that install packages in every conversation are slow and need the network. Build them in:

```dockerfile
FROM python:3.14-slim
RUN pip install --no-cache-dir pandas openpyxl && useradd --create-home agent
USER agent
```

Put its name into `sandbox.image`. Pin the version, because the image is part of what your agents can do.

## 3. Rules

```mermaid
flowchart LR
  cmd[Command] --> list[allowed_commands<br/>denied_commands] --> ask{hitl.tools.run_command} --> policy[Network, memory, CPU,<br/>read-only system] --> run[Runs]
```

```yaml
hitl:
  tools: { run_command: { required: true } }
  commands: { skip: [ls, cat], ask: [rm, "git push"] }
```

The lists guide the model; they are no wall, because an allowed `python` can start anything. The wall is the machine: leave the network off unless the agent needs it.

## 4. Look

```sh
wallet-assistant-admin dry-run      # is the provider reachable?
```

Then ask the agent for something that needs it, such as "calculate the checksum of the text hello with python".

## Another provider

A provider is a class that keeps the contract of `SandboxProvider` in `src/wallet_assistant/agent_runtime/sandbox/base.py`: `open` starts a machine or finds the running one with that name, and `close` stops it. `forget` removes the files a machine left behind, and is only needed for `keep: persistent`. Look at another one in that folder and add yours to `PROVIDERS` in the same file. It also goes into `KEEPING` if it can do `keep: persistent`, and into `PLACED` if it follows `sandbox.work_dir` and `temp_dir`. Name its package in `pyproject.toml` as an extra with the name of the provider, allow its name in `sandbox.provider` in `src/wallet_assistant/config/settings.py` and describe it in `docs/sandbox.md`. `tests/contract/test_sandbox.py` checks what every provider must do; `SANDBOX_TEST='{"provider": "yours"}'` says which one to try.
