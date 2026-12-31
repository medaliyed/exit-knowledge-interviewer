# Security policy

`eki` stores interview transcripts, including answers an expert marks as
confidential, so reports about how that data could leak are especially welcome.

## Reporting a vulnerability

Report it privately. Do not open a public issue or pull request for a
vulnerability.

1. Open <https://github.com/medaliyed/exit-knowledge-interviewer/security/advisories/new>
   (in the repository: **Security**, then **Report a vulnerability**).
2. Describe what you found, the commit you tested, and the steps to reproduce
   it. A small script or request that shows the problem helps most.
3. Do not put real personal data, real credentials or anyone's real mail or
   tickets in the report. The synthetic corpus in `tests/fixtures/corpus` is
   enough to reproduce most problems.

The report is visible only to you and the maintainer. This is a project
maintained by one person, so there is no guaranteed response time; reports are
read and answered as soon as possible, and you will be credited in the fix
unless you ask not to be.

## Supported versions

Only the current `main` branch is supported. There are no released versions
and fixes are not backported.

## What counts

Examples of problems that matter here:

- Text reaching a model, a trace, a log, the search index or an API response
  before it was redacted.
- A confidential answer appearing anywhere other than its protected storage.
- A reader seeing a draft, a transcript, review history or another run's data,
  or any way around run ownership and reader lists.
- Instructions inside ingested content (tickets, commits, mail) changing what
  the interviewer or its tools do.
- A citation that points at an answer the entry is not allowed to cite.
- Weaknesses in sign-in, sessions, password links or bearer tokens.
- A way to change or delete audit events through the application.

## Known and accepted

- The dependency audit ignores four `orjson` advisories that have no fixed
  release yet. The list and the reason are in `.github/workflows/audit.yml`.
- The audit log is append-only inside the application. A database
  administrator who can alter the schema can still change it.
- Mail exclusion works on folders, metadata and consent. It does not detect
  private text that was filed in a work folder.

A vulnerability in a dependency that does not affect `eki` is best reported to
that project.
