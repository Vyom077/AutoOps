# LLM providers: OpenAI, Anthropic (Claude), Google Gemini, or your own model

AutoOps works with **no model at all** (built-in rules, nothing leaves your network). To get
better root-cause analysis and code-fix pull requests you can add a key for **any** of three hosted
providers, or point it at a model server inside your network. You can use **several at once** and
choose, per job, which provider and model answers.

Everything is configured in the dashboard: **Settings → LLM & AI mode**. No restart, no file edits.

## 1. Add a key (any one is enough)

| Provider | Where to get a key | Key looks like | Models (defaults) |
|---|---|---|---|
| **OpenAI** | [platform.openai.com/api-keys](https://platform.openai.com/api-keys) | `sk-…` | `gpt-6-sol`, `gpt-6-luna` |
| **Anthropic (Claude)** | [platform.claude.com/settings/keys](https://platform.claude.com/settings/keys) | `sk-ant-…` | `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-5-5` (also `claude-fable-5-1`) |
| **Google Gemini** | [aistudio.google.com/apikey](https://aistudio.google.com/apikey) | `AIza…` | `gemini-3.1-pro-preview`, `gemini-3.8-flash`, `gemini-3.5-flash-lite` |

Paste the key into the provider's card and press **Save settings**. Keys are write-only: the
dashboard never shows them again, only "Set · from the dashboard" (or "from .env"). Pasted spaces and
newlines are trimmed. Press the card's **Test connection** to check it: you get a plain sentence
("Works · claude-haiku-5-5 · 420 ms", or "401: the Anthropic (Claude) API key was rejected …") and the
list of models the key can use.

Via environment variables instead (`.env`; a value saved in the dashboard overrides `.env`):

```sh
AUTOOPS_OPENAI_API_KEY=sk-...
AUTOOPS_ANTHROPIC_API_KEY=sk-ant-...
AUTOOPS_GEMINI_API_KEY=AIza...
```

## 2. Choose which model does what

AutoOps asks a model for four different jobs. Pick what fits (a small fast model for the cheap job, your
strongest for code):

| Job | What it does | Good choice |
|---|---|---|
| **Fast** | short summaries, postmortem drafts | `claude-haiku-5-5`, `gemini-3.5-flash-lite`, `gpt-6-luna` |
| **Reasoning** | root-cause analysis, choosing the fix | `claude-sonnet-5-5`, `gemini-3.8-flash`, `gpt-6-luna` |
| **Code** | writes the fix for a pull / merge request | `claude-opus-5-5`, `gemini-3.1-pro-preview`, `gpt-6-sol` |
| **Embeddings** | finds similar past incidents | `gemini-embedding-2`, `text-embedding-3-small` |

Switching a job's provider fills in that provider's recommended model; you can type any model id the
provider serves. The model list in each picker comes from your key (when the provider can list models).

```mermaid
flowchart TD
    J["A job: fast / reasoning / code"] --> C{"Provider chosen<br/>for the job has a key?"}
    C -->|yes| P1["That provider + the model you picked"]
    C -->|no| N{"Another provider<br/>has a key?"}
    N -->|yes| P2["The next one with a key<br/>(order: OpenAI, Claude, Gemini)<br/>using its own recommended model"]
    N -->|no| R["Rule-based path<br/>(nothing leaves your network)"]
    P1 -->|call fails| N
    P2 -->|call fails| N2{"Any provider left?"}
    N2 -->|yes| P2
    N2 -->|no| R
```

- The table under **Which model does what** shows, for every job, **who really answers now** and warns when the
  chosen provider has no key ("No Anthropic (Claude) key: OpenAI answers instead.").
- When a provider fails (wrong key, quota, outage) the next one answers; if all fail, the rule-based path
  takes over and the incident says why, naming each provider.
- The incident timeline shows the model that answered, with the provider: `gpt-6-luna`,
  `anthropic/claude-sonnet-5-5`, `gemini/gemini-3.8-flash`.

Per-job settings by environment variable:

```sh
AUTOOPS_PROVIDER_FAST=gemini        AUTOOPS_MODEL_FAST=gemini-3.5-flash-lite
AUTOOPS_PROVIDER_REASONING=anthropic AUTOOPS_MODEL_REASONING=claude-sonnet-5-5
AUTOOPS_PROVIDER_CODE=openai        AUTOOPS_MODEL_CODE=gpt-6-sol
AUTOOPS_EMBED_PROVIDER=gemini       AUTOOPS_EMBED_MODEL=gemini-embedding-2
```

### How the diagnosis uses the model

The root-cause step is an agent (`autoops/triage_agent/`) on the **reasoning** job. It may make up to
`AUTOOPS_AGENT_MAX_TOOL_CALLS` (6) read-only lookups, so one incident can cost several model calls.
Rule-based checks grade the answer; below `AUTOOPS_EVAL_THRESHOLD` (0.7) the incident goes to a human.
`AUTOOPS_EVAL_JUDGE=true` adds an LLM judge on the **fast** job (one more call, never gates anything).
Without a model, offline rules produce the diagnosis.

## 3. Embeddings and the knowledge base

Anthropic has no embeddings service. If the embeddings provider is Claude, or the chosen provider has no
key, AutoOps uses a **local hashing embedder** (no data leaves, slightly less smart search) and Settings
says so. Postmortems always live in the AutoOps database; the vector index is rebuilt from it whenever you
change the embeddings provider or model, in a collection named after the provider and model, so
different vector sizes never mix (and a model whose vector size changes gets a fresh, sized collection).
Nothing is lost and the knowledge base never stops working.

## 4. Privacy: what each provider receives

- **Redaction runs before every provider** (API keys, tokens, passwords, emails, card numbers, private
  keys, optionally IPs) and can be switched off only deliberately (Settings → Redact secrets).
- Each hosted provider is its own line on **Data & privacy** with its host, purpose and data list
  (`api.openai.com`, `api.anthropic.com`, `generativelanguage.googleapis.com`), and every call is counted per
  destination (size and number of redactions, never content).
- AI mode **Off** and **Local model** never call a hosted provider, even if keys are saved; **Test connection**
  then says so instead of calling.
- Data retention and training terms are the provider's. Use a provider/plan that fits your policy; for
  strict environments use a local model.

## 5. AI mode

| Mode | Meaning |
|---|---|
| **Auto** (default) | hosted providers when any key is set, otherwise rule-based |
| **Hosted** (`openai` in the API, alias `hosted`) | hosted providers only; no key = rule-based |
| **Local model** | one OpenAI-compatible server in your network (Ollama, vLLM, LM Studio): set its URL; hosted providers are never called |
| **Off** | rule-based only; nothing leaves |

Local model setup is unchanged: see [INSTALL.md](INSTALL.md#local-model-nothing-leaves-your-network).

## 6. Why these SDKs (design notes)

- **OpenAI**: the `openai` SDK, Responses API with a chat-completions fallback for compatible servers (as before).
- **Anthropic**: the official `anthropic` SDK, structured output with `messages.parse` (the answer is validated
  against AutoOps' schema). Claude 5.x models reject a forced `tool_choice` and non-default sampling, so AutoOps
  uses neither; the temperature setting applies to OpenAI and local models only. Thinking stays at the model default.
- **Gemini**: the official `google-genai` SDK with `response_schema`, native embeddings and a real model
  list. It was chosen over Gemini's OpenAI-compatible endpoint because that layer is documented as limited
  for structured output; the SDK is the supported route for it. Gemini 3 models are tuned for their default
  temperature, so none is sent.
- A custom **base URL** per provider (Settings → provider card → Custom endpoint) is for a corporate gateway
  or proxy; leave it empty otherwise.

## 7. Troubleshooting

| You see | Meaning / fix |
|---|---|
| `401: the … API key was rejected` | wrong, revoked or another account's key: paste it again |
| `403: this … key may not use that model` | your plan or project cannot use that model id: pick another |
| `404: the model or endpoint was not found` | a typo in the model id, or a wrong custom endpoint |
| `429: rate limit or quota exceeded` | wait, or check billing; another provider answers meanwhile |
| "the model declined this request (safety filter)" | the provider refused; the next provider is tried |
| "No … key: … answers instead" | a job points at a provider without a key; add the key or pick another provider |
| Postmortem search feels weaker after switching | embeddings fell back to local hashing (e.g. Claude has none): pick Gemini or OpenAI for embeddings |

## 8. What is verified

In short: the routing, fallback, redaction, accounting, settings and the dashboard
are tested against fake provider clients; the real Anthropic and Gemini endpoints were reached with a
deliberately invalid key to confirm their error shapes are translated into the sentences above, and the
real SDK was used to build the structured-output request. **No real Anthropic or Gemini key was available,
so a full structured answer from those two has not been seen end to end.** The Gemini model ids come from
Google's release notes and could not be confirmed on Google's own model page from the build environment;
**Test connection** lists what your key can really use.
