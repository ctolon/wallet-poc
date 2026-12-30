# Images and speech

Both are off by default. An agent with `features.images` sees pictures in messages. With `features.speech` people can talk to it and have its answers read aloud. To switch them on: [how-to/add-images-and-speech.md](how-to/add-images-and-speech.md).

- [The way of an image](#the-way-of-an-image)
- [Which models get images](#which-models-get-images)
- [Sending images](#sending-images)
- [Speech](#speech)

## The way of an image

```mermaid
flowchart LR
  upload[POST /v1/images] --> check{Image by its content?<br/>Small enough?}
  inline[data: URL<br/>in a message] --> check
  check -- no --> refused[413 or 422]
  check -- yes --> table[(Table images,<br/>encrypted)]
  table -- id --> message[Message of the user]
  message --> run[Run]
  run --> history[(Checkpoint:<br/>only the id)]
  run --> wrapper[Model call]
  table -- bytes --> wrapper --> model[Model]
```

A message holds a reference, never the bytes. That keeps checkpoints small, although the model is sent the whole conversation with every call. The bytes join a call at the last moment.

| | |
|---|---|
| Formats | PNG, JPEG, GIF, WebP. The content decides, not the name or the header |
| Size | `images.max_mb` for each image, at most 20 in a message |
| How many the model sees | The newest `images.per_request`. In place of older ones it reads that there was an image |
| Whose they are | The user's. The id of somebody else's image is refused as if it did not exist. An image belongs to one conversation; upload it again for another one |
| How long they stay | As long as the conversation. An upload that no message has named is deleted after a day |

## Which models get images

A model has to understand images; the application cannot find that out. A model that does not answers with an error, and the run fails with it.

Personal data in a picture cannot be masked: a photo of an identity card shows everything. So with `features.pii_masking` an external model gets no images, and a message with one is refused:

```mermaid
flowchart TB
  image[Message with an image] --> ext{Is the model external?}
  ext -- no --> sent[Image is sent]
  ext -- yes --> pii{features.pii_masking}
  pii -- off --> sent
  pii -- on --> un{images.unmasked}
  un -- "true" --> sent
  un -- "false" --> no[Refused, with the reason]
```

Set `images.unmasked: true` when the contract with the provider covers it, or use a model of your own with `external: false`.

Two more limits:

- **Guardrails read text.** Words inside a picture reach the model unchecked. A picture can carry instructions, just like a web page.
- **Subagents get text only.** The main agent describes in its task what is in the picture.

## Sending images

Upload first and name the id. This is best for web pages, because the upload is over before the user presses send:

```sh
ID=$(curl -s localhost:8000/v1/images -H "X-API-Key: $KEY" -H "X-User-Id: ada" -F file=@receipt.png | jq -r .id)
curl localhost:8000/v1/agents/assistant/invoke -H "X-API-Key: $KEY" -H "X-User-Id: ada" -H "Content-Type: application/json" \
  -d "{\"input\": [{\"role\": \"user\", \"content\": \"What did I pay?\", \"images\": [\"$ID\"]}]}"
```

Or put a `data:` URL in place of the id. The body then has to fit into `api.max_body_kb`, and base64 makes an image a third larger. Addresses such as `https://…` are refused everywhere: the server fetches nothing on behalf of a client.

| Over | How |
|---|---|
| `/v1/agents/…` | `images` of a message: ids or `data:` URLs |
| `/v1/chat/completions` | `{"type": "image_url", "image_url": {"url": "data:image/png;base64,…"}}`; an id works as `url` too |
| `/v1/responses` | `{"type": "input_image", "image_url": "data:image/png;base64,…"}` |
| AG-UI | An `image` part whose source is of type `data` |
| A2A | A part with `raw` bytes and a media type `image/…`. The card names the formats |
| Web application | Attach, paste or drop |
| Playground, terminal chat | The button beside the message; `/image PATH` or `--image PATH` |

`GET /v1/images/{id}` returns an image to its user. `GET /v1/capabilities` tells a client what is switched on, so it can hide a button.

## Speech

The application passes audio on to a service that speaks OpenAI's audio API. There are two halves, each with an address of its own; one alone is fine.

```mermaid
sequenceDiagram
  participant P as Person
  participant C as Client
  participant A as API
  participant S as Speech service
  P->>C: speaks
  C->>A: POST /v1/audio/transcriptions
  A->>S: recording
  S-->>A: text
  A-->>C: text, to read and correct
  C->>A: message, as always
  A-->>C: answer
  C->>A: POST /v1/audio/speech
  A->>S: text
  S-->>C: audio, while it is made
```

The text of a recording goes back to the client, not to the agent. The user sees it before it is sent, and everything after that works as if it had been typed: guardrails, masking, approvals.

| | Listening | Speaking |
|---|---|---|
| Path | `POST /v1/audio/transcriptions` | `POST /v1/audio/speech` |
| Settings | `speech.transcription` | `speech.synthesis` |
| Limit | `max_mb` | `max_chars` |
| Personal data | The recording leaves as it is; it cannot be masked | Removed from the text, unless `external: false` |

`/v1/chat/completions` and `/v1/responses` also take a recording in a message, as `input_audio`. It is turned into text first, and the agent gets that text at once.

Recordings and audio are not stored. Both paths need the scope `chat` and count for `rate_limit`. They are not a live voice call: there is no interrupting, and the answer is read once it is there.
