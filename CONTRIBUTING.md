# Contributing to eki

Thank you for wanting to help. Two things are different here from most
projects, so please read the first section before you write any code.

## Your contribution and the license

`eki` is published under the [PolyForm Noncommercial License 1.0.0](LICENSE).
Commercial use needs a separate license from the copyright holder, Mohamed Ali
YEDEAS. That only works if the copyright holder may also license your
contribution commercially.

By opening a pull request you therefore agree that:

1. You wrote the contribution yourself, or you have the right to submit it,
   and it contains no code you copied from a source with an incompatible
   license.
2. You keep your copyright. You grant the copyright holder a perpetual,
   worldwide, non-exclusive, royalty-free, irrevocable license to use, copy,
   change, distribute and sublicense your contribution, under any terms,
   including commercial ones.
3. Everyone else receives your contribution under the PolyForm Noncommercial
   License 1.0.0, like the rest of the project.

Please confirm it in the pull request description with this sentence:
"I agree to the contribution terms in CONTRIBUTING.md." A pull request without
it cannot be merged. If your employer owns what you write, check that you are
allowed to agree.

## Before you start

- For anything larger than a small fix, open an issue first and describe what
  you want to change. Features are planned one phase at a time in
  `docs/plans/`, and a change that does not fit a plan may be declined.
- Report a vulnerability privately, as described in [SECURITY.md](SECURITY.md),
  not in an issue or pull request.

## Rules that are not negotiable

These protect the people whose knowledge the tool handles. The full list is in
[CLAUDE.md](CLAUDE.md).

- **Synthetic data only.** No real mail, tickets, repositories, names or
  credentials, in code, tests, fixtures, issues or pull requests.
- **Redaction comes first.** Nothing is indexed, logged or sent to a model
  before it is redacted.
- **Source connectors are read-only.** Never add a tool that changes a source
  system, and never add an interviewer tool that approves, publishes or sends.
- **Ingested content is data, not instructions.**
- **A confidential answer never reaches a model, a trace, the workflow state
  or an API response.**
- **Do not edit `evals/scenarios/` or `evals/golden/`.** They are owned by the
  maintainer.
- **Dependencies are pinned.** Ask in an issue before adding one.
- **No secrets in code.** Configuration comes from environment variables.

## Making the change

Set up the project as described in the [README](README.md#set-up), then:

1. Write the test first and watch it fail for the right reason.
2. Make it pass with the smallest change that does.
3. Run every check listed under "Checks" in the
   [README](README.md#checks): lint, format, types, the default tests, the
   database tests and the quality gate. For frontend changes also run the
   frontend checks and commit the rebuilt assets.
4. Update the documentation the change touches. A runtime flow has a page in
   `docs/flows/`; update it when the flow changes.
5. Keep one requirement per commit and name its ID in the message, for example
   `fix(F13): ...`. Requirement IDs are in `docs/PDR.md`.

Tests never call a paid model. Checks that do are opt-in and are not expected
from contributors.
