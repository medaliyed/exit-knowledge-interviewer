# Link each entry to the artifacts that prompted it (F9)

**Status:** requested by the owner on 2026-12-31 ("do the artifact citations")
and implemented the same day. The owner asked for the work without reviewing
this plan first, so the decisions below were taken by the implementer and are
listed for review. The outcome at the end records what shipped.

## Problem

A runbook entry cites interview turns only. The plan question that started the
interview quotes a ticket, commit, pull request, wiki page or email (F6), but
the entry keeps no link to it. A successor reading "restart the replicas first"
cannot find the ticket the question was about.

`ArtifactCitation` exists in `eki.runbook.models` and export and the browser
can render one, but nothing produces it.

## Why not a citation on each claim

A claim's citation says "this is the evidence for the claim". The evidence is
the expert's answer. The artifact prompted the question; it does not support
what the expert then said, and often contradicts or lacks it (that is why it
was a gap).

The code depends on that meaning:

- `validate_claims` (`eki.runbook.service`) refuses any citation that is not a
  public expert turn of the entry's topic. This is the forged-citation defence.
- `eki.runbook.faithfulness` skips a claim entirely when it carries an artifact
  citation, so adding one would switch the wording check off for that claim.
- Corrections, follow-up proposals, search results and Q&A evidence all resolve
  citations by session and turn.

So claim citations stay exactly as they are.

## Design

Each entry gains `prompted_by`: an ordered list of `{artifact_id, kind}`.

- **Which artifacts.** The artifacts quoted by the drafted questions of the
  entry's plan topic, in question order, without duplicates. Not every artifact
  of the topic: a topic can hold dozens, and only the quoted ones prompted a
  question. A topic the expert added has no drafted question and no list.
- **What is stored.** The artifact's ID and kind (`ticket`, `commit`,
  `pull_request`, `document`, `email`). No title, no quote, no body. Readers of
  an approved entry see approved knowledge; they have no access to source
  artifacts, and this must not become a side door to source text.
- **Who sees it.** Everyone who can read the entry. The expert sees the list in
  review before approving, so it is approved together with the entry.
- **Where it is set.** Synthesis, from the plan, with the kind read from the
  run's artifacts. Editing, correcting, approving and applying a follow-up
  proposal keep the list unchanged; none of them accepts it as input.
- **Validation at every save.** Each listed artifact must be one a drafted
  question of this entry's plan topic quotes, with the kind stored for it in
  the run. Anything else is refused, like a forged citation.
- **Existing entries.** No backfill. Changing approved content without
  re-approval would break "nothing is published without approval". An existing
  entry gets its list when it is next rebuilt by synthesis (drafts only).
- **No migration.** Entry content is a JSON document; an absent list reads as
  empty.

Shown as "Prompted by": in `eki review`, in the browser entry view, in the
entry API (`prompted_by` on every entry response) and as a section of the
Markdown export. Search hits and Q&A evidence are unchanged.

## Decisions taken, for the owner to confirm

| # | Decision | Alternative |
| --- | --- | --- |
| D1 | Entry-level "Prompted by", not per-claim citations | Per-claim `ArtifactCitation`; rejected above |
| D2 | Only artifacts quoted by the topic's drafted questions | All artifacts of the topic |
| D3 | ID and kind only; no title or quote | Include the quote for owners only |
| D4 | Visible to readers of the approved entry | Owner/admin only |
| D5 | No backfill of existing entries | A migration that fills approved entries |

## Acceptance criteria

1. A synthesised entry lists the artifacts its topic's drafted questions quote,
   in order, once each, with their kinds; an expert-added topic lists none.
2. The list survives editing, correction, approval and re-approval unchanged.
3. Saving an entry that lists an artifact its questions do not quote, or a
   wrong kind, is refused.
4. Claim citation rules, faithfulness, search and Q&A behave as before; existing
   tests pass unchanged.
5. Owner and reader entry responses, `eki review` and the Markdown export show
   the list; export escapes it like other untrusted text.
6. A stored entry without the field loads with an empty list.
7. pytest (default and db), the quality gate, ruff, mypy and the frontend
   checks pass.

## Outcome — 2026-12-31

Shipped as designed, test first, with no migration and no new dependency.

- `PromptingArtifact` and `RunbookEntry.prompted_by` (`eki.runbook.models`);
  the pure rule `prompting_artifacts` (`eki.runbook.synthesis`); the kind lookup
  and the forgery check `validate_prompting_artifacts`, called from the same
  place as the claim evidence check on every save (`eki.runbook.service`).
- Shown in `eki review`, the browser entry view, entry responses and the
  Markdown export.

| # | Result | Evidence (`tests/test_prompting_artifacts.py` unless noted) |
| --- | --- | --- |
| 1 | Met | order, once-each and expert-added cases; `test_synthesis_lists_the_artifact_each_topics_question_quotes` |
| 2 | Met | `test_the_list_survives_approval_edit_and_correction` |
| 3 | Met | another topic's artifact, a wrong kind and an unknown artifact each block approval and edit |
| 4 | Met | the default and database suites pass with no existing test changed |
| 5 | Met | owner and reader responses, the reader's Markdown download, the terminal review line, and the browser test `an entry names the artifacts that prompted its interview` |
| 6 | Met | `test_an_entry_without_the_field_loads_with_an_empty_list`; an approved entry stored without it is not backfilled |
| 7 | Met | 588 default tests and 423 database tests passed; quality gate 78 tests, 0 failures; ruff and mypy clean; frontend 20 unit tests and 61 browser tests passed, with the bundled assets rebuilt |

Applying a follow-up proposal was first left without a test of its own; it now
has one (`test_applying_a_follow_up_proposal_keeps_the_list`): the list survives
the apply and the re-approval, although the follow-up plan quotes no artifact.
No run against a real model; the artifacts come from the plan, not from a
model, so none is needed for this feature.

