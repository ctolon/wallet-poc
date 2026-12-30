# Add a guard

First see whether a pattern is enough: `guardrails.blocked_input`, `blocked_output` and `redact` need no code, see [harness.md](../harness.md#guardrails). A guard of your own is for what a pattern cannot tell. When it takes understanding, let [a model judge](#a-model-as-the-guard).

```mermaid
flowchart LR
  message[Message] --> i{Input} -- fine --> model[Model] --> o{Output,<br/>also while it streams} -- fine --> user([User])
  model --> tool[Tool] --> t{Tool result} --> model
  i -- blocked --> refusal([Refusal])
  o -- blocked --> refusal
  own[guards/own/,<br/>guardrails.models] -.-> i & o & t
```

One file in `src/wallet_assistant/agent_runtime/guards/own/` with a function `register(guards)`:

```python
# src/wallet_assistant/agent_runtime/guards/own/competitors.py
"""The assistant does not talk about competitors."""

from __future__ import annotations

from wallet_assistant.agent_runtime.guards import Checks, Refused
from wallet_assistant.application.ports import RunContext

NAMES = ("examplesoft", "acmeware")


def register(guards: Checks) -> None:
    @guards.add("competitors", places=("input", "output"))
    async def competitors(text: str, run: RunContext) -> str:
        if any(name in text.casefold() for name in NAMES):
            raise Refused("I can only talk about our own products.")
        return text
```

Then switch it on. This holds for every agent:

```yaml
guardrails:
  checks: [competitors, internal_links] # in this order
```

- **Return the text** to use, changed or not. **Raise `Refused`** to refuse all of it; its text is what the user reads, or `guardrails.blocked_answer` without one.
- **`places`** says where it runs: `input`, `tools`, `output`. Leave out what it does not need: every check costs time.
- **An answer arrives in pieces.** With `output: stream` the guard sees one part of the answer after the other, cut between words, so a phrase of several words can be split. A guard that must judge the whole answer needs `output: whole`; users then wait until it is complete.
- **An error or a timeout** (`check_seconds`) refuses the text. `when_a_check_fails: allow` prefers answers to safety.
- `run` holds the user, the conversation and the headers of the client.

## A model as the guard

For a question that needs understanding, no code is needed: `guardrails.models` asks a classifier, a safety model or a chat model with a policy in your words. See [harness.md](../harness.md#models-as-guards).

A kind of your own implements the protocol `Judge` of `agent_runtime/guards/__init__.py`. It gets the text and where it comes from, and answers with a verdict. Time limits, long texts, streams, counting and `when_it_fails` are taken care of:

```python
class Length:
    """Blocks texts that are too long to be a question."""

    async def judge(self, text: str, about: About) -> Verdict:
        return Verdict(blocked=len(text) > 5000, category="length")
```

Then connect it:

1. Add its name to `type` of `ModelGuard` in `config/settings.py`.
2. Every type but `classifier` needs a `model` from `llm.models`. When yours has none, let it through in both places that check this in the same file: `ModelGuard._complete` and `Settings.check`.
3. Create it in `judges()` in `agent_runtime/guards/models.py`, before the line that looks up the model:

   ```python
           if s.type == "length":
               out[name] = Length()
               continue
   ```

A verdict with `text` offers another text. It counts with `action: change`, which `ModelGuard._complete` allows only for two APIs of `classifier`: add your type there too.

A service of its own, in any language, is often the better place: [connect-a-guardrail-service.md](connect-a-guardrail-service.md).

## Test it

```python
# tests/unit/test_competitors.py
from __future__ import annotations

import pytest

from wallet_assistant.agent_runtime.guards import Checks, Guards, Refused, RunGuard
from wallet_assistant.agent_runtime.guards.own import competitors
from wallet_assistant.application.ports import RunContext
from wallet_assistant.config.settings import GuardrailSettings


async def test_competitors_are_refused() -> None:
    checks = Checks()
    competitors.register(checks)
    run = RunContext(run_id="r", thread_id="t", user_id="u", agent_id="a")
    guard = RunGuard(Guards(GuardrailSettings(checks=["competitors"]), checks), run)
    assert await guard.incoming("What do you sell?") == "What do you sell?"
    with pytest.raises(Refused, match="our own products"):
        await guard.incoming("Is Acmeware better?")
```

The playground and the terminal chat show every guard that acted, and where.
