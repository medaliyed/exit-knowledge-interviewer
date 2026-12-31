# Phase 11 proposal: a first real source (local git clone)

**Status:** proposed on 2026-12-31; awaiting approval before implementation.
**Proposed requirement F24:** ingest one expert's commit history from
operator-selected git clones on the local disk, read-only and offline, through
the existing redaction, scoping, audit and mapping pipeline.

## Goal and verified baseline

Every connector reads the synthetic corpus under `EKI_SOURCE_DIR`. Nothing has
ever ingested a real history, so topic clustering and gap scoring are untested
on real data. A local clone is the lowest-risk first real source: no network,
no remote account, no credential, and the data is already on the operator's
machine.

Verified in the repository:

- `mcp_servers/git_server.py` builds its tools (`list_commits`,
  `list_pull_requests`, `list_documents`, `get_document`, `get_repo_activity`,
  `get_path_activity`) from `git/commits.jsonl`, `git/pull_requests.jsonl` and
  `wiki/*.md`. The scope (expert, dates, work domains) is fixed at startup.
- `eki.ingest.pipeline.ingest_from_source` always starts the git and tickets
  servers against one `source_dir`; mail starts only when folders are selected.
- The client validates every wire item (`eki.ingest.wire`) and redacts again.
  A commit artifact is the message, file paths and line counts. No diff body is
  ingested today.
- Selected mail folders are already stored on the run (migration 0007); there
  is no equivalent record of which repositories a run read.

## This phase needs a rule change first

`CLAUDE.md` says: "Only synthetic fixtures. No real mail, tickets or private
repos anywhere." A real clone contradicts it. The rule is the owner's; this
plan cannot proceed without a decision. Proposed replacement:

> Tests, fixtures, evals, docs and anything committed stay synthetic. At
> runtime the only real source is a local git clone the operator names
> explicitly with `--git-repo`. No real mail, tickets, remote Git host or
> credentials. Never copy content from a real repository into this repository.

What the owner should know before agreeing:

- Redacted commit messages and file paths of the selected repository reach the
  configured model provider during plan drafting and interviewing, exactly as
  synthetic ones do today. Redaction removes credentials and non-work email
  addresses; it does not remove proprietary wording or colleagues' names on
  work domains.
- They are stored in Postgres and, if tracing is on, in Langfuse.
- A local or self-hosted model (Phase 10) keeps all of it on the machine.

## Proposed implementation

### 11a: read a clone safely

A new read-only server, `mcp_servers.git_clone_server`, exposes the same tool
names and wire models as `git_server`, so the client, validation, redaction and
mapping are unchanged. It shells out to the installed `git` binary; no new
dependency. (A library such as dulwich or pygit2 would be a new dependency and
needs separate approval.)

A repository's own configuration is untrusted input: `.git/config` can name
programs that git would run (`core.fsmonitor`, `core.pager`, `diff.external`,
textconv filters, hooks). Every invocation therefore:

- uses a fixed allowlist of subcommands: `rev-parse`, `log`, `ls-tree`,
  `cat-file`. Never `fetch`, `pull`, `push`, `checkout`, `gc`, `config`, `add`
  or anything that writes or reaches a network;
- runs without a shell, with arguments as a list, `--end-of-options` before any
  revision and `--` before any path;
- sets `GIT_CONFIG_NOSYSTEM=1`, `GIT_CONFIG_GLOBAL=/dev/null`,
  `GIT_TERMINAL_PROMPT=0`, `GIT_OPTIONAL_LOCKS=0`, and overrides
  `core.fsmonitor=false`, `core.hooksPath=/dev/null`, `core.pager=cat`,
  `protocol.allow=never` on the command line; passes `--no-ext-diff` and
  `--no-textconv`;
- has a timeout and an output size cap, and decodes with replacement so an
  invalid byte cannot crash ingestion.

The exact flags are checked against the installed git's documentation during
implementation, and each neutralised setting gets a red-team test with a
hostile `.git/config`.

Tool behavior over a clone:

| Tool | Behavior |
| --- | --- |
| `list_commits` | Non-merge commits authored by the expert's email in the date range, all local branches, deduplicated by SHA: message, paths, additions/deletions. |
| `get_repo_activity`, `get_path_activity` | Counts and first/last dates for the expert and for everyone else. No other author's text or identity. |
| `list_documents`, `get_document` | Markdown files at `HEAD` under an allowlist (`README*`, `docs/**/*.md`), size-capped. These feed the "docs exist" part of the gap score. |
| `list_pull_requests` | Always empty. A clone holds no pull requests or reviews. |

### 11b: select repositories explicitly

`eki ingest --git-repo PATH` (repeatable) switches the git source from the
corpus to the named clones. Like mail folders, the selection is fixed at server
startup, validated (an existing directory that is a git work tree or bare
repository, resolved once, no traversal), and stored on the run by a new
migration so a run records what it read. Without `--git-repo` nothing changes.

Tickets and mail are not real in this phase. With `--git-repo` and no
`EKI_SOURCE_DIR`, the run is git-only; the tickets server is not started. This
needs a small change in `ingest_from_source`, covered by a test that a
git-only run maps and scores.

The repository name shown in topics is the directory name. An optional
`--expert-alias-email` (repeatable) covers an expert who committed under more
than one address; each alias must be on a configured work domain.

### 11c: evidence and documentation

- Tests build throwaway repositories in `tmp_path` with scripted synthetic
  commits. No real repository is used by any test, and CI needs only `git`.
- One manual run against a real clone of the owner's choice, recorded in the
  outcome as counts only (commits, topics, redaction counts, duration). No
  content from that repository is copied into this one.
- Update `docs/flows/ingest.md`, `mcp_servers/README.md`, `README.md`, the
  tutorial and `CLAUDE.md` (including the reworded hard rule).

## Acceptance criteria

1. A run over a throwaway repository produces the same artifact shape as the
   synthetic corpus and completes `eki map` and `eki gaps`.
2. Only the expert's commits in the date range are returned; other authors
   appear as counts and dates only.
3. Secrets planted in commit messages and file paths are redacted at the
   server and again at the client; none reaches the database.
4. A hostile `.git/config` (fsmonitor, pager, external diff, hooks) executes
   nothing. An expert email or path that looks like an option is treated as
   data. A symlinked or nonexistent repository path is refused.
5. The repository is byte-for-byte unchanged after ingestion (no index, lock or
   ref writes), checked by comparing a tree hash of `.git` before and after.
6. Runs without `--git-repo` behave exactly as before; existing tests pass
   unchanged.
7. The run records its selected repositories; MCP calls are audited as today.
8. pytest, the quality gate, ruff and mypy pass. The outcome records the manual
   real-clone run or states plainly that it was not done.

## Decisions needed

| # | Question | Recommendation |
| --- | --- | --- |
| D1 | Accept the reworded hard rule above? | Yes, as written, or tell me the wording you want. Nothing else can start without it. |
| D2 | `git` binary through subprocess, or a library? | Subprocess. No new dependency, and the hardening above is testable. |
| D3 | Ingest diff bodies? | No. Messages, paths and counts match today's artifact and keep source code away from the model. |
| D4 | Ingest in-repo Markdown docs? | Yes, allowlisted and size-capped. Without them every topic looks undocumented. |
| D5 | Allow alias email addresses? | Yes, work domains only. |
| D6 | Require a local model for real repositories? | No, but print the configured provider and ask for `--confirm-provider` on the first real ingest. |

## Out of scope

GitHub, GitLab or any remote host; pull requests and reviews; real tickets or
mail; cloning or fetching; credentials of any kind; submodule contents; LFS
objects; diff or file contents other than the allowlisted Markdown docs.

Implementation approval is required by `CLAUDE.md`'s working agreement:
"Plan one phase at a time, save it to `docs/plans/phase-N.md`, and wait for
human approval before writing implementation code."
