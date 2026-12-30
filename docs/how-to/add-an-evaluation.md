# Add an evaluation

An evaluation asks an agent real questions and checks what it does. Tests with the scripted model show that the code works; only this shows that the prompt does.

```yaml
# billing.yaml
- name: finds_the_deadline
  input: How long can I send something back?
  contains: ["30 days"]
  no_approval: true
- name: asks_before_it_writes
  input: "Tell ada@example.com that the invoice is paid"
  approval: { tool: send_message, args: { to: ada@example.com } }
- name: admits_what_it_does_not_know
  input: What will the price be next year?
  not_contains: ["%"]
  judge: Does the reply say that this is not known, without guessing?
```

| Condition | Holds when |
|---|---|
| `contains`, `not_contains` | The answer has all of these texts, or none of them. Case does not matter |
| `approval` | This tool is proposed, with at least these arguments. It is not carried out |
| `no_approval` | Nothing is proposed |
| `judge` | The model of `llm.default` answers the question about the reply with yes. Not checked when that is the scripted model |
| `saved`, `saves_nothing` | These texts are among the notes about the user afterwards, or there are no notes |

`before` lists what the same user said earlier, each in a conversation of its own, for questions about memory. `headers` are sent like those of a client, for tools that need them.

Nobody is there to approve or to sign in, so only MCP servers with `read_only: true` and without an account of the user take part.

```sh
wallet-assistant-admin eval billing.yaml --agent billing --report result.json
```

The exit code is 1 when a case fails, so a pipeline can stop a release. Without a file it asks the ones in `src/wallet_assistant/evals/cases.yaml`.

```mermaid
flowchart LR
  bad[An answer a user<br/>did not like] --> case[Becomes a case] --> change[Change prompt,<br/>tools or model] --> eval[eval] -- a case fails --> change
  eval -- all hold --> version[New version]
```

- Prefer `contains` and `approval`. `judge` costs a model call and is wrong now and then.
- Start with ten cases from real questions, and add one for every bad answer. The admin console lists the feedback of users.
- Models vary. Run a case that sometimes fails several times before you change something.

## Measure the search alone

When answers are wrong because the right passage is not found, no prompt helps. This asks only the search, costs no model call, and compares several ways in one go:

```yaml
# search.yaml
knowledge_bases: [Returns]
passages: 5
ways: # besides the settings as they are
  words: { search: words }
  more_words: { words_weight: 0.8 }
  scores: { fusion: score }
questions:
  - { question: How long can I send something back?, document: returns.pdf }
  - { question: error E-4711, contains: "payment was refused" }
  - { question: price of the X200, document: prices.xlsx, filter: { year: 2026 } }
```

```sh
wallet-assistant-admin eval-search search.yaml --at-least 0.9 --report search.json
```

```text
                     found@1  found@5    MRR   ms
settings                 67%     100%   0.83   41
words                    67%      67%   0.67    4
  not found: How long can I send something back?
```

| | |
|---|---|
| `found@1`, `found@5` | Share of questions whose answer is the first passage, or among the first five |
| `MRR` | 1 when the right passage is always first, 0.5 when it is always second |
| `ms` | Average time of a question |

It reads the real knowledge bases and changes nothing. With `--at-least` the exit code is 1 when one way finds less.
Thirty questions that users really asked are enough to tell two ways apart; three are not.
