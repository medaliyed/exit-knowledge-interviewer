# Phase 12 proposal: run it somewhere other than a laptop

**Status:** proposed on 2026-12-31; awaiting approval before implementation.
**Proposed requirement F25:** an operator can build one container image of the
app, start it next to Postgres with one command, tell whether it is ready to
serve, and back up and restore its data by following a written procedure.

Phase 11 (first real source) is a separate proposal and is not a prerequisite.

## Goal and verified baseline

Today the project runs only from a checkout with `uv run`. Verified in the
repository:

- `docker-compose.yml` starts Postgres and the Langfuse stack. There is no
  Dockerfile and no service for the app.
- `GET /healthz` returns `{"status": "ok"}` without touching the database
  (`src/eki/api/app.py`). An orchestrator cannot tell a working app from one
  whose database is down or unmigrated.
- At startup the app logs a warning when migrations are pending
  (`eki.db.pending_warning`) and then serves anyway.
- The built wheel contains `eki`, its migrations and the built workspace, but
  **not** `mcp_servers/`. `eki ingest` starts `mcp_servers.git_server`,
  `tickets_server` and `mail_server` as subprocesses, so an image must carry
  the source tree, not only the wheel.
- `EKI_ENV=prod` already refuses a non-HTTPS origin or an insecure cookie when
  settings load. Settings come from the environment; `.env` is optional.
- The runtime needs no Node: the built workspace is committed.
- No document describes deployment, upgrade order, backup or restore.

## Proposed implementation

### 12a: readiness (code, test first)

- `GET /readyz` beside `/healthz` in `src/eki/api/app.py`. Public, like
  `/healthz`, and listed with it in the OpenAPI exemption.
  - `200 {"status": "ready"}` when the database answers and
    `eki.db.pending_migrations` is empty.
  - `503 {"status": "unavailable", "reason": "database"}` when it cannot
    connect within 2 seconds.
  - `503 {"status": "unavailable", "reason": "migrations"}` when any migration
    is pending.
  - The body never holds a connection string, a migration name or exception
    text. Responses are `no-store`.
  - It opens its own short-lived connection through `eki.async_db.db`, not the
    request pool, so a slow readiness probe never takes a request's connection.
- `/healthz` stays as it is: it answers "the process is up".
- `eki migrate --check`: exit 0 when nothing is pending, exit 1 and the pending
  file names otherwise. It changes nothing. Deployment scripts use it.
- Tests in `tests/test_readiness.py`:
  `test_ready_when_the_database_is_migrated`,
  `test_unavailable_within_five_seconds_when_the_database_is_down` (asserts the
  body has no host, port or password),
  `test_unavailable_when_a_migration_is_pending`,
  `test_readyz_and_healthz_need_no_credentials`,
  `test_migrate_check_reports_pending_files_and_changes_nothing`.

### 12b: the image

- `Dockerfile`, two stages:
  - build: the `uv` 0.13.7 image for Python 3.12, pinned by digest; copies
    `pyproject.toml`, `uv.lock`, `README.md`, `LICENSE`, `NOTICE`, `src/` and
    `mcp_servers/`; runs `uv sync --locked --no-dev`.
  - runtime: `python:3.12-slim-bookworm`, pinned by digest; copies `/app` with
    its virtual environment; runs as a fixed non-root user (uid 10001).
- Default command: `uvicorn eki.api.app:app --host 0.0.0.0 --port 8000`, one
  worker process. `HEALTHCHECK` calls `/healthz` with the image's own Python.
- `.dockerignore` keeps `.env`, `.git`, `tests/`, `docs/`, `reports/`,
  `frontend/node_modules` and caches out of the build context. No secret, no
  corpus and no test fixture is in the image.
- The image holds no configuration. Everything comes from environment
  variables, as today.

### 12c: one command to start it

- Two services in `docker-compose.yml` under the Compose profile `app`, so that
  `docker compose up -d` keeps starting only the development infrastructure:
  - `migrate`: runs `eki migrate` once and exits; waits for Postgres to be
    healthy.
  - `app`: starts only after `migrate` succeeded; published on
    `127.0.0.1:8000`; read-only root filesystem with a `tmpfs` at `/tmp`
    (`HOME=/tmp`), all capabilities dropped, `no-new-privileges`; a 30-second
    stop grace period so open interview streams can end.
- `EKI_DATABASE_URL` for both is built from the existing `POSTGRES_*` values
  with host `postgres`; the `.env` value keeps pointing at `localhost` for
  `uv run`.
- The app never migrates by itself: several migrations have side effects an
  operator should see first (README, "Upgrading an existing database").
- Operator commands run in the same image:
  `docker compose --profile app run --rm app eki users add ...`. A corpus is
  mounted read-only at `/corpus` for `eki ingest`.

### 12d: the guide and the proof

- `docs/deploy.md`, written for an operator who has not seen the code:
  1. build and first start, first account, first run owner;
  2. production settings: `EKI_ENV=prod`, the exact HTTPS origin, the token
     registry as a secret, `EKI_TRUSTED_PROXIES`;
  3. putting a reverse proxy in front for TLS, and what interview streaming
     needs from it (no response buffering, long read timeout), with a command
     that shows whether events arrive one by one;
  4. upgrading: back up, `eki migrate --check`, `migrate`, then the app;
  5. backup: one `pg_dump` of the `eki` database. It contains transcripts,
     confidential answers, the audit log and the workflow checkpoints, so a
     backup is as sensitive as the database and must be stored encrypted with
     restricted access;
  6. restore into an empty database, then `eki migrate --check` and `/readyz`;
  7. what is not supported (below).
- A CI job `image`, parallel to the others: builds the image, starts the `app`
  profile, waits for `/readyz`, fetches `/` and checks the workspace page,
  runs `eki models check` in the container, then dumps the database, restores
  it into a second database and checks `/readyz` against the copy.
- README: a "Deploy" pointer and the status table; `docs/flows/index.md`: the
  `/readyz` and `eki migrate --check` rows; `CLAUDE.md`: commands and a short
  Phase 12 section.

## Acceptance criteria

1. `/readyz` returns 200 only when the database is reachable and fully
   migrated, and 503 with reason `database` or `migrations` otherwise, within
   5 seconds, with no connection detail in the body.
2. `/healthz` behaves exactly as before; every existing test passes unchanged.
3. `eki migrate --check` reports pending migrations by exit code and writes
   nothing.
4. `docker compose --profile app up -d` on a fresh machine with a filled `.env`
   ends with `/readyz` returning 200 and the workspace page served.
   `docker compose up -d` without the profile starts what it starts today.
5. The container runs as a non-root user with a read-only root filesystem and
   completes sign-in, an ingest of the mounted synthetic corpus, `eki map` and
   a search without writing outside `/tmp`.
6. `EKI_ENV=prod` with an `http://` origin stops the container at start with
   the existing error, which repeats no setting value.
7. A dump restored into an empty database passes `eki migrate --check` and
   `/readyz`, and holds the same number of runs, turns, entries and audit
   events as the original.
8. The image contains no `.env`, no `tests/`, no corpus and no credential
   (checked by listing its files in CI).
9. pytest (default and db), the quality gate, ruff and mypy pass, and the new
   CI job passes on GitHub. The outcome records anything that was not run.

## Review focus

Conditions the tests above do not reach by themselves, most likely first. Each
gets a test or a stated limit during implementation.

1. **A library writes to the home directory.** LiteLLM and tokenizers cache to
   disk; with a read-only filesystem the first model call could fail. The
   smoke test must make one `eki models check` and one hashing-embedder search
   inside the container.
2. **The database disappears after start.** `/readyz` must turn 503 and the
   process must stay up and recover without a restart.
3. **The proxy buffers the interview stream.** Nothing in the app can detect
   it; the guide gives the check and the proxy settings.
4. **Two app containers at once.** The index worker and sign-in throttling are
   database-coordinated, but interview streams hold session locks and this was
   never tested with two processes. The guide states one replica.
5. **A backup taken while an interview is running.** `pg_dump` is a consistent
   snapshot; the guide says an in-flight answer may need `/retry` after a
   restore, and the restore check covers a database with an open session.

## Decisions needed

| # | Question | Recommendation |
| --- | --- | --- |
| D1 | Take this as Phase 12 with requirement F25, independent of Phase 11? | Yes. |
| D2 | Base images `python:3.12-slim-bookworm` and the `uv` 0.13.7 image, both pinned by digest? They are new pinned artefacts. | Yes. Docker is already in the stack; no Python dependency is added. |
| D3 | Should the app migrate the database when it starts? | No. A separate one-shot `migrate` service, so side effects are a deliberate step. |
| D4 | Terminate TLS inside this project (ship a proxy service)? | No. Document the reverse proxy; operators already have one. |
| D5 | Add the `image` CI job (about three more minutes, in parallel)? | Yes. Without it the image and the restore procedure rot unnoticed. |
| D6 | Publish the image to a registry? | No. Build it locally. Publishing is a distribution decision under the noncommercial license and can follow later. |
| D7 | Include Langfuse in the `app` profile? | No. Tracing stays optional and separately started. |
| D8 | Keep `/readyz` public like `/healthz`? | Yes. It reveals only ready or not, and probes cannot authenticate. |

## Out of scope

Kubernetes, Helm or any cloud-specific setup; more than one app replica; TLS
inside the image; a metrics endpoint, log shipping or alerting; scheduled or
off-site backups (the guide gives the command, not the schedule); deleting a
run or an expert's data (a separate decision); publishing the image.

Implementation approval is required by `CLAUDE.md`'s working agreement:
"Plan one phase at a time, save it to `docs/plans/phase-N.md`, and wait for
human approval before writing implementation code."
