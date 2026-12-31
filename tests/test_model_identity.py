"""F23 (10b): compatibility preflight, embedding identities and recovery fingerprints."""

import json
from typing import Any

import pytest

from eki.cli import main
from eki.config import Settings, get_settings
from eki.ingest.semantic import configured as artifact_embedder
from eki.interview.service import build_service
from eki.llm import ModelError
from eki.llm.providers import chat_configuration
from eki.search.embedding import litellm_embedder

DATABASE_URL = "postgresql://u:p@localhost:5432/eki"
FAKE_KEY = "FAKE-custom-credential-value"
LEGACY = "litellm:hosted/embed:256"


def settings(options: dict[str, Any] | None = None, **models: str) -> Settings:
    values: dict[str, Any] = {
        "model_interviewer": "hosted/interviewer",
        "model_drafter": "hosted/drafter",
        **models,
    }
    if options is not None:
        values["model_options"] = json.dumps(options)
    return Settings(_env_file=None, database_url=DATABASE_URL, **values)


def identity(options: dict[str, Any] | None, role: str = "embedding") -> str:
    configured = settings(
        None if options is None else {role: options},
        model_embedding="hosted/embed",
        model_artifact_embedding="hosted/embed",
    )
    embedder = litellm_embedder(configured, role)  # type: ignore[arg-type]
    assert embedder is not None
    return embedder.name


def test_the_default_endpoint_keeps_the_identity_existing_indexes_use() -> None:
    assert identity(None) == LEGACY
    assert identity({"api_key_env": "SOME_KEY", "timeout_seconds": 5}) == LEGACY


def test_a_custom_endpoint_is_its_own_vector_space() -> None:
    first = identity({"api_base": "https://one.test/v1"})
    second = identity({"api_base": "https://two.test/v1"})
    versioned = identity({"api_base": "https://one.test/v1", "api_version": "2026-01-01"})
    version_only = identity({"api_version": "2026-01-01"})
    assert len({LEGACY, first, second, versioned, version_only}) == 5
    for name in (first, second, versioned, version_only):
        assert name.startswith("litellm+") and name.endswith(":hosted/embed:256")
        assert len(name) <= 200


def test_rotating_a_credential_keeps_the_identity() -> None:
    base = {"api_base": "https://one.test/v1"}
    assert identity({**base, "api_key_env": "OLD_KEY"}) == identity(
        {**base, "api_key_env": "NEW_KEY", "timeout_seconds": 3}
    )
    assert identity(base) == identity({"api_base": "https://one.test/v1/"})


def test_an_identity_holds_no_endpoint_or_credential_text() -> None:
    name = identity({"api_base": "https://private-gateway.test/v1", "api_key_env": "GATEWAY_KEY"})
    assert "private-gateway" not in name and "GATEWAY_KEY" not in name


def artifact_settings(options: dict[str, Any] | None) -> Settings:
    return settings(
        None if options is None else {"artifact_embedding": options},
        model_artifact_embedding="hosted/embed",
    )


def test_a_saved_custom_identity_resolves_to_its_configured_deployment() -> None:
    configured = artifact_settings({"api_base": "https://one.test/v1"})
    saved = identity({"api_base": "https://one.test/v1"}, "artifact_embedding")
    embedder = artifact_embedder(configured, identity=saved)
    assert embedder.name == saved
    assert embedder.inner.endpoint.api_base == "https://one.test/v1"  # type: ignore[attr-defined]


@pytest.mark.parametrize(
    "now", [None, {"api_base": "https://two.test/v1"}, {"api_version": "2026-01-01"}]
)
def test_a_saved_custom_identity_is_never_queried_through_another_deployment(
    now: dict[str, Any] | None,
) -> None:
    saved = identity({"api_base": "https://one.test/v1"}, "artifact_embedding")
    with pytest.raises(ModelError, match="eki reindex-artifacts"):
        artifact_embedder(artifact_settings(now), identity=saved)


def test_a_saved_default_identity_ignores_a_later_custom_endpoint() -> None:
    """Vectors from the provider's default endpoint are queried there, not at the new one."""
    embedder = artifact_embedder(
        artifact_settings({"api_base": "https://one.test/v1"}), identity=LEGACY
    )
    assert embedder.name == LEGACY
    assert not embedder.inner.endpoint.custom  # type: ignore[attr-defined]


def test_the_fingerprint_without_options_is_the_one_saved_before_options_existed() -> None:
    assert chat_configuration(settings(), "drafter") == {
        "timeout_seconds": 60.0,
        "max_tokens": 4096,
    }


@pytest.mark.parametrize(
    "options",
    [
        {"api_base": "https://one.test/v1"},
        {"api_version": "2026-01-01"},
        {"max_tokens": 900},
        {"timeout_seconds": 30},
    ],
)
def test_settings_that_change_drafting_change_the_fingerprint(options: dict[str, Any]) -> None:
    changed = chat_configuration(settings({"drafter": options}), "drafter")
    assert changed != chat_configuration(settings(), "drafter")
    assert build_service(settings({"drafter": options})).draft_configuration == changed


def test_rotating_the_drafter_credential_keeps_the_fingerprint() -> None:
    rotated = settings({"drafter": {"api_key_env": "NEW_KEY"}})
    assert chat_configuration(rotated, "drafter") == chat_configuration(settings(), "drafter")


def test_another_roles_options_do_not_change_the_drafting_fingerprint() -> None:
    other = settings({"interviewer": {"api_base": "https://one.test/v1", "max_tokens": 10}})
    assert chat_configuration(other, "drafter") == chat_configuration(settings(), "drafter")


@pytest.fixture
def check(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> Any:
    """Run ``eki models check`` under the given settings; any provider call fails the test."""

    def forbidden(**request: Any) -> Any:
        raise AssertionError("eki models check must not call a provider")

    monkeypatch.setattr("litellm.acompletion", forbidden)
    monkeypatch.setattr("litellm.completion", forbidden)
    monkeypatch.setattr("litellm.embedding", forbidden)
    monkeypatch.setattr("httpx.Client.send", forbidden)
    monkeypatch.setenv("EKI_DATABASE_URL", "postgresql://u:p@127.0.0.1:1/unreachable")
    for name in ("GROQ_API_KEY", "OPENAI_API_KEY", "LOCAL_GATEWAY_KEY"):
        monkeypatch.delenv(name, raising=False)

    def run(options: dict[str, Any] | None = None, **models: str) -> tuple[int, dict[str, str]]:
        for role in ("interviewer", "drafter", "answerer", "embedding", "artifact_embedding"):
            monkeypatch.setenv(f"EKI_MODEL_{role.upper()}", models.get(role, ""))
        monkeypatch.setenv("EKI_MODEL_OPTIONS", json.dumps(options or {}))
        get_settings.cache_clear()
        try:
            code = main(["models", "check"])
        finally:
            get_settings.cache_clear()
        output = capsys.readouterr().out
        assert FAKE_KEY not in output
        rows = {line.split("\t")[0]: line for line in output.splitlines() if "\t" in line}
        rows["all"] = output
        return code, rows

    return run


def test_check_lists_every_role_without_a_database_or_provider(check: Any) -> None:
    code, rows = check(interviewer="groq/openai/gpt-oss-120b", drafter="groq/openai/gpt-oss-120b")
    assert code == 0
    assert "tool calling: supported" in rows["interviewer"]
    assert "60s" in rows["interviewer"] and "4096" in rows["interviewer"]
    assert "GROQ_API_KEY" in rows["interviewer"] and "not found" in rows["interviewer"]
    assert "not configured" in rows["answerer"] and "extractive" in rows["answerer"]
    assert "offline hashing" in rows["embedding"]
    assert "offline hashing" in rows["artifact_embedding"]
    assert "No provider was called" in rows["all"]


def test_check_reports_a_native_credential_that_is_present(
    check: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GROQ_API_KEY", FAKE_KEY)
    code, rows = check(interviewer="groq/openai/gpt-oss-120b", drafter="groq/openai/gpt-oss-120b")
    assert code == 0 and "provider default: found" in rows["drafter"]


def test_check_shows_role_options_and_a_named_credential(
    check: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_GATEWAY_KEY", FAKE_KEY)
    code, rows = check(
        {
            "interviewer": {
                "api_base": "http://localhost:11434/v1",
                "api_key_env": "LOCAL_GATEWAY_KEY",
                "timeout_seconds": 15,
                "max_tokens": 800,
            }
        },
        interviewer="openai/my-local-model",
        drafter="groq/openai/gpt-oss-120b",
    )
    row = rows["interviewer"]
    assert code == 0
    assert "http://localhost:11434/v1" in row and "15s" in row and "800" in row
    assert "LOCAL_GATEWAY_KEY: set" in row
    assert "tool calling: unknown" in row


def test_check_fails_when_a_named_credential_is_missing(check: Any) -> None:
    code, rows = check(
        {"drafter": {"api_key_env": "LOCAL_GATEWAY_KEY"}},
        interviewer="groq/openai/gpt-oss-120b",
        drafter="groq/openai/gpt-oss-120b",
    )
    assert code == 1
    assert "LOCAL_GATEWAY_KEY: missing" in rows["drafter"]
    assert "1 problem" in rows["all"]


def test_check_separates_known_incompatible_from_unknown(check: Any) -> None:
    code, rows = check(
        interviewer="deepseek/deepseek-reasoner",
        drafter="text-embedding-3-small",
        answerer="openai/some-unlisted-deployment",
        embedding="gpt-4o-mini",
        artifact_embedding="text-embedding-3-small",
    )
    assert code == 1
    assert "tool calling: not supported" in rows["interviewer"]
    assert "not a chat model" in rows["drafter"]
    assert "unknown" in rows["answerer"] and "not supported" not in rows["answerer"]
    assert "not an embedding model" in rows["embedding"]
    assert "256 dimensions: unknown" in rows["artifact_embedding"]
    assert "3 problems" in rows["all"]


def test_check_requires_the_interview_models(check: Any) -> None:
    code, rows = check()
    assert code == 1
    assert "EKI_MODEL_INTERVIEWER is not set" in rows["interviewer"]
    assert "EKI_MODEL_DRAFTER is not set" in rows["drafter"]
