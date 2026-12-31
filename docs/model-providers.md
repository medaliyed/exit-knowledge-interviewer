# Model providers

`eki` reaches every model through LiteLLM. Five roles are configured
independently, so one deployment can mix providers:

| Role | Setting | Required | Needs |
| --- | --- | --- | --- |
| `drafter` | `EKI_MODEL_DRAFTER` | for `eki plan` | chat |
| `interviewer` | `EKI_MODEL_INTERVIEWER` | for interviews | chat with tool calling |
| `answerer` | `EKI_MODEL_ANSWERER` | no; blank uses extraction | chat |
| `embedding` | `EKI_MODEL_EMBEDDING` | no; blank uses offline hashing | 256-dimension embeddings |
| `artifact_embedding` | `EKI_MODEL_ARTIFACT_EMBEDDING` | no; blank uses offline hashing | 256-dimension embeddings |

A model name is a LiteLLM name: `provider/model`. The provider's credential is
read by LiteLLM from the provider's own environment variable. Nothing else is
needed for a hosted provider with one account.

## Per-role options

`EKI_MODEL_OPTIONS` is an optional JSON object keyed by role. Use it when a role
needs its own endpoint, its own credential, an API version or different limits.

| Option | Meaning |
| --- | --- |
| `api_base` | `http(s)` URL of the endpoint. No credentials, query or fragment in the URL. |
| `api_key_env` | The **name** of the environment variable that holds the credential. |
| `api_version` | API version label, for providers that need one. |
| `timeout_seconds` | Per-call timeout for this role. Default: `EKI_MODEL_TIMEOUT_SECONDS`. |
| `max_tokens` | Output cap, chat roles only. Default 4096. |

Rules:

- A credential is never written in the JSON. An unknown option, including an
  inline `api_key`, is refused when settings load, and the error does not repeat
  the value.
- The credential variable is read when the provider is called. If it is not
  set, the call fails with `credential variable NAME is not set` before any
  request is sent.
- Only these options are forwarded to LiteLLM. Arbitrary SDK arguments are not.
- Each call is one provider request (`max_retries=0`); the audit log records one
  attempt per call. Retrying is done by the workflow's own recovery.

Check a configuration without calling a provider:

```bash
uv run eki models check
```

It prints each role's model, endpoint, limits, whether its credential is
present (names only) and what LiteLLM's bundled model list says about the
capability the role needs. Exit code 1 means a named credential is missing, a
required role has no model, or the list states the model cannot do the job
(for example an interviewer without tool calling). `unknown` is not a failure:
a custom or unlisted deployment is only proven by a real call.

This check cannot tell whether a key still works: an expired key counts as
present. To prove each deployment answers, add `--ping`:

```bash
uv run eki models check --ping
```

It makes one small real call per configured role, with the same redaction and
audit as every other model call, so it needs the database (`eki migrate`
applied) and costs a few tokens per role. The interviewer is asked to call a
tool and fails the ping if it answers without one; an embedder must return
256-dimension vectors. A role whose named credential is missing is skipped. A
failure shows the error type and, when the provider gave one, the HTTP status
(for example `AuthenticationError (HTTP 401)`), because a provider's message
can repeat a key or a prompt. The status is the reliable part: 401 or 403 is a
refused key, 429 is throttling, 5xx is the provider's side; some providers
name an expired key `BadRequestError`. Ping calls are stored as run-less
`model` audit events (`check_model` for chat, `embedding` for embedders) under
`local-operator`; read them with `uv run eki audit --run-less`. A passing ping
says the deployment answers now, not that its answers are good.

## Recipes

Replace `<model>` and `<deployment>` with names you have access to. Listing a
provider here does not certify every model it serves: the interviewer needs
tool calling, and an embedder must return 256-dimension vectors when asked
(vectors of another size are refused, never truncated).

### Groq

```bash
EKI_MODEL_INTERVIEWER=groq/<model>
EKI_MODEL_DRAFTER=groq/<model>
GROQ_API_KEY=...
```

Groq serves no embedding models; leave the embedding roles blank or use another
provider for them.

### OpenAI

```bash
EKI_MODEL_INTERVIEWER=openai/<model>
EKI_MODEL_DRAFTER=openai/<model>
EKI_MODEL_EMBEDDING=openai/<embedding-model>
OPENAI_API_KEY=...
```

### Anthropic

```bash
EKI_MODEL_INTERVIEWER=anthropic/<model>
EKI_MODEL_DRAFTER=anthropic/<model>
ANTHROPIC_API_KEY=...
```

### Gemini

```bash
EKI_MODEL_INTERVIEWER=gemini/<model>
EKI_MODEL_DRAFTER=gemini/<model>
GEMINI_API_KEY=...
```

### Azure OpenAI

The model name is the deployment name. Either set LiteLLM's `AZURE_API_KEY`,
`AZURE_API_BASE` and `AZURE_API_VERSION`, or configure the role:

```bash
EKI_MODEL_INTERVIEWER=azure/<deployment>
EKI_MODEL_OPTIONS={"interviewer":{"api_base":"https://<resource>.openai.azure.com","api_version":"<version>","api_key_env":"AZURE_INTERVIEWER_KEY"}}
AZURE_INTERVIEWER_KEY=...
```

### Ollama

```bash
EKI_MODEL_INTERVIEWER=ollama_chat/<model>
EKI_MODEL_DRAFTER=ollama_chat/<model>
EKI_MODEL_OPTIONS={"interviewer":{"api_base":"http://localhost:11434","timeout_seconds":180},"drafter":{"api_base":"http://localhost:11434","timeout_seconds":180}}
```

No credential is needed. Local models are slower; raise the timeout.

### Any OpenAI-compatible endpoint

```bash
EKI_MODEL_DRAFTER=openai/<model-name-on-that-server>
EKI_MODEL_OPTIONS={"drafter":{"api_base":"http://localhost:8000/v1","api_key_env":"LOCAL_LLM_KEY"}}
LOCAL_LLM_KEY=anything
```

The OpenAI client expects a non-empty key even when the server ignores it;
point `api_key_env` at a variable holding a placeholder.

### Mixed providers

```bash
EKI_MODEL_DRAFTER=groq/<model>
EKI_MODEL_INTERVIEWER=anthropic/<model>
EKI_MODEL_ANSWERER=openai/<model>
EKI_MODEL_EMBEDDING=openai/<embedding-model>
EKI_MODEL_ARTIFACT_EMBEDDING=openai/<embedding-model-on-your-gateway>
EKI_MODEL_OPTIONS={"artifact_embedding":{"api_base":"https://gateway.internal.example/v1","api_key_env":"GATEWAY_KEY"},"interviewer":{"max_tokens":2048}}
GROQ_API_KEY=...
ANTHROPIC_API_KEY=...
OPENAI_API_KEY=...
GATEWAY_KEY=...
```

Here the runbook and artifact indexes use the same provider family at two
endpoints, so they are two separate vector spaces.

## What changing a setting does to saved work

| Change | Effect |
| --- | --- |
| Rotate a credential, or rename its variable | Nothing is invalidated. |
| Embedding `api_base` or `api_version` | A new index identity. Runbook entries are re-indexed for it by the index worker; existing rows for the old identity stay registered. |
| Artifact embedding `api_base`, `api_version` or model | New ingests use it. A run indexed with a custom deployment that is no longer configured refuses queries with a reindex/configuration error; run `eki reindex-artifacts --run ID` or restore the setting. A run indexed at the provider's default endpoint keeps being queried there. |
| Drafter `api_base`, `api_version`, `timeout_seconds` or `max_tokens` | An unfinished plan generation cannot be resumed under the new settings; start a new generation. |
| Another role's options | No effect on drafting recovery. |

An index identity is `litellm:<model>:256` for a provider's default endpoint
and `litellm+<digest>:<model>:256` for a custom one. The digest covers the
endpoint and API version only. Identities, audit events and fingerprints hold
no credential, and identities hold no endpoint text.

## Live tests and graded runs

Live tests and `evals/grade.py` use the same factories as the runtime, so role
options apply to them too. They call a model only after an opt-in from the
process environment:

- export a provider credential (`GROQ_API_KEY`, `OPENAI_API_KEY`, ...), or
- for a keyless endpoint or a credential under a custom name, export
  `EKI_LIVE_OPT_IN=1` (and export the custom credential itself).

An entry in `.env` is never consent. Call budgets (`--max-calls`) still apply.

## Not covered

No automatic fallback between providers, no load balancing and no provider
change during a call. Portability does not mean equal quality: judge each
deployment with the golden interview scorecard (`evals/README.md`).
