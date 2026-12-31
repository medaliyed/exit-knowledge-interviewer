# Runtime flows

What `eki` does at runtime, one page per flow. Pages include diagrams,
walkthroughs that cite the code, failure modes and the things worth knowing
before changing a flow.

For the static picture (pipeline, components, workflow graph, data model) see
[../architecture.md](../architecture.md).

| Flow | Trigger | In one line |
| --- | --- | --- |
| [Email/password sign in](sign-in.md) | Invitation link or `/auth/login` | Set a password, restore a bounded session, change a password or revoke access. |
| [Expert browser workspace](browser-workspace.md) | `/` on the FastAPI server | Sign in, review a plan, interview, resume saved work and use approved knowledge through the authenticated API. |
| [Ingest one expert's work](ingest.md) | `eki ingest` | Read sources through read-only MCP servers, redact twice, store and index a run atomically. |
| [Draft an interview plan](draft-plan.md) | `eki plan`, `POST /runs/{id}/plan` | Pick the highest-gap topics and have a model draft questions that must quote an artifact. |
| [Message delivery and recovery](message-delivery.md) | Message POST or receipt resume | Save a question-bound message before processing and resume without repeating logical effects. |
| [One interview turn](interview-turn.md) | `eki interview`, `POST /sessions/{id}/messages` | Store the answer, let the interviewer model note it and ask again, checkpoint at every question. |
| [Focused follow-up](follow-up.md) | Explicit saved request, gap selection and authenticated plan approval | Revisit selected sections through the existing graph with durable session-wide limits. |
| [Maintain knowledge](maintenance.md) | Admin handover, entry review date or reader report | Transfer responsibility, review freshness and triage private feedback under the current owner. |
| [Review and approve an entry](review-entry.md) | `eki review`, `POST /entries/{id}/approve` | Show the draft with its unsupported claims, then approve it under lock with a decision and an audit event. |
| [Grade golden interviews](grade-interviews.md) | `python evals/grade.py` | Interview one planted topic per isolated schema, score it and save or compare redacted reports. |
| [Search and ask](search-and-ask.md) | `eki search`, `eki ask`, `/runbook/search`, `/runbook/ask` | Rank approved entries, prepared by background indexing jobs, with keyword and vector search under access rules; answer with exact claims or abstain. |

The pipeline flows run in order for one expert; the browser workspace spans
them. `eki map` sits between the first
two; it is described at the end of [ingest.md](ingest.md).

## Triggers without a page

These are single-component operations. A sentence is enough.

| Trigger | What it does |
| --- | --- |
| `eki migrate` | Applies the SQL migrations in order and creates the workflow checkpoint tables. |
| `eki map`, `eki gaps` | Builds topics and gap scores from a stored run; prints the ranking. No model, no source access. |
| `GET/PATCH /plans/{id}` | Reads a plan; removes, adds or reorders topics until it is approved. |
| `POST /plans/{id}/approve` | Freezes the plan, opens its session and runs the workflow to the first question. Covered in [draft-plan.md](draft-plan.md) and [interview-turn.md](interview-turn.md). |
| `GET /sessions/{id}` | Returns the transcript, notes and open items. Confidential text is replaced by a marker. |
| `POST /sessions/{id}/synthesise` | Rebuilds draft entries from the notes; approved, rejected and hand-edited entries are kept. |
| `PATCH /entries/{id}`, `POST /entries/{id}/reject` | Variants of the review flow, described in [review-entry.md](review-entry.md). |
| `eki export`, `GET /entries/{id}/markdown`, `GET /runbook/export` | Renders approved, permitted entries as Markdown. One read, no model. |
| `eki access`, `/runs/{id}/owner`, `/runs/{id}/access` | Sets a run's owner and readers, with an audit event in the same transaction. |
| `eki audit`, `GET /runs/{id}/audit` | Pages through a run's audit events by ascending ID; local `eki audit --auth` lists run-less authentication events and `eki audit --run-less` the other events of no run. |
| `eki usage --run ID [--json]` | Totals a run's model calls from its audit events, per operation and model: calls, failed and unfinished calls, provider-reported tokens, and texts embedded. One read, no model. A call that served several runs is counted in each. |
| `eki reindex-artifacts --run ID` | Atomically replaces a run's artifact vectors/model identity; described in [ingest.md](ingest.md). |
| `eki models check [--ping]` | Prints each model role's model, endpoint, limits, credential availability and listed capability, with no database or provider call. `--ping` adds one small audited real call per configured role. See [../model-providers.md](../model-providers.md). |
| `GET /healthz` | Returns `{"status": "ok"}`. No authentication, no database. |

## Known gaps, collected

Things the flow pages flag. Each is cited on its page.

- **Real-provider calls interrupted before their result is persisted may repeat**
  on recovery. Accepted messages and stored replies survive.
  ([message-delivery.md](message-delivery.md))
- **Search preparation is asynchronous.** Approved entries can be opened and
  exported before indexing finishes. The UI reports preparation/retry status.
  Vector comparison remains exact, so ranking cost grows with approved sections.
  ([search-and-ask.md](search-and-ask.md))
- **Artifact retrieval is lexical by default.** A separately configured semantic
  model is supported; its real-provider quality remains unverified.
  ([ingest.md](ingest.md))
- **Nothing here has been evaluated against a real model, or run against a
  real source.** All flows were traced by reading the code and are exercised
  by tests with scripted model doubles and the synthetic corpus. One run with
  a real model (November 2026) finished an interview on the synthetic corpus;
  its quality was never measured.

- **Manual screen-reader validation remains pending.** Automated browser
  interaction, responsive-layout and accessibility checks cover the workspace.
  ([browser-workspace.md](browser-workspace.md))
