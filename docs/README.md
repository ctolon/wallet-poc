# Documentation

New here? [getting-started.md](getting-started.md) goes from an empty folder to an agent of your own in an hour.

```mermaid
flowchart LR
  start([You want to]) --> try[Try it] --> gs[getting-started]
  start --> know[Understand it] --> arch[system-design,<br/>architecture] --> harness[harness] --> mem[memory, knowledge]
  start --> extend[Extend it] --> tool[add-a-tool] --> custom[build-a-custom-harness]
  start --> run[Run it] --> setup[choose-a-setup] --> ref[reference-architecture] --> conf[configuration] --> ops[operations] --> k8s[kubernetes]
```

| Understand | |
|---|---|
| [getting-started.md](getting-started.md) | Start it, look inside, first agent, first tool, first document, real model |
| [system-design.md](system-design.md) | The whole harness in pictures: parts, way of a question, tools, knowledge, memory, guardrails, trust |
| [architecture.md](architecture.md) | Layers, packages, life of a run, recovery, approval, live events, deployment |
| [components.md](components.md) | Client, API, runtime, stores and what is outside, in one drawing, with the page for each part |
| [harness.md](harness.md) | Everything around the model: order of the parts, one step, tools, subagents, context, limits, memory, checkpoints |
| [graph-flows.md](graph-flows.md) | Steps in an order that code decides: when to take one, how to write it, and what happens when it stops |
| [memory.md](memory.md) | What an agent can remember, which kind to choose, several at once, one of your own |
| [knowledge.md](knowledge.md) | Documents: formats and text recognition, passages, both searches, several knowledge bases, better results |
| [images-and-speech.md](images-and-speech.md) | Pictures in messages, talking to an agent, and who gets to see and hear them |
| [sessions.md](sessions.md) | Conversations and users: what is separate, what is shared, how conversations write to each other |
| [prompts.md](prompts.md) | How prompts are put together, and their versions, also from MLflow |
| [persistence.md](persistence.md) | What is stored where, what is encrypted, how long it stays |
| [security.md](security.md) | Sign-in, scopes, groups, approval policy, file and command rules, the check before production |
| [threat-model.md](threat-model.md) | What can go wrong, what helps against it, what is left for you |

| Look up | |
|---|---|
| [configuration.md](configuration.md) | Every setting and every field of an agent, with its default |
| [agents.md](agents.md) | The definition of an agent |
| [database.md](database.md) | Every table and column, with its type and meaning, and what belongs to what |
| [tools.md](tools.md) | Built-in tools, approval rules, MCP servers, other agents |
| [temporal.md](temporal.md) | Runs in Temporal: whole or step by step, what it sees, what happens after a failure |
| [adapters.md](adapters.md) | Every queue, event bus, vector store, file storage, embedding and model provider: when to use it and what it needs |
| [sandbox.md](sandbox.md) | Where agents run shell commands |
| [vector-stores.md](vector-stores.md) | Index types, search, metric, connection and TLS of the vector store, and how to change an index |
| [clients.md](clients.md) | Claude Code, Codex, OpenCode, Pi and LiteLLM as clients |

| Run it | |
|---|---|
| [choose-a-setup.md](choose-a-setup.md) | Which services, settings and profiles for development, one machine and many users |
| [reference-architecture.md](reference-architecture.md) | A complete production installation: every server, what it does, and what is connected to what, in one drawing |
| [production-hardening.md](production-hardening.md) | Which setting to choose for each part before real users come |
| [gateway.md](gateway.md) | Let a gateway sign users in and pass their id on |
| [operations.md](operations.md) | Processes and roles, server settings, dry run, health, metrics, periodic jobs, updates |
| [live-configuration.md](live-configuration.md) | Change settings and skills without a restart, keep and undo the changes |
| [kubernetes.md](kubernetes.md) | Manifests, Argo CD, migrations |
| [playground-and-chat.md](playground-and-chat.md) | Try an agent in the browser or the terminal and see every step |

## How to

**Give agents more**

| | |
|---|---|
| [Add an agent](how-to/add-an-agent.md) | A definition, who may use it, and what comes after |
| [Add a subagent](how-to/add-a-subagent.md) | A helper with its own prompt, tools and context |
| [Add to the prompts](how-to/add-a-prompt.md) | Snippets, variables, rules for all agents |
| [Add a tool](how-to/add-a-tool.md) | One file, found by itself |
| [Add an MCP server](how-to/add-an-mcp-server.md) | Tools, resources, prompts and questions; configuration only |
| [Connect accounts of users](how-to/connect-accounts-of-users.md) | OAuth, own keys or the company sign-in for MCP servers |
| [Add a browser](how-to/add-a-browser.md) | For websites without an API, apart from the application |
| [Add an agent from somewhere else](how-to/add-a-remote-agent.md) | Over A2A, as a tool |
| [Add a skill](how-to/add-a-skill.md) | Instructions and scripts the agent loads when they fit |
| [Add a knowledge base](how-to/add-a-knowledge-base.md) | From the first document to an agent that uses it |
| [Add a document source](how-to/add-a-document-source.md) | Follow S3, Git, Drive, a website, a folder, or a place of your own |
| [Add images and speech](how-to/add-images-and-speech.md) | Pictures in messages, a microphone, answers read aloud |
| [Add a memory](how-to/add-a-memory.md) | Switch one on, or write one for a team |
| [Add a context source](how-to/add-a-context-source.md) | Tell the model something it needs in every answer |
| [Add a sandbox](how-to/add-a-sandbox.md) | Provider, image, rules |
| [Have several](how-to/have-several.md) | Agents, models, tools, memories: where the second one goes |

**Set limits**

| | |
|---|---|
| [Add an approval rule](how-to/add-an-approval-rule.md) | What waits for the user |
| [Add a guard](how-to/add-a-guard.md) | Refuse or change what goes in and comes out |
| [Connect a guardrail service](how-to/connect-a-guardrail-service.md) | LiteLLM's guardrails, a safety model, or a service of your own |
| [Decide where a rule belongs](how-to/place-a-rule.md) | Prompt, settings, tool or service, and how to ask Open Policy Agent |
| [Add a way to sign in](how-to/add-a-sign-in.md) | API keys, identity provider, groups |
| [Add an evaluation](how-to/add-an-evaluation.md) | Real questions, checked before a release |

**Connect it**

| | |
|---|---|
| [Add a model](how-to/add-a-model.md) | Another provider, a fallback, a model of your own |
| [Add a schedule](how-to/add-a-schedule.md) | Ask an agent at certain times |
| [Add a webhook](how-to/add-a-webhook.md) | Tell another program that a run has ended |
| [Add an adapter](how-to/add-an-adapter.md) | Another queue, store or provider |

**Keep it safe**

| | |
|---|---|
| [Back up and restore](how-to/back-up-and-restore.md) | What to save, in which order, and what to look at afterwards |
| [React to an incident](how-to/react-to-an-incident.md) | Stop an agent, a key or a user; replace a secret that has leaked; find out what happened |
| [Let a held flow go on](how-to/resume-a-held-flow.md) | A graph flow stopped because nobody knows what became of a call |
| [Change the encryption key](how-to/change-the-encryption-key.md) | Without a stop |
| [Keep keys in a KMS or a database](how-to/keep-keys-in-a-kms.md) | The application makes them, a KMS locks them |
| [Mask names and addresses](how-to/mask-names.md) | With Presidio, before an external model sees them |
| [Encrypt passages](how-to/encrypt-passages.md) | Text of documents in the vector store, and what that costs |

**Extend the code**

| | |
|---|---|
| [Add a setting](how-to/add-a-setting.md) | With type, default, secret and documentation |
| [Add an endpoint](how-to/add-an-endpoint.md) | Use case, router, test |
| [Add a table](how-to/add-a-table.md) | Entity, repository, migration |
| [Add a periodic job](how-to/add-a-periodic-job.md) | Work that repeats |
| [Add a plugin](how-to/add-a-plugin.md) | Your own code around model and tool calls |
| [Build a custom harness](how-to/build-a-custom-harness.md) | A complete example: port, tools, a new part of the harness, definition, tests |
| [Review and describe the code](how-to/review-and-describe-the-code.md) | Open Code Review and OpenWiki for the people who develop this project |
