"""F13: per-run model usage totals, read from the audit history."""

import json
from uuid import UUID, uuid4

import psycopg
import pytest

from eki.audit import AuditDetails, Phase, append_event, model_usage
from eki.cli import main
from eki.config import get_settings
from eki.errors import NotFoundError
from tests.conftest import Scratch
from tests.interview_support import seed_run

pytestmark = pytest.mark.db

CHAT = "groq/openai/gpt-oss-120b"
EMBEDDER = "litellm:example/embed:256"


def call(
    conn: psycopg.Connection,
    run: UUID,
    operation: str,
    model: str,
    *phases: Phase,
    tokens: tuple[int, int] | None = None,
    count: int | None = None,
) -> None:
    """One model call: its events in order, with usage on the completed one."""
    call_id = uuid4()
    for phase in phases:
        used = tokens if phase == "completed" and tokens else (None, None)
        details = AuditDetails.model_validate(
            {
                "operation": operation,
                "model_name": model,
                "count": count,
                "input_tokens": used[0],
                "output_tokens": used[1],
            }
        )
        append_event(conn, "model", phase, details, run_id=run, call_id=call_id)


def recorded(conn: psycopg.Connection) -> tuple[UUID, UUID]:
    run, other = seed_run(conn), uuid4()
    call(conn, run, "draft", CHAT, "started", "completed", tokens=(100, 20))
    call(conn, run, "draft", CHAT, "started", "completed", tokens=(50, 10))
    call(conn, run, "draft", CHAT, "started", "failed")
    call(conn, run, "interview", CHAT, "started", "completed", tokens=(10, 5))
    call(conn, run, "interview", CHAT, "started")  # interrupted: no result was recorded
    call(conn, run, "embedding", EMBEDDER, "started", "completed", count=7)
    append_event(conn, "tool", "completed", AuditDetails(operation="get_artifact"), run_id=run)
    call(conn, other, "draft", CHAT, "started", "completed", tokens=(999, 999))
    return run, other


def test_usage_totals_each_operation_and_model_of_one_run(conn: psycopg.Connection) -> None:
    run, _ = recorded(conn)
    assert model_usage(conn, run) == {
        "run_id": str(run),
        "rows": [
            {
                "operation": "draft",
                "model_name": CHAT,
                "calls": 3,
                "completed": 2,
                "failed": 1,
                "unfinished": 0,
                "input_tokens": 150,
                "output_tokens": 30,
                "items": 0,
            },
            {
                "operation": "embedding",
                "model_name": EMBEDDER,
                "calls": 1,
                "completed": 1,
                "failed": 0,
                "unfinished": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "items": 7,
            },
            {
                "operation": "interview",
                "model_name": CHAT,
                "calls": 2,
                "completed": 1,
                "failed": 0,
                "unfinished": 1,
                "input_tokens": 10,
                "output_tokens": 5,
                "items": 0,
            },
        ],
        "total": {
            "calls": 6,
            "completed": 4,
            "failed": 1,
            "unfinished": 1,
            "input_tokens": 160,
            "output_tokens": 35,
        },
    }


def test_a_run_without_model_calls_has_zero_totals(conn: psycopg.Connection) -> None:
    run = seed_run(conn)
    usage = model_usage(conn, run)
    assert usage["rows"] == [] and usage["total"]["calls"] == 0


def test_usage_survives_run_deletion_but_an_unknown_run_is_refused(
    conn: psycopg.Connection,
) -> None:
    run, _ = recorded(conn)
    conn.execute("DELETE FROM ingest_runs WHERE id = %s", (run,))
    assert model_usage(conn, run)["total"]["calls"] == 6
    with pytest.raises(NotFoundError, match="run not found"):
        model_usage(conn, uuid4())


def test_the_command_prints_a_table_or_json(
    scratch: Scratch, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with scratch.connect() as conn:
        run, _ = recorded(conn)
        expected = model_usage(conn, run)
    monkeypatch.setenv("EKI_DATABASE_URL", scratch.dsn)
    get_settings.cache_clear()
    try:
        assert main(["usage", "--run", str(run), "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == expected
        assert main(["usage", "--run", str(run)]) == 0
        lines = capsys.readouterr().out.splitlines()
        assert main(["usage", "--run", str(uuid4())]) == 1
        refused = capsys.readouterr()
    finally:
        get_settings.cache_clear()
    assert lines[0] == f"Model usage for run {run}"
    draft = next(line.split() for line in lines if line.startswith("draft"))
    assert draft == ["draft", CHAT, "3", "1", "0", "150", "30", "-"]
    embedding = next(line.split() for line in lines if line.startswith("embedding"))
    assert embedding == ["embedding", EMBEDDER, "1", "0", "0", "-", "-", "7"]
    total = next(line.split() for line in lines if line.startswith("total"))
    assert total == ["total", "6", "1", "1", "160", "35"]
    assert any("unfinished" in line and "may still have billed" in line for line in lines)
    assert refused.out == "" and refused.err.strip() == "eki: run not found"
