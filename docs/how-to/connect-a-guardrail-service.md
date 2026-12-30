# Connect a guardrail service

`guardrails.models` can ask a service that already exists instead of a model. Two contracts of [LiteLLM](https://docs.litellm.ai/docs/proxy/guardrails/quick_start) are understood, so a guardrail that works with LiteLLM works here, and the other way round.

| You have | `type`, `api` | Can change a text |
|---|---|---|
| A LiteLLM proxy with guardrails: Bedrock, Lakera, Presidio, Azure, custom code | `classifier`, `litellm` | yes |
| A service with LiteLLM's generic guardrail API, or you want to write one | `classifier`, `guardrail` | yes |
| A model that gives labels a score | `classifier`, `tei` or `vllm` | |
| A model trained to answer `safe` or `unsafe` | `safety` | |
| Any chat model, and rules in words | `decision` | |

## A guardrail of LiteLLM

```yaml
guardrails:
  models:
    house:
      type: classifier
      api: litellm
      url: http://litellm:4000/guardrails/apply_guardrail
      model: house # guardrail_name in LiteLLM
      api_key: file:/run/secrets/litellm_key
      external: false # true: personal data is masked before LiteLLM gets the text
      places: [input, output]
      action: change # refuse: also refuse what it wants to change
      params: { language: en }
```

- LiteLLM answers with status 400 when it blocks, and also when the guardrail itself fails. Nothing tells the two apart, so both refuse the text, whatever `when_it_fails` says. Other errors, such as a wrong key or a name that LiteLLM does not know, count as a failure of the guard.
- A key that may only use this endpoint is enough.

## A service of your own

The application sends a `POST` to `url`, with `api_key` as a bearer token:

```json
{
  "input_type": "response",
  "texts": ["You should buy these shares."],
  "structured_messages": [
    { "role": "user", "content": "What do you think of these shares?" },
    { "role": "assistant", "content": "You should buy these shares." }
  ],
  "model": "the value of `model`, if there is one",
  "request_data": {},
  "additional_provider_specific_params": { "place": "output", "strict": true }
}
```

| Field | Meaning |
|---|---|
| `input_type` | `request` for what a user wrote and what a tool returned, `response` for an answer |
| `texts` | Always one text |
| `structured_messages` | The same as a conversation; with an answer, the question comes first |
| `additional_provider_specific_params` | `params` of the setting, and `place`: `input`, `tools` or `output` |

It answers with status 200 and one of these:

```json
{ "action": "NONE" }
{ "action": "BLOCKED", "blocked_reason": "advises to buy", "category": "advice" }
{ "action": "GUARDRAIL_INTERVENED", "texts": ["You should [removed]."] }
```

`category` is an addition to LiteLLM's contract, which ignores it: it appears in logs and in the playground, and `ignore` can name it. `place` is another one. Everything else, from another status to an unknown `action`, is a failure, and `when_it_fails` decides.

This is a complete service that lets a model decide. Because it has the contract, LiteLLM and other applications can use it too:

```python
# guard.py: uvicorn guard:app
import os

import httpx
from fastapi import FastAPI

app = FastAPI()
MODEL = {"url": os.environ["MODEL_URL"], "model": os.environ["MODEL_NAME"]}  # any server with /chat/completions
RULE = "Does the assistant recommend to buy or sell a certain security? Answer with yes or no only."


@app.post("/beta/litellm_basic_guardrail_api")
async def judge(body: dict) -> dict:
    if body["input_type"] != "response":
        return {"action": "NONE"}
    messages = [{"role": "system", "content": RULE}, {"role": "user", "content": body["texts"][0]}]
    async with httpx.AsyncClient(timeout=8) as http:
        reply = await http.post(f"{MODEL['url']}/chat/completions", json={"model": MODEL["model"], "messages": messages, "temperature": 0})
    answer = reply.raise_for_status().json()["choices"][0]["message"]["content"].strip().lower()
    if answer.startswith("no"):
        return {"action": "NONE"}
    return {"action": "BLOCKED", "blocked_reason": "advises to buy or sell", "category": "advice"}
```

Answer quickly: a streamed answer waits for every verdict. A guard is asked at most four times at once for a long text.

## A safety model, ready to use

Llama Guard and similar models are trained for the usual kinds of harmful content. With vLLM:

```sh
vllm serve meta-llama/Llama-Guard-4-12B --max-model-len 8192
```

```yaml
llm:
  models:
    llama-guard: { provider: vllm, base_url: "http://guard:8000/v1", model: meta-llama/Llama-Guard-4-12B, max_tokens: 100 }
guardrails:
  models:
    safety:
      type: safety
      model: llama-guard
      places: [input, output]
      action: flag # count for a week, then: refuse
      ignore: [S6] # specialised advice, if your agent gives it
```

`meta-llama/Llama-Guard-3-1B` needs far less memory and is less exact. Watch `agentburst_guardrail_verdicts_total` before you change `flag` to `refuse`.
