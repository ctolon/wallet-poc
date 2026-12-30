# Add images and speech

What happens behind these settings: [images-and-speech.md](../images-and-speech.md).

## Images

```yaml
# deploy/config.yaml
features: { images: true }
images: { unmasked: true } # only if an external model may see pictures that cannot be masked
```

The model of the agent has to understand images. If only one of your models does, make it an agent of its own:

```yaml
llm:
  models:
    eyes: { provider: vllm, model: your-vision-model, base_url: http://vllm:8000/v1, external: false }
```

```json
{ "slug": "receipts", "name": "Receipts", "config": { "model": "eyes", "system_prompt": "You read receipts. Say what you cannot read." } }
```

Its `fallback_models` have to understand images too.

Try it:

```sh
wallet-assistant-admin chat --agent receipts --image receipt.png --print "What did I pay?"
```

## Speech

Any service with the paths `/audio/transcriptions` and `/audio/speech` works:

| Service | Listens | Speaks | |
|---|---|---|---|
| [Speaches](https://github.com/speaches-ai/speaches) | yes | yes | Your own server, with Whisper and Kokoro |
| [Kokoro-FastAPI](https://github.com/remsky/Kokoro-FastAPI) | | yes | Your own server, runs without a GPU |
| vLLM | yes | | Your own server, with a speech model such as Whisper |
| LiteLLM | yes | yes | In front of many providers |
| OpenAI | yes | | Take a current model from their list; older ones are being switched off |

```yaml
# deploy/config.yaml
features: { speech: true }
speech:
  transcription:
    base_url: http://speaches:8000/v1
    model: Systran/faster-whisper-small
    language: en # leave it out when people speak several
  synthesis:
    base_url: http://speaches:8000/v1
    model: speaches-ai/Kokoro-82M-v1.0-ONNX
    voice: af_heart
    external: false # it runs with you, so names and numbers are read out
```

A key goes into `app.env`, and the setting refers to it: `api_key: env:SPEECH_API_KEY`. Some servers want a model downloaded before its first use; their documentation says how.

Try both halves:

```sh
curl localhost:8000/v1/audio/speech -H "X-API-Key: $KEY" -H "X-User-Id: ada" \
  -H "Content-Type: application/json" -d '{"input": "Good morning."}' -o morning.mp3
curl localhost:8000/v1/audio/transcriptions -H "X-API-Key: $KEY" -H "X-User-Id: ada" -F file=@morning.mp3
```

A browser only opens the microphone on `localhost` or over HTTPS.

## A service with another API

`src/wallet_assistant/adapters/speech.py` is the only place that knows the service. Write a class with `transcribe` and `speak` as `Speech` in `src/wallet_assistant/application/ports/__init__.py` describes them, and create it in `src/wallet_assistant/bootstrap.py` in place of `HttpSpeech`.

## When it does not work

| You see | Reason |
|---|---|
| No button in the client | `GET /v1/capabilities` says what is on. After a change of `features`, restart |
| `this model gets no images` | The model is external and `images.unmasked` is off |
| The run fails as soon as an image is there | The model does not understand images; the log has its answer |
| 413 | `images.max_mb`, `speech.transcription.max_mb`, or for a `data:` URL `api.max_body_kb`. A proxy in front has a limit too |
| 503 from `/v1/audio/…` | The speech service does not answer; `base_url` has to end with `/v1` |
