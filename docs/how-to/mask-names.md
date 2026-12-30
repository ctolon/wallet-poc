# Mask names and addresses

E-mail addresses, phone numbers, IBANs, cards and Turkish identity numbers have a form, so patterns find them. A name has none. [Presidio](https://github.com/microsoft/presidio) finds names with a language model of its own; with `names.url` set, they are replaced before an external model sees a text, and put back in its answer.

```mermaid
sequenceDiagram
  participant A as Application
  participant P as Presidio analyzer
  participant M as External model
  A->>P: Write to Maria Schmidt in Berlin
  P-->>A: PERSON 9 to 22, LOCATION 26 to 32
  A->>M: Write to <PERSON_1> in <LOCATION_1>
  M-->>A: Done, <PERSON_1> will get it.
  Note over A: The user reads "Done, Maria Schmidt will get it."
```

1. Run the analyzer inside of your network. It needs about 1 GB of memory and no access to anything:

   ```yaml
   # docker-compose.override.yml
   services:
     presidio-analyzer:
       image: mcr.microsoft.com/presidio-analyzer:latest # pin a digest
       mem_limit: 2g
       restart: unless-stopped
   ```

2. Name it in `deploy/config.yaml`:

   ```yaml
   names:
     url: http://presidio-analyzer:3000
     entities: [PERSON, LOCATION]
     ignore: [Examplesoft] # your own company is not personal data
   ```

3. Ask an agent with an external model something with a name in it, and look at the request in your traces: it holds `<PERSON_1>`.

## What to know

- **It misses some and finds too many.** A model decides what is a name. Test it with texts of your own before you rely on it, and set `min_score` and `ignore` by what you see. `entities: []` takes everything Presidio knows, which also hides dates and nationalities that an agent may need.
- **One language at a time.** The image has English. For another one build an image with that language and set `language`; the [documentation of Presidio](https://microsoft.github.io/presidio/analyzer/languages/) says how.
- **Without the analyzer no text goes out.** Runs with an external model then fail with `unavailable`. `when_it_fails: allow` sends the text with what the patterns find.
- **Where it works:** for everything an external chat model gets, for guards with `external: true`, and in the instructions of the agent too. Models inside of your network see the names. Texts for external embeddings, reranking, web search and speech, and logs, are only cleaned by pattern.
- **Time:** about 10 ms for a short text on a CPU. A text that was looked at before is not sent again while the process runs.
- A name that was found once is masked in the whole run, also where Presidio did not see it.
