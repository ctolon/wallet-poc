# Add a skill

A skill is a folder with instructions for one kind of task. The model always sees its name and description, and reads the rest only when a task fits. So an agent can have many skills without paying for them in every request.

```
src/wallet_assistant/skills/
  meeting-minutes/
    SKILL.md
    scripts/check.py      optional
    examples/good.md      optional
```

```markdown
---
name: meeting-minutes
description: Use when the user asks for minutes of a meeting. Gives the structure and the tone.
---

# Meeting minutes

1. List the decisions first, each with the person who is responsible and a date.
2. Then the open questions. Leave out who said what.
3. At most one page. `examples/good.md` shows the tone.
```

- `name` must be the name of the folder. An agent that names a skill which does not exist is refused with 422.
- `description` decides whether the skill is ever used. Say **when** to use it, not only what it is.
- Write steps, not background. What the model does anyway needs no mention.
- Scripts run when the agent has `sandbox: true`: the files are in `/tmp/skills/<name>/` there, or where `sandbox.skills_dir` says. Without a sandbox they can only be read.

Give it to an agent, or to one of its subagents: `"skills": ["meeting-minutes"]`.

## Skills that an agent proposes

With `features.live_config` and `features.skill_proposals`, an agent with the tool `propose_skill` can write down what worked. Nothing changes yet: the text waits until an administrator has read it.

```mermaid
flowchart LR
  agent[Agent<br/>propose_skill] --> check{Looks like<br/>an attack?}
  check -- yes --> no[Refused]
  check -- no --> list[GET /v1/admin/skill-proposals]
  list --> admin{Administrator}
  admin -- approve --> live[Skill of the<br/>live configuration]
  admin -- reject --> gone[Kept as rejected]
```

`POST /v1/admin/skill-proposals/{id}/approve` or `/reject` decides. An approved skill still has to be named in `skills` of an agent.

## Skills from elsewhere

People who do not deploy the application can still change skills:

```yaml
skills:
  refresh_seconds: 300
  sources:
    - { type: filesystem, path: /mnt/skills }
    - { type: github, repository: example/skills, ref: main, path: skills, token: env:SKILLS_TOKEN }
    - { type: s3, bucket: example-skills, path: prod/ }
    - { type: postgres }
```

```sh
wallet-assistant-admin skills --put ./meeting-minutes    # into the source `postgres`
wallet-assistant-admin skills                            # list them
```

`path` of a `filesystem` source may be

| | Example | Gives |
|---|---|---|
| a folder with several skills | `/mnt/skills` | one skill for each folder that has a `SKILL.md` |
| the folder of one skill | `/mnt/skills/meeting-minutes` | that skill |
| the file itself | `/mnt/skills/meeting-minutes/SKILL.md` | that skill, with the files beside it |

Relative paths start at the working folder of the process. The API and every worker need the same files: mount them read-only in Compose, or as a ConfigMap or volume in Kubernetes.

Each process keeps a copy of all skills in the temporary folder of the system and removes it when it ends. `skills.folder` names another place for it, such as a disk with more room.

```mermaid
flowchart LR
  code[In the code] --> library[Skill library]
  folder[A folder or one SKILL.md] --> library
  git[GitHub, GitLab] -- every refresh_seconds --> library
  s3[S3] --> library
  pg[(Database)] --> library
  library --> check{Name used twice,<br/>or a source away?}
  check -- no --> run[Next run uses it]
  check -- yes, at the start --> stop[The process does not start]
  check -- yes, later --> old[The skills from before stay]
```

A skill from a source whose `SKILL.md` is not valid is left out, and the log says why.

With `features.live_config` administrators can also add one through the API: [live-configuration.md](../live-configuration.md#skills). A run that has begun keeps the version it began with. **Whoever can write to a source can instruct your agents**, so protect the branch or bucket like code.

`wallet-assistant-admin dry-run` lists the skills that were found.
