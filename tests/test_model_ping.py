"""F23: ``eki models check --ping`` makes one small audited call per configured role."""

import json
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest

from eki.audit import AuditDetails
from eki.cli import main
from eki.config import get_settings
from tests.conftest import Scratch

SECRET = "FAKE-provider-secret-in-an-error"
ROLES = ("interviewer", "drafter", "answerer", "embedding", "artifact_embedding")


class Provider:
    """Stands in for LiteLLM's chat and embedding calls; scripted per model name."""

    def __init__(self) -> None:
        self.chat: list[dict[str, Any]] = []
        self.embeddings: list[dict[str, Any]] = []
        self.fail: set[str] = set()
        self.no_tool_call: set[str] = set()
        self.dimensions = 256

    async def acompletion(self, **request: Any) -> Any:
        self.chat.append(request)
        if request["model"] in self.fail:
            raise RuntimeError(f"401 invalid key {SECRET}")
        calls = None
        if request.get("tools") and request["model"] not in self.no_tool_call:
            name = request["tools"][0]["function"]["name"]
            calls = [
                SimpleNamespace(id="call_1", function=SimpleNamespace(name=name, arguments="{}"))
            ]
        message = SimpleNamespace(content="OK", tool_calls=calls)
        usage = SimpleNamespace(prompt_tokens=9, completion_tokens=3)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)

    def embedding(self, **request: Any) -> Any:
        self.embeddings.append(request)
        if request["model"] in self.fail:
            raise RuntimeError(f"401 invalid key {SECRET}")
        return SimpleNamespace(
            data=[
                {"index": i, "embedding": [0.1] * self.dimensions}
                for i, _ in enumerate(request["input"])
            ]
        )


class Recorded:
    """An in-memory audit recorder: the events a ping would have stored."""

    events: ClassVar[list[tuple[str, str, AuditDetails, Any]]] = []

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def record(
        self, kind: str, phase: str, details: AuditDetails, *, call_id: Any, run_ids: Any
    ) -> None:
        Recorded.events.append((kind, phase, details, run_ids))


@pytest.fixture
def provider(monkeypatch: pytest.MonkeyPatch) -> Provider:
    fake = Provider()
    monkeypatch.setattr("litellm.acompletion", fake.acompletion)
    monkeypatch.setattr("litellm.embedding", fake.embedding)
    return fake


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    Recorded.events = []
    monkeypatch.setattr("eki.cli.models.AuditRecorder", Recorded)
    monkeypatch.setenv("EKI_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/unreachable")
    monkeypatch.setenv("GROQ_API_KEY", "FAKE-not-a-real-key")
    monkeypatch.setenv("OPENAI_API_KEY", "FAKE-not-a-real-key")
    monkeypatch.delenv("ABSENT_KEY", raising=False)

    def invoke(
        *flags: str, options: dict[str, Any] | None = None, **models: str
    ) -> tuple[int, dict[str, str]]:
        for role in ROLES:
            monkeypatch.setenv(f"EKI_MODEL_{role.upper()}", models.get(role, ""))
        monkeypatch.setenv("EKI_MODEL_OPTIONS", json.dumps(options or {}))
        get_settings.cache_clear()
        try:
            code = main(["models", "check", *flags])
        finally:
            get_settings.cache_clear()
        captured = capsys.readouterr()
        assert SECRET not in captured.out + captured.err
        rows = {line.split("\t")[0]: line for line in captured.out.splitlines() if "\t" in line}
        rows["all"] = captured.out + captured.err
        return code, rows

    return invoke


CHAT = "groq/openai/gpt-oss-120b"
EMBED = "text-embedding-3-small"


def test_ping_calls_each_configured_role_once(provider: Provider, run: Any) -> None:
    code, rows = run("--ping", interviewer=CHAT, drafter=CHAT, embedding=EMBED)
    assert code == 0
    assert [request["model"] for request in provider.chat] == [CHAT, CHAT]
    assert [request["model"] for request in provider.embeddings] == [EMBED]
    assert "ping: ok" in rows["interviewer"] and "tool call returned" in rows["interviewer"]
    assert "ping: ok" in rows["drafter"]
    assert "ping: ok" in rows["embedding"] and "256 dimensions" in rows["embedding"]
    assert "ping" not in rows["answerer"] and "ping" not in rows["artifact_embedding"]
    assert "Each configured role was called once" in rows["all"]
    assert "No provider was called" not in rows["all"]


def test_ping_keeps_the_sdk_help_banner_out_of_the_table(
    provider: Provider, run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LiteLLM prints a multi-line help banner on every provider error unless told not to."""
    import litellm

    monkeypatch.setattr(litellm, "suppress_debug_info", False)
    run("--ping", interviewer=CHAT, drafter=CHAT)
    assert litellm.suppress_debug_info is True


def test_without_the_flag_nothing_is_called(provider: Provider, run: Any) -> None:
    code, rows = run(interviewer=CHAT, drafter=CHAT, embedding=EMBED)
    assert code == 0 and provider.chat == [] and provider.embeddings == []
    assert "ping" not in rows["interviewer"]
    assert Recorded.events == []


def test_ping_is_small_and_asks_only_the_interviewer_for_a_tool_call(
    provider: Provider, run: Any
) -> None:
    run("--ping", options={"drafter": {"max_tokens": 64}}, interviewer=CHAT, drafter=CHAT)
    interviewer, drafter = provider.chat
    assert len(interviewer["tools"]) == 1 and "tools" not in drafter
    assert interviewer["max_tokens"] == 512
    assert drafter["max_tokens"] == 64  # never above the role's own cap
    for request in provider.chat:
        assert len(json.dumps(request["messages"])) < 400


def test_a_failed_ping_names_the_error_type_and_sets_exit_one(provider: Provider, run: Any) -> None:
    provider.fail = {CHAT}
    code, rows = run("--ping", interviewer=CHAT, drafter="gpt-4o-mini", embedding=EMBED)
    assert code == 1
    assert "ping: failed (RuntimeError from model" in rows["interviewer"]
    assert "ping: ok" in rows["drafter"] and "ping: ok" in rows["embedding"]
    assert "1 problem found" in rows["all"]


def test_an_interviewer_that_returns_no_tool_call_is_a_problem(
    provider: Provider, run: Any
) -> None:
    provider.no_tool_call = {CHAT}
    code, rows = run("--ping", interviewer=CHAT, drafter=CHAT)
    assert code == 1
    assert "ping: answered without a tool call" in rows["interviewer"]
    assert "ping: ok" in rows["drafter"]


def test_an_embedder_with_the_wrong_vector_size_fails_the_ping(
    provider: Provider, run: Any
) -> None:
    provider.dimensions = 1536
    code, rows = run("--ping", interviewer=CHAT, drafter=CHAT, artifact_embedding=EMBED)
    assert code == 1 and "ping: failed" in rows["artifact_embedding"]


def test_a_role_whose_named_credential_is_missing_is_not_called(
    provider: Provider, run: Any
) -> None:
    code, rows = run(
        "--ping",
        options={"drafter": {"api_key_env": "ABSENT_KEY"}},
        interviewer=CHAT,
        drafter=CHAT,
    )
    assert code == 1
    assert "ABSENT_KEY: missing" in rows["drafter"] and "ping: skipped" in rows["drafter"]
    assert len(provider.chat) == 1
    assert "1 problem found" in rows["all"]


def test_every_ping_is_audited_without_content(provider: Provider, run: Any) -> None:
    provider.fail = {EMBED}
    run("--ping", interviewer=CHAT, drafter=CHAT, embedding=EMBED)
    summary = [(kind, phase, details.operation) for kind, phase, details, _ in Recorded.events]
    assert summary == [
        ("model", "started", "check_model"),
        ("model", "completed", "check_model"),
        ("model", "started", "check_model"),
        ("model", "completed", "check_model"),
        ("model", "started", "embedding"),
        ("model", "failed", "embedding"),
    ]
    assert all(run_ids == () for *_, run_ids in Recorded.events)
    assert SECRET not in json.dumps([d.model_dump(mode="json") for _, _, d, _ in Recorded.events])


@pytest.mark.db
def test_ping_events_are_stored_run_less_under_the_local_operator(
    scratch: Scratch,
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("EKI_DATABASE_URL", scratch.dsn)
    monkeypatch.setenv("GROQ_API_KEY", "FAKE-not-a-real-key")
    for role in ROLES:
        monkeypatch.setenv(f"EKI_MODEL_{role.upper()}", CHAT if role == "drafter" else "")
    monkeypatch.setenv("EKI_MODEL_INTERVIEWER", CHAT)
    monkeypatch.setenv("EKI_MODEL_OPTIONS", "{}")
    get_settings.cache_clear()
    try:
        assert main(["models", "check", "--ping"]) == 0
    finally:
        get_settings.cache_clear()
    capsys.readouterr()
    with scratch.connect() as conn:
        rows = conn.execute(
            "SELECT run_id, user_id, kind, phase, details->>'operation', details->>'model_name' "
            "FROM audit_events ORDER BY id"
        ).fetchall()
    assert [(row[2], row[3], row[4]) for row in rows] == [
        ("model", "started", "check_model"),
        ("model", "completed", "check_model"),
    ] * 2
    assert all(row[0] is None and row[1] == "local-operator" and row[5] == CHAT for row in rows)

    # The operator can read them back: they belong to no run and are not sign-in events.
    get_settings.cache_clear()
    try:
        assert main(["audit", "--run-less"]) == 0
        listed = json.loads(capsys.readouterr().out)
        assert main(["audit", "--run-less", "--after", str(listed[0]["id"]), "--limit", "2"]) == 0
        page = json.loads(capsys.readouterr().out)
        assert main(["audit", "--auth"]) == 0
        assert json.loads(capsys.readouterr().out) == []
    finally:
        get_settings.cache_clear()
    assert [event["details"]["operation"] for event in listed] == ["check_model"] * 4
    assert all(event["run_id"] is None and event["kind"] == "model" for event in listed)
    assert [event["id"] for event in page] == [event["id"] for event in listed[1:3]]


@pytest.mark.db
def test_ping_refuses_to_call_a_provider_when_audit_storage_is_down(
    provider: Provider, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("EKI_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/unreachable")
    monkeypatch.setenv("GROQ_API_KEY", "FAKE-not-a-real-key")
    for role in ROLES:
        monkeypatch.setenv(f"EKI_MODEL_{role.upper()}", "")
    monkeypatch.setenv("EKI_MODEL_INTERVIEWER", CHAT)
    monkeypatch.setenv("EKI_MODEL_DRAFTER", CHAT)
    monkeypatch.setenv("EKI_MODEL_OPTIONS", "{}")
    get_settings.cache_clear()
    try:
        assert main(["models", "check", "--ping"]) == 1
    finally:
        get_settings.cache_clear()
    assert "audit storage unavailable" in capsys.readouterr().err
    assert provider.chat == []


def test_audit_listing_takes_exactly_one_scope() -> None:
    from eki.cli import _parser

    assert _parser().parse_args(["audit", "--run-less"]).run_less is True
    for flags in (
        ["--run-less", "--auth"],
        ["--run-less", "--run", "12b73503-58cd-4b24-bb19-ea0ae1217601"],
    ):
        with pytest.raises(SystemExit):
            _parser().parse_args(["audit", *flags])


def test_a_failed_ping_shows_the_http_status_when_the_provider_gave_one(
    provider: Provider, run: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Rejected(Exception):
        status_code = 401

    async def refuse(**request: Any) -> Any:
        raise Rejected(f"invalid key {SECRET}")

    def refuse_embedding(**request: Any) -> Any:
        raise Rejected(f"invalid key {SECRET}")

    monkeypatch.setattr("litellm.acompletion", refuse)
    monkeypatch.setattr("litellm.embedding", refuse_embedding)
    code, rows = run("--ping", interviewer=CHAT, drafter=CHAT, embedding=EMBED)
    assert code == 1
    assert "ping: failed (Rejected (HTTP 401) from model" in rows["interviewer"]
    assert "(HTTP 401)" in rows["embedding"]
