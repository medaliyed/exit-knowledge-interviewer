"""Runbook operations shared by HTTP and CLI, independent of model configuration."""

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from eki import access, maintenance, pool
from eki.audit import AuditDetails, append_event
from eki.auth import Principal, current_principal
from eki.errors import ConflictError, NotFoundError
from eki.followup import gaps, proposals
from eki.ingest.redaction import RedactedText, redact
from eki.interview import store as interviews
from eki.interview.models import PlannedTopic, Turn
from eki.runbook import maintenance as review_metadata
from eki.runbook import reads, review, store
from eki.runbook.faithfulness import Unsupported, check_entry
from eki.runbook.models import (
    SECTION_NAMES,
    Claim,
    EntryStatus,
    InterviewTurnCitation,
    PromptingArtifact,
    RunbookEntry,
    Section,
    SectionName,
)
from eki.runbook.synthesis import build_entry, prompting_artifacts, replace_cited


def validate_sources(conn: psycopg.Connection, session_id: UUID, entry: RunbookEntry) -> None:
    """Every claim must refer to a non-confidential expert turn of the same topic.

    ``session_id`` is the entry's own (home) interview. A follow-up session counts as a
    source only when a proposal explicitly links it to this entry and topic (F22 P5).
    """
    validate_claims(conn, session_id, entry)
    validate_prompting_artifacts(conn, session_id, entry)


def quoted_artifacts(
    conn: psycopg.Connection, run_id: UUID, topic: PlannedTopic
) -> tuple[PromptingArtifact, ...]:
    """What the topic's drafted questions quote, with each artifact's kind from the run."""
    ids = [q.artifact_id for q in topic.questions if q.artifact_id]
    if not ids:
        return ()
    kinds: dict[str, str] = dict(
        conn.execute(
            "SELECT id, kind FROM artifacts WHERE run_id = %s AND id = ANY(%s)", (run_id, ids)
        ).fetchall()
    )
    return prompting_artifacts(topic, kinds)


def validate_prompting_artifacts(
    conn: psycopg.Connection, session_id: UUID, entry: RunbookEntry
) -> None:
    """An entry may list only artifacts its own plan topic's drafted questions quote.

    Synthesis is the only writer of the list, so anything else was forged or carried
    over from another entry. Like a forged citation, it blocks the save.
    """
    if not entry.prompted_by:
        return
    session = interviews.load_session(conn, session_id)
    plan = None if session is None else interviews.load_plan(conn, session.plan_id)
    topic = next((t for t in (plan.topics if plan else ()) if t.topic_id == entry.topic_id), None)
    allowed = set(quoted_artifacts(conn, plan.run_id, topic)) if plan and topic else set()
    if any(artifact not in allowed for artifact in entry.prompted_by):
        raise ValueError("a prompting artifact is not one this entry's plan questions quote")


def validate_claims(conn: psycopg.Connection, home: UUID, entry: RunbookEntry) -> None:
    """Check each citation against the session it cites: home or an explicitly linked one.

    A linked follow-up can only supply the expert's own answers and corrections; its
    edit turns, skips, confidential answers and interviewer turns never qualify.
    """
    wrong_session = "claims must cite this interview or a linked follow-up"
    allowed = {str(home)} | {
        str(s) for s in proposals.linked_sessions(conn, entry.id, entry.topic_id)
    }
    turns: dict[str, dict[int, Turn]] = {}
    corrected: dict[str, set[int]] = {}
    for section in SECTION_NAMES:
        for claim in entry.section(section).claims:
            if not claim.citations:
                raise ValueError("every claim needs a citation")
            for citation in claim.citations:
                if not isinstance(citation, InterviewTurnCitation):
                    raise ValueError(wrong_session)
                try:
                    cited = str(UUID(citation.session_id))
                except ValueError:
                    raise ValueError(wrong_session) from None
                if cited not in allowed:
                    raise ValueError(wrong_session)
                if cited not in turns:
                    turns[cited] = {t.ordinal: t for t in interviews.load_turns(conn, UUID(cited))}
                    corrected[cited] = {
                        int(r[0])
                        for r in conn.execute(
                            "SELECT corrects FROM turns WHERE session_id = %s "
                            "AND corrects IS NOT NULL",
                            (UUID(cited),),
                        ).fetchall()
                    }
                turn = turns[cited].get(citation.turn_index)
                if (
                    turn is None
                    or turn.speaker not in ("expert", "maintainer")
                    or turn.kind == "skip"
                    or turn.confidential
                    or turn.topic_id != entry.topic_id
                ):
                    raise ValueError("citation must refer to a public expert turn of this topic")
                if cited != str(home) and (
                    turn.speaker != "expert" or turn.kind not in ("answer", "correction")
                ):
                    raise ValueError("a linked follow-up citation must be the expert's answer")
                if turn.speaker == "maintainer" and (
                    citation.author_subject != turn.author_subject
                    or citation.author_name != turn.author_name
                ):
                    raise ValueError("maintainer citation attribution does not match its source")
                if citation.turn_index in corrected[cited]:
                    raise ValueError("citation refers to a corrected turn")


def synthesise(
    conn: psycopg.Connection, session_id: UUID, *, overwrite_edits: bool = False
) -> tuple[store.StoredEntry, ...]:
    """Atomically rebuild drafts from the notes. The session lock also serialises reviews.

    Approved and rejected entries are never touched. A draft the expert edited by hand is
    kept as it is, unless ``overwrite_edits`` asks for it to be rebuilt as well.
    """
    with conn.transaction():
        conn.execute("SELECT 1 FROM sessions WHERE id = %s FOR UPDATE", (session_id,))
        session = interviews.load_session(conn, session_id)
        if session is None:
            raise NotFoundError(f"no session {session_id}")
        if session.status != "finished":
            raise ConflictError("the interview must be finished before synthesis")
        plan = interviews.load_plan(conn, session.plan_id)
        if plan is None:
            raise NotFoundError("the session's plan no longer exists")
        notes = interviews.load_notes(conn, session_id)
        opened = interviews.load_open_items(conn, session_id)
        existing = {s.entry.topic_id: s for s in store.list_entries(conn, session_id)}
        for topic in plan.topics:
            # Existing targets go through the F22 proposal/apply path (9c). Never create
            # a second entry for them through either automatic or explicit synthesis.
            if plan.kind == "follow_up" and topic.target_entry_id is not None:
                continue
            previous = existing.get(topic.topic_id)
            if previous is not None and (
                previous.entry.status != EntryStatus.DRAFT
                or (previous.edited and not overwrite_edits)
                # Rebuilding from this session's notes would drop applied follow-up facts.
                or proposals.applied_to(conn, previous.entry.id)
            ):
                continue
            entry = build_entry(
                session_id, topic, notes, opened, quoted_artifacts(conn, plan.run_id, topic)
            )
            validate_sources(conn, session_id, entry)
            if previous is not None:
                entry = entry.model_copy(update={"id": previous.entry.id})
            if previous is not None and previous.entry == entry and not previous.edited:
                continue
            store.save_entry(conn, session_id, entry, edited=False)
        return store.list_entries(conn, session_id)


@dataclass
class RunbookService:
    dsn: str = field(repr=False)
    work_email_domains: frozenset[str] = field(default_factory=frozenset)
    clock: Callable[[], datetime] = lambda: datetime.now(UTC)

    def _connect(self) -> AbstractContextManager[psycopg.Connection]:
        return pool.connection(self.dsn)

    def synthesise(
        self, session_id: UUID, *, overwrite_edits: bool = False
    ) -> tuple[store.StoredEntry, ...]:
        with self._connect() as conn:
            run_id = maintenance_run(conn, session_id)
            maintenance.capture(conn, run_id)
            result = synthesise(conn, session_id, overwrite_edits=overwrite_edits)
            self._backfill_proposals(conn, run_id, session_id)
            return result

    def _backfill_proposals(self, conn: psycopg.Connection, run_id: UUID, session_id: UUID) -> None:
        """Explicit, idempotent proposal creation for a follow-up finished before 9c.

        Capture mode only (the caller checked); finishing already creates them otherwise.
        """
        from eki.followup.sessions import outcome

        with conn.transaction():
            conn.execute("SELECT 1 FROM sessions WHERE id = %s FOR UPDATE", (session_id,))
            session = interviews.load_session(conn, session_id)
            if session is None or session.kind != "follow_up" or session.status != "finished":
                return
            plan = interviews.load_plan(conn, session.plan_id)
            if plan is None:
                return
            outcomes = {
                str(q.gap_id): outcome(conn, session_id, str(q.gap_id))[0]
                for topic in plan.topics
                for q in topic.questions
                if q.gap_id is not None
            }
            created = proposals.ensure(conn, session_id, outcomes, now=self.clock())
            proposals.audit_proposed(conn, run_id, created)

    def list(self, session_id: UUID) -> tuple[store.StoredEntry, ...]:
        with self._connect() as conn:
            if interviews.load_session(conn, session_id) is None:
                raise NotFoundError(f"no session {session_id}")
            return store.list_entries(conn, session_id)

    def get(self, entry_id: UUID) -> store.StoredEntry:
        with self._connect() as conn:
            stored = store.load_entry(conn, str(entry_id))
            if stored is None:
                raise NotFoundError(f"no entry {entry_id}")
            return stored

    def summaries(self, session_id: UUID) -> tuple[reads.EntrySummary, ...]:
        """Ordered review summaries, metadata and evidence from one database snapshot."""
        with self._connect() as conn:
            return reads.summaries(conn, session_id, self.clock())

    def detail(self, entry_id: UUID) -> reads.EntryDetail:
        """One entry's content, review metadata, evidence and history in one snapshot."""
        with self._connect() as conn:
            return reads.detail(conn, entry_id, self.clock())

    def unsupported(self, session_id: UUID) -> dict[str, tuple[Unsupported, ...]]:
        """Per entry of a session, the claims that say more than the turns they cite.

        For the reviewing side only: the comparison reads the interview transcript.
        """
        with self._connect() as conn:
            if interviews.load_session(conn, session_id) is None:
                raise NotFoundError(f"no session {session_id}")
            turns = interviews.load_turns(conn, session_id)
            return {
                stored.entry.id: _check(conn, stored.entry, stored.session_id, turns)
                for stored in store.list_entries(conn, session_id)
            }

    def history(self, entry_id: UUID) -> tuple[store.Decision, ...]:
        with self._connect() as conn:
            if store.load_entry(conn, str(entry_id)) is None:
                raise NotFoundError(f"no entry {entry_id}")
            return store.decisions(conn, str(entry_id))

    def _clean(self, text: str) -> RedactedText:
        return redact(text, work_email_domains=self.work_email_domains).text

    def _change(
        self,
        entry_id: UUID,
        by: str,
        action: store.DecisionAction,
        apply: Callable[[psycopg.Connection, store.StoredEntry, str], RunbookEntry],
        *,
        reason: RedactedText | None = None,
        expected_version: int | None = None,
        expected_maintenance_revision: int | None = None,
        review_by: date | None = None,
    ) -> store.StoredEntry:
        with self._connect() as conn, conn.transaction():
            previous = store.load_entry(conn, str(entry_id))
            if previous is None:
                raise NotFoundError(f"no entry {entry_id}")
            run_id = maintenance_run(conn, previous.session_id)
            expert, maintaining = maintenance.reviewer(conn, run_id, by)
            # Acquire run before session and entry for every maintenance mutation.
            conn.execute("SELECT 1 FROM sessions WHERE id = %s FOR UPDATE", (previous.session_id,))
            previous = store.load_entry(conn, str(entry_id), lock=True)
            if previous is None:
                raise NotFoundError(f"no entry {entry_id}")
            review_metadata.expected(
                conn,
                entry_id,
                previous.version,
                expected_version,
                expected_maintenance_revision,
                required=maintaining,
            )
            if action == "approve":
                review_metadata.deadline(self.clock(), review_by)
            changed = apply(conn, previous, expert)
            validate_sources(conn, previous.session_id, changed)
            result = store.save_entry(
                conn,
                previous.session_id,
                changed,
                rejection_reason=reason,
                edited=True if action in ("edit", "follow_up_apply") else None,
            )
            if action == "approve":
                review_metadata.reviewed(conn, entry_id, self._clean(by), self.clock(), review_by)
                principal = current_principal()
                gaps.resolve_approved_sections(
                    conn,
                    run_id,
                    result,
                    principal.subject if principal is not None else "local-operator",
                    self.clock(),
                )
            store.add_decision(conn, changed.id, action, self._clean(by), self.clock(), reason)
            return result

    def approve(
        self,
        entry_id: UUID,
        by: str,
        *,
        expected_version: int | None = None,
        expected_maintenance_revision: int | None = None,
        review_by: date | None = None,
    ) -> store.StoredEntry:
        return self._change(
            entry_id,
            by,
            "approve",
            expected_version=expected_version,
            expected_maintenance_revision=expected_maintenance_revision,
            review_by=review_by,
            apply=lambda conn, previous, expert: review.approve(
                previous.entry, self._clean(by), expert, self.clock()
            ),
        )

    def reject(
        self,
        entry_id: UUID,
        by: str,
        reason: str,
        *,
        expected_version: int | None = None,
        expected_maintenance_revision: int | None = None,
    ) -> store.StoredEntry:
        clean = self._clean(reason)
        return self._change(
            entry_id,
            by,
            "reject",
            lambda conn, previous, expert: review.reject(previous.entry, clean),
            reason=clean,
            expected_version=expected_version,
            expected_maintenance_revision=expected_maintenance_revision,
        )

    def edit(
        self,
        entry_id: UUID,
        by: str,
        sections: dict[SectionName, review.SectionEdit],
        *,
        expected_version: int | None = None,
        expected_maintenance_revision: int | None = None,
    ) -> store.StoredEntry:
        # Validate and redact before any text is stored, even in the transcript.
        if not sections or any(name not in SECTION_NAMES for name in sections):
            raise ValueError("an edit needs named runbook sections")
        clean = {
            name: review.SectionEdit(
                claims=tuple(self._clean(text) for text in section.claims),
                open_question=None
                if section.open_question is None
                else self._clean(section.open_question),
            )
            for name, section in sections.items()
        }
        if any(not s.claims and s.open_question is None for s in clean.values()):
            raise ValueError("an edit cannot leave a section empty")

        def apply(
            conn: psycopg.Connection, previous: store.StoredEntry, expert: str
        ) -> RunbookEntry:
            text = self._clean(
                "\n".join(
                    f"{name}: "
                    + " ".join(
                        (*s.claims, *(() if s.open_question is None else (s.open_question,)))
                    )
                    for name, s in clean.items()
                )
            )
            ordinal = interviews.add_expert_turn(
                conn, previous.session_id, previous.entry.topic_id, "edit", text
            )
            principal = current_principal()
            mode = conn.execute(
                "SELECT maintenance_started_at FROM ingest_runs WHERE id=%s",
                (maintenance_run(conn, previous.session_id),),
            ).fetchone()
            if mode and mode[0] and principal:
                conn.execute(
                    "UPDATE turns SET speaker='maintainer',author_subject=%s,author_name=%s "
                    "WHERE session_id=%s AND ordinal=%s",
                    (principal.subject, self._clean(principal.name), previous.session_id, ordinal),
                )
            citation = InterviewTurnCitation(
                session_id=str(previous.session_id),
                turn_index=ordinal,
                author_subject=principal.subject if mode and mode[0] and principal else None,
                author_name=self._clean(principal.name) if mode and mode[0] and principal else None,
            )
            replacements = {
                name: Section(
                    claims=tuple(Claim(text=t, citations=(citation,)) for t in section.claims),
                    open_question=section.open_question,
                )
                for name, section in clean.items()
            }
            return review.edit(previous.entry, replacements)

        return self._change(
            entry_id,
            by,
            "edit",
            apply,
            expected_version=expected_version,
            expected_maintenance_revision=expected_maintenance_revision,
        )

    # --- F22 9c: follow-up proposals ---

    def _proposal_view(self, conn: psycopg.Connection, row: dict[str, Any]) -> dict[str, Any]:
        current = store.load_entry(conn, str(row["entry_id"]))
        if current is None:
            raise NotFoundError("proposal not found")
        info = review_metadata.info(conn, row["entry_id"], self.clock())
        patch = proposals.parse_patch(row["patch"])
        # Advisory: the claims of every proposed section, merged, against their own turns.
        preview = proposals.selected(current.entry, patch, {name: "merge" for name in patch})
        turns = interviews.load_turns(conn, current.session_id)
        return proposals.view(row, current, info, _check(conn, preview, current.session_id, turns))

    def proposal(self, proposal_id: UUID) -> dict[str, Any]:
        with self._connect() as conn:
            row = proposals.load(conn, proposal_id)
            if row is None:
                raise NotFoundError("proposal not found")
            return self._proposal_view(conn, row)

    def proposals_for_session(self, session_id: UUID) -> tuple[dict[str, Any], ...]:
        """The private comparison of each proposal a follow-up session produced."""
        with self._connect() as conn:
            if interviews.load_session(conn, session_id) is None:
                raise NotFoundError(f"no session {session_id}")
            rows = proposals.for_session(conn, session_id)
            return tuple(self._proposal_view(conn, row) for row in rows)

    def apply_proposal(
        self,
        proposal_id: UUID,
        by: str,
        sections: Mapping[SectionName, proposals.ApplyMode],
        *,
        expected_revision: int,
        expected_version: int,
        expected_maintenance_revision: int | None = None,
    ) -> tuple[store.StoredEntry, bool]:
        """Apply the chosen sections of a reviewed proposal to its entry, as a new draft.

        Returns the stored entry and whether this was an identical replay. Every check is
        repeated under lock; on any conflict nothing is written and the proposal is kept.
        """
        if not sections or any(
            name not in SECTION_NAMES or mode not in ("merge", "replace")
            for name, mode in sections.items()
        ):
            raise ValueError("choose at least one proposed section, each to merge or replace")
        fingerprint = proposals.fingerprint(sections, expected_revision, expected_version)
        with self._connect() as conn, conn.transaction():
            row = proposals.load(conn, proposal_id)
            if row is None:
                raise NotFoundError("proposal not found")
            maintenance.reviewer(conn, maintenance_run(conn, row["session_id"]), by)
            # Applied is terminal, so this unlocked read cannot see it change back.
            if row["status"] == "applied":
                if row["applied_fingerprint"] != fingerprint:
                    raise ConflictError("proposal already applied")
                stored = store.load_entry(conn, str(row["entry_id"]))
                if stored is None:
                    raise NotFoundError("proposal not found")
                return stored, True

        def apply(
            conn: psycopg.Connection, previous: store.StoredEntry, expert: str
        ) -> RunbookEntry:
            locked = proposals.load(conn, proposal_id, lock=True)
            if locked is None or str(locked["entry_id"]) != previous.entry.id:
                raise NotFoundError("proposal not found")
            if locked["status"] != "pending":
                raise ConflictError("proposal already applied")
            if locked["revision"] != expected_revision:
                raise ConflictError("proposal changed; refresh the comparison")
            if (
                previous.version != locked["base_version"]
                or previous.entry.status == EntryStatus.REJECTED
            ):
                raise ConflictError("target changed; refresh the proposal")
            patch = proposals.parse_patch(locked["patch"])
            if not set(sections) <= set(patch):
                raise ValueError("a selected section is not part of this proposal")
            principal = current_principal()
            conn.execute(
                "UPDATE follow_up_proposals SET status='applied', applied_version=%s, "
                "applied_sections=%s, applied_fingerprint=%s, applied_at=%s, "
                "applied_by_subject=%s, revision=revision+1 WHERE id=%s",
                (
                    previous.version + 1,
                    Jsonb(dict(sections)),
                    fingerprint,
                    self.clock(),
                    None if principal is None else principal.subject,
                    proposal_id,
                ),
            )
            # Seeds of sections the reviewer did not apply go back to triage.
            applied = {UUID(g) for name in sections for g in patch[name].gap_ids}
            released = [g for g in locked["gap_ids"] if g not in applied]
            if released:
                conn.execute(
                    "UPDATE follow_up_gaps SET status='pending', plan_id=NULL, "
                    "revision=revision+1 WHERE (id = ANY(%s) OR group_id = ANY(%s)) "
                    "AND status='awaiting_review'",
                    (released, released),
                )
            return proposals.selected(previous.entry, patch, sections)

        stored = self._change(
            UUID(str(row["entry_id"])),
            by,
            "follow_up_apply",
            apply,
            expected_version=expected_version,
            expected_maintenance_revision=expected_maintenance_revision,
        )
        return stored, False

    def refresh_proposal(
        self, proposal_id: UUID, by: str, *, expected_revision: int, expected_version: int
    ) -> dict[str, Any]:
        """Rebase a pending proposal on the entry's current version, after the owner saw it.

        Claims are never recomputed and human edits are never merged automatically.
        """
        with self._connect() as conn, conn.transaction():
            row = proposals.load(conn, proposal_id)
            if row is None:
                raise NotFoundError("proposal not found")
            entry_id = str(row["entry_id"])
            stored = store.load_entry(conn, entry_id)
            if stored is None:
                raise NotFoundError("proposal not found")
            maintenance.reviewer(conn, maintenance_run(conn, stored.session_id), by)
            conn.execute("SELECT 1 FROM sessions WHERE id = %s FOR UPDATE", (stored.session_id,))
            stored = store.load_entry(conn, entry_id, lock=True)
            row = proposals.load(conn, proposal_id, lock=True)
            if stored is None or row is None:
                raise NotFoundError("proposal not found")
            if row["status"] != "pending":
                raise ConflictError("proposal already applied")
            if row["revision"] != expected_revision or stored.version != expected_version:
                raise ConflictError("proposal or entry changed; refresh the comparison")
            if stored.entry.status == EntryStatus.REJECTED:
                raise ConflictError("edit the rejected entry to reopen it before refreshing")
            conn.execute(
                "UPDATE follow_up_proposals SET base_version=%s, revision=revision+1 WHERE id=%s",
                (stored.version, proposal_id),
            )
            append_event(
                conn,
                "review",
                "completed",
                AuditDetails(
                    operation="follow_up_refreshed", target_id=proposal_id, version=stored.version
                ),
                run_id=maintenance_run(conn, stored.session_id),
            )
        return self.proposal(proposal_id)

    def metadata(self, entry_id: UUID) -> dict[str, Any]:
        with self._connect() as conn:
            return review_metadata.info(conn, entry_id, self.clock())

    def reader_view(self, entry_id: UUID, principal: Principal) -> dict[str, Any]:
        """An approved entry as a reader sees it: content, version and review metadata.

        Raises ``NotFoundError`` unless the entry is approved and the principal may read it.
        """
        with self._connect() as conn, reads.snapshot(conn):
            stored = access.approved_entry(conn, entry_id, principal)
            return {
                **stored.entry.model_dump(mode="json"),
                "version": stored.version,
                **review_metadata.info(conn, entry_id, self.clock()),
            }

    def review(
        self,
        entry_id: UUID,
        by: str,
        *,
        expected_version: int,
        expected_maintenance_revision: int,
        review_by: date | None = None,
    ) -> store.StoredEntry:
        with self._connect() as conn, conn.transaction():
            entry = store.load_entry(conn, str(entry_id))
            if entry is None:
                raise NotFoundError("entry not found")
            maintenance.reviewer(conn, maintenance_run(conn, entry.session_id), by)
            conn.execute("SELECT 1 FROM sessions WHERE id=%s FOR UPDATE", (entry.session_id,))
            entry = store.load_entry(conn, str(entry_id), lock=True)
            if entry is None or entry.entry.status != EntryStatus.APPROVED:
                raise ConflictError("only approved entries can be reviewed unchanged")
            review_metadata.expected(
                conn,
                entry_id,
                entry.version,
                expected_version,
                expected_maintenance_revision,
                required=True,
            )
            if entry.entry.missing_sections():
                raise ValueError("entry has missing sections")
            validate_sources(conn, entry.session_id, entry.entry)
            review_metadata.reviewed(conn, entry_id, self._clean(by), self.clock(), review_by)
            store.add_decision(conn, str(entry_id), "review", self._clean(by), self.clock())
            return entry

    def withdraw(
        self,
        entry_id: UUID,
        by: str,
        reason: str,
        *,
        expected_version: int,
        expected_maintenance_revision: int,
    ) -> store.StoredEntry:
        if not reason.strip() or len(reason) > 2000:
            raise ValueError("withdrawal needs a reason")

        def apply(
            conn: psycopg.Connection, previous: store.StoredEntry, expert: str
        ) -> RunbookEntry:
            if previous.entry.status != EntryStatus.APPROVED:
                raise ConflictError("only an approved entry can be withdrawn")
            return previous.entry.model_copy(
                update={"status": EntryStatus.DRAFT, "approved_by": None, "approved_at": None}
            )

        return self._change(
            entry_id,
            by,
            "withdraw",
            apply,
            reason=self._clean(reason),
            expected_version=expected_version,
            expected_maintenance_revision=expected_maintenance_revision,
        )


def correct_entries(
    conn: psycopg.Connection,
    session_id: UUID,
    corrected_turn: int,
    correction_turn: int,
    text: RedactedText,
    by: RedactedText,
    at: datetime,
) -> None:
    """Update cited text and reopen approval atomically with the transcript correction.

    The caller holds the corrected session's row lock. Affected entries are this session's
    own and those a follow-up proposal links it to (P6); each is locked and re-read, then
    pending proposals are locked, before any write, and audit comes last. Each entry is
    saved under its own home session. Claims with unrelated sources stay as reviewed.
    """
    targets = sorted(
        {s.entry.id for s in store.list_entries(conn, session_id)}
        | set(proposals.linked_entries(conn, session_id))
    )
    locked = [e for e in (store.load_entry(conn, t, lock=True) for t in targets) if e]
    pending = proposals.lock_pending(conn, session_id)
    reopened: list[str] = []
    for previous in locked:
        changed: dict[SectionName, Section] = {}
        for name in SECTION_NAMES:
            section = replace_cited(
                name,
                previous.entry.section(name),
                session_id,
                corrected_turn,
                correction_turn,
                text,
            )
            if section is not None:
                changed[name] = section
        if changed:
            entry = review.edit(previous.entry, changed)
            validate_sources(conn, previous.session_id, entry)
            store.save_entry(conn, previous.session_id, entry)
            reopened.append(entry.id)
    rewritten = proposals.correct(pending, session_id, corrected_turn, correction_turn, text)
    for proposal_id, patch in rewritten:
        conn.execute(
            "UPDATE follow_up_proposals SET patch=%s, revision=revision+1 WHERE id=%s",
            (Jsonb(patch), proposal_id),
        )
    for entry_id in reopened:
        store.add_decision(conn, entry_id, "correction", by, at)
    if rewritten:
        run_id = maintenance_run(conn, session_id)
        for proposal_id, _ in rewritten:
            append_event(
                conn,
                "review",
                "completed",
                AuditDetails(operation="correction", target_id=proposal_id),
                run_id=run_id,
            )


def _check(
    conn: psycopg.Connection, entry: RunbookEntry, home: UUID, turns: tuple[Turn, ...]
) -> tuple[Unsupported, ...]:
    """Faithfulness against the home transcript and each explicitly linked follow-up."""
    linked = {
        str(s): interviews.load_turns(conn, s)
        for s in proposals.linked_sessions(conn, entry.id, entry.topic_id)
    }
    return check_entry(entry, turns, session_id=str(home), linked=linked)


def maintenance_run(conn: psycopg.Connection, session_id: UUID) -> UUID:
    run_id = access.resource_run(conn, "sessions", session_id)
    if run_id is None:
        raise NotFoundError("session not found")
    return run_id
