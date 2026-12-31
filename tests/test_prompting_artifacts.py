"""F9: an entry lists the artifacts whose plan questions prompted its interview."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

import pytest
from psycopg.types.json import Jsonb
from pydantic import ValidationError

from eki.interview import store as interviews
from eki.interview.models import PlannedTopic, Question
from eki.runbook import store
from eki.runbook.export import render_markdown
from eki.runbook.models import (
    Claim,
    InterviewTurnCitation,
    PromptingArtifact,
    RunbookEntry,
    Section,
)
from eki.runbook.review import SectionEdit
from eki.runbook.service import RunbookService
from eki.runbook.synthesis import prompting_artifacts
from tests.conftest import Scratch
from tests.interview_support import make_service, say
from tests.test_workflow_synthesis import finished

EXPERT = "Nadia Ferrand"
TICKET = PromptingArtifact(artifact_id="TCK-0001", kind="ticket")


def topic(*questions: Question) -> PlannedTopic:
    return PlannedTopic(
        topic_id="procedure:billing",
        label="Billing",
        kind="procedure",
        system="billing",
        origin="ranked",
        score=90.0,
        reason="",
        artifact_ids=("TCK-0001", "abc123", "TCK-0009"),
        questions=questions,
    )


def drafted(artifact_id: str) -> Question:
    return Question(text="Why?", origin="drafted", artifact_id=artifact_id, quote="a quote")


def test_prompting_artifacts_follow_question_order_once_each() -> None:
    planned = topic(
        drafted("abc123"),
        Question(text="Anything else?", origin="expert"),
        drafted("TCK-0001"),
        drafted("abc123"),
    )
    kinds = {"abc123": "commit", "TCK-0001": "ticket", "TCK-0009": "ticket"}
    assert prompting_artifacts(planned, kinds) == (
        PromptingArtifact(artifact_id="abc123", kind="commit"),
        TICKET,
    )


def test_a_topic_the_expert_added_has_no_prompting_artifact() -> None:
    assert prompting_artifacts(topic(Question(text="Tell me.", origin="expert")), {}) == ()


def test_an_artifact_the_run_no_longer_holds_is_left_out() -> None:
    assert prompting_artifacts(
        topic(drafted("gone"), drafted("TCK-0001")), {"TCK-0001": "ticket"}
    ) == (TICKET,)


def entry(**extra: Any) -> RunbookEntry:
    cited = (InterviewTurnCitation(session_id=str(uuid4()), turn_index=2),)
    sections = {
        name: Section(claims=(Claim(text=f"{name} claim.", citations=cited),))
        for name in (
            "trigger",
            "diagnosis",
            "steps",
            "rollback",
            "contacts",
            "pitfalls",
            "rationale",
        )
    }
    return RunbookEntry.model_validate(
        {
            "id": str(uuid4()),
            "topic_id": "procedure:billing",
            "title": "Billing",
            **sections,
            **extra,
        }
    )


def test_an_entry_without_the_field_loads_with_an_empty_list() -> None:
    assert entry().prompted_by == ()
    stored = entry().model_dump(mode="json")
    del stored["prompted_by"]
    assert RunbookEntry.model_validate(stored).prompted_by == ()


@pytest.mark.parametrize(
    "bad",
    [
        [{"artifact_id": "TCK-0001", "kind": "ticket"}] * 2,
        [{"artifact_id": "TCK-0001", "kind": "spreadsheet"}],
        [{"artifact_id": " ", "kind": "ticket"}],
        [{"artifact_id": "TCK-0001", "kind": "ticket", "quote": "source text"}],
        [{"artifact_id": "TCK-0001", "kind": "ticket", "title": "source text"}],
    ],
    ids=["duplicate", "unknown kind", "blank id", "quote", "title"],
)
def test_the_list_holds_unique_ids_and_kinds_and_no_source_text(bad: list[dict[str, str]]) -> None:
    with pytest.raises(ValidationError):
        entry(prompted_by=bad)


def approved(**extra: Any) -> RunbookEntry:
    return entry(
        status="approved",
        approved_by=EXPERT,
        approved_at=datetime(2026, 12, 1, tzinfo=UTC),
        **extra,
    )


def test_export_lists_prompting_artifacts_before_the_sections() -> None:
    listed = approved(
        prompted_by=[
            {"artifact_id": "TCK-0001", "kind": "ticket"},
            {"artifact_id": "9f2c1ab", "kind": "commit"},
            {"artifact_id": "PR-12", "kind": "pull_request"},
        ]
    )
    text = render_markdown(listed, version=1)
    listing = "- Ticket TCK\\-0001\n- Commit 9f2c1ab\n- Pull request PR\\-12"
    assert f"## Prompted by\n\n{listing}\n\n## Trigger" in text


def test_export_without_prompting_artifacts_has_no_such_section() -> None:
    assert "Prompted by" not in render_markdown(approved(), version=1)


def test_export_escapes_an_artifact_id_like_other_untrusted_text() -> None:
    hostile = approved(
        prompted_by=[{"artifact_id": "<img src=x>[x](javascript:1)", "kind": "email"}]
    )
    text = render_markdown(hostile, version=1)
    assert "<img" not in text and "[x](" not in text
    assert "- Email &lt;img src=x&gt;" in text


db = [pytest.mark.db, pytest.mark.anyio]


@pytest.mark.db
@pytest.mark.anyio
async def test_synthesis_lists_the_artifact_each_topics_question_quotes(scratch: Scratch) -> None:
    session = await finished(scratch)
    service = RunbookService(scratch.dsn)
    entries = service.list(session)
    with scratch.connect() as conn:
        plan = interviews.load_plan(conn, interviews.load_session(conn, session).plan_id)  # type: ignore[union-attr]
    assert plan is not None
    quoted = {t.topic_id: t.questions[0].artifact_id for t in plan.topics}
    assert len(set(quoted.values())) == 3
    for stored in entries:
        assert stored.entry.prompted_by == (
            PromptingArtifact(artifact_id=quoted[stored.entry.topic_id], kind="ticket"),
        )
    assert [e.entry for e in service.synthesise(session)] == [e.entry for e in entries]


@pytest.mark.db
@pytest.mark.anyio
async def test_the_list_survives_approval_edit_and_correction(scratch: Scratch) -> None:
    session = await finished(scratch)
    service = RunbookService(scratch.dsn)
    first = service.list(session)[0]
    entry_id = UUID(first.entry.id)
    expected = first.entry.prompted_by
    assert expected
    assert service.approve(entry_id, EXPERT).entry.prompted_by == expected
    edited = service.edit(entry_id, EXPERT, {"steps": SectionEdit(claims=("Restart twice.",))})
    assert edited.entry.prompted_by == expected
    service.approve(entry_id, EXPERT)
    await say(
        make_service(scratch.dsn), session, "Corrected trigger.", action="correct", corrects=2
    )
    corrected = service.get(entry_id)
    assert corrected.entry.status == "draft" and corrected.entry.prompted_by == expected
    assert service.approve(entry_id, EXPERT).entry.prompted_by == expected


@pytest.mark.db
@pytest.mark.anyio
@pytest.mark.parametrize(
    "forged",
    [
        {"artifact_id": "TCK-0002", "kind": "ticket"},
        {"artifact_id": "TCK-0001", "kind": "commit"},
        {"artifact_id": "NOT-IN-THE-RUN", "kind": "ticket"},
    ],
    ids=["another topic's artifact", "wrong kind", "unknown artifact"],
)
async def test_a_forged_prompting_artifact_blocks_approval_and_edit(
    scratch: Scratch, forged: dict[str, str]
) -> None:
    session = await finished(scratch)
    service = RunbookService(scratch.dsn)
    target = next(
        e for e in service.list(session) if e.entry.prompted_by[0].artifact_id == "TCK-0001"
    )
    with scratch.connect() as conn:
        store.save_entry(conn, session, target.entry.model_copy(update={"prompted_by": [forged]}))
    entry_id = UUID(target.entry.id)
    with pytest.raises(ValueError, match="prompting artifact"):
        service.approve(entry_id, EXPERT)
    with pytest.raises(ValueError, match="prompting artifact"):
        service.edit(entry_id, EXPERT, {"steps": SectionEdit(claims=("Restart twice.",))})


@pytest.mark.db
@pytest.mark.anyio
async def test_an_approved_entry_stored_before_the_field_is_not_backfilled(
    scratch: Scratch,
) -> None:
    session = await finished(scratch)
    service = RunbookService(scratch.dsn)
    first = service.list(session)[0]
    entry_id = UUID(first.entry.id)
    service.approve(entry_id, EXPERT)
    with scratch.connect() as conn:
        content = conn.execute(
            "SELECT content FROM runbook_entries WHERE id=%s", (entry_id,)
        ).fetchone()[0]  # type: ignore[index]
        assert content.pop("prompted_by")
        conn.execute(
            "UPDATE runbook_entries SET content=%s WHERE id=%s", (Jsonb(content), entry_id)
        )
    before = service.get(entry_id)
    assert before.entry.prompted_by == () and before.entry.status == "approved"
    service.synthesise(session)
    assert service.get(entry_id) == before


def test_review_in_the_terminal_shows_the_list_under_the_title(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from eki.cli.review import _show_entry

    listed = entry(
        prompted_by=[
            {"artifact_id": "TCK-0001", "kind": "ticket"},
            {"artifact_id": "PR-12", "kind": "pull_request"},
        ]
    )
    _show_entry(store.StoredEntry(listed, uuid4(), 1, None))
    lines = capsys.readouterr().out.splitlines()
    assert lines[2] == "  Prompted by: ticket TCK-0001; pull request PR-12"
    _show_entry(store.StoredEntry(entry(), uuid4(), 1, None))
    assert "Prompted by" not in capsys.readouterr().out


@pytest.mark.db
@pytest.mark.anyio
async def test_owner_and_reader_responses_carry_ids_and_kinds_only(scratch: Scratch) -> None:
    from fastapi.testclient import TestClient

    from eki.access import set_owner, set_readers
    from eki.api.app import create_app
    from tests.test_api_access import ADMIN, OWNER, authenticator, headers

    session = await finished(scratch)
    books = RunbookService(scratch.dsn)
    first = books.list(session)[0]
    books.approve(UUID(first.entry.id), OWNER.name)
    with scratch.connect() as conn:
        run_id = interviews.load_session(conn, session).run_id  # type: ignore[union-attr]
        set_owner(conn, run_id, OWNER.subject, ADMIN)
        set_readers(conn, run_id, ["reader"], OWNER)
    client = TestClient(create_app(runbook_service=books, authenticator=authenticator()))
    expected = [a.model_dump() for a in first.entry.prompted_by]
    assert expected and set(expected[0]) == {"artifact_id", "kind"}
    for subject in ("owner", "reader"):
        body = client.get(f"/entries/{first.entry.id}", headers=headers(subject)).json()
        assert body["prompted_by"] == expected, subject
    document = client.get(f"/entries/{first.entry.id}/markdown", headers=headers("reader")).text
    assert "## Prompted by" in document and "Ticket TCK" in document


@pytest.mark.db
@pytest.mark.anyio
async def test_applying_a_follow_up_proposal_keeps_the_list(scratch: Scratch) -> None:
    """The follow-up plan quotes no artifact; the entry still answers to its first plan."""
    from eki.auth import acting_as
    from eki.followup import proposals
    from tests.followup_support import answered_follow_up
    from tests.interview_support import TOPIC_IDS
    from tests.search_support import OWNER

    done = await answered_follow_up(scratch)
    books = RunbookService(scratch.dsn)
    before = books.get(done.world.billing)
    assert before.entry.prompted_by, "the first plan's questions quote an artifact"
    with acting_as(OWNER):
        applied, _ = books.apply_proposal(
            proposals.proposal_id(done.session_id, TOPIC_IDS[0]),
            OWNER.name,
            {"rollback": "merge"},
            expected_revision=1,
            expected_version=before.version,
        )
        assert applied.entry.status == "draft"
        assert applied.entry.prompted_by == before.entry.prompted_by
        approved = books.approve(done.world.billing, OWNER.name)
    assert approved.entry.status == "approved"
    assert approved.entry.prompted_by == before.entry.prompted_by
