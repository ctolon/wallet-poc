# Review and describe the code

Two tools for the people who develop this project. They are not part of the running application, and both send code to the language model you choose.

```mermaid
flowchart LR
  change[Pull request] --> ocr[Open Code Review] --> comments[Comments at the lines]
  main[Main branch] -- once a week --> ow[OpenWiki] --> pr[Pull request with<br/>openwiki/ and AGENTS.md]
  pr -- after a merge --> readers[People, and coding agents<br/>such as Claude Code or Codex]
```
## Open Code Review

[Open Code Review](https://github.com/alibaba/open-code-review) (Apache-2.0) chooses the files of a change, gives a model the rules for each and puts the findings at the right lines. The rules of this project are in `.opencodereview/rule.json`: what to look for in a tool, a service, an adapter and a migration. They add to the built-in ones; the first path that fits counts.

```bash
npm install -g @alibaba-group/open-code-review@1.15.6
ocr config provider        # once: which model
make review                # everything since main; make review base=v1.2 for another start
ocr review --preview       # only list the files, without a model
ocr rules check src/wallet_assistant/live.py
```
The workflow `.github/workflows/code-review.yml` does it for pull requests:

| In Settings > Secrets and variables > Actions | |
|---|---|
| Secret `OCR_LLM_AUTH_TOKEN` | Key for the model |
| Variable `OCR_LLM_URL` | The whole address, such as `https://api.openai.com/v1/chat/completions` |
| Variable `OCR_LLM_MODEL` | Name of the model |
| Variable `OCR_LLM_USE_ANTHROPIC` | `true` for the API of Anthropic; `false` when empty |
| Variable `OCR_MAX_TOKENS` | Limit for one review, 2000000 when empty |

A pull request from a fork gets no secrets from GitHub, so it is reviewed when a member writes the comment `/review`. The findings are advice: the workflow does not approve or block anything.
## OpenWiki

[OpenWiki](https://github.com/langchain-ai/openwiki) (MIT) reads the code and writes a wiki in `openwiki/`, with the places in the code each statement rests on. It also keeps `AGENTS.md`, which coding agents read first. The pages in `docs/` are written by hand and stay as they are.

```bash
npm install -g openwiki@0.11.0      # needs Node.js 22.22 or newer
openwiki code --init                # once: model and plan
make wiki                           # update it after changes
openwiki integrations install claude # or codex, opencode, cursor: search the wiki from the coding agent
```

`.openwikiignore` names what it must not read, such as `deploy/secrets/` and `app.env`. Its usage statistics are off in `make wiki` and in the workflow; for your own commands set `OPENWIKI_TELEMETRY_DISABLED=1`.
The workflow `.github/workflows/openwiki.yml` updates the wiki once a week and opens one pull request. The job in which the model works cannot write to the repository; a second one, which runs no code of the project, opens the pull request.

| In Settings > Secrets and variables > Actions | |
|---|---|
| Secret `OPENWIKI_API_KEY` | Key for the model |
| Variable `OPENWIKI_BASE_URL` | An OpenAI-compatible address, such as `https://api.openai.com/v1` or your LiteLLM |
| Variable `OPENWIKI_MODEL_ID` | Name of the model |

Read the pull request before you merge it: what `AGENTS.md` says, coding agents do.
