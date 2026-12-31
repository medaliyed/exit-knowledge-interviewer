"""F23 (10a): every model role is configured and constructed through one path.

No test here needs a network or a real credential: ``litellm.acompletion`` and
``litellm.embedding`` are replaced by recorders.
"""

import json
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from eki.config import ConfigError, Settings
from eki.ingest.redaction import RedactedText
from eki.ingest.semantic import configured as artifact_embedder
from eki.interview.service import build_service
from eki.llm import Message, ModelError
from eki.llm.providers import chat_configuration, chat_model
from eki.search.answers import build_answers
from eki.search.embedding import build_embedder, litellm_embedder

pytestmark = pytest.mark.anyio

DATABASE_URL = "postgresql://u:DB-PASSWORD-VALUE@localhost:5432/eki"
FAKE_KEY = "FAKE-custom-credential-value"
QUESTION = [Message("user", RedactedText("hello"))]


class ChatRecorder:
    """Stands in for ``litellm.acompletion``."""

    def __init__(self, error: Exception | None = None) -> None:
        self.requests: list[dict[str, Any]] = []
        self._error = error

    async def __call__(self, **request: Any) -> Any:
        self.requests.append(request)
        if self._error is not None:
            raise self._error
        message = SimpleNamespace(content="ok", tool_calls=None)
        usage = SimpleNamespace(prompt_tokens=1, completion_tokens=1)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)], usage=usage)


class EmbeddingRecorder:
    """Stands in for ``litellm.embedding``."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def __call__(self, **request: Any) -> Any:
        self.requests.append(request)
        return SimpleNamespace(
            data=[{"index": i, "embedding": [0.5] * 256} for i, _ in enumerate(request["input"])]
        )


@pytest.fixture
def chat(monkeypatch: pytest.MonkeyPatch) -> ChatRecorder:
    recorder = ChatRecorder()
    monkeypatch.setattr("litellm.acompletion", recorder)
    return recorder


@pytest.fixture
def embedding(monkeypatch: pytest.MonkeyPatch) -> EmbeddingRecorder:
    recorder = EmbeddingRecorder()
    monkeypatch.setattr("litellm.embedding", recorder)
    return recorder


def settings(options: dict[str, Any] | str | None = None, **models: str) -> Settings:
    values: dict[str, Any] = {
        "model_interviewer": "hosted/interviewer",
        "model_drafter": "hosted/drafter",
        **models,
    }
    if options is not None:
        values["model_options"] = options if isinstance(options, str) else json.dumps(options)
    return Settings(_env_file=None, database_url=DATABASE_URL, **values)


CONNECTION_KEYS = ("api_base", "api_key", "api_version")


async def test_a_role_without_options_keeps_the_existing_request(chat: ChatRecorder) -> None:
    await chat_model(settings(), "interviewer").complete(QUESTION)
    (request,) = chat.requests
    assert request["model"] == "hosted/interviewer"
    assert request["timeout"] == 60.0
    assert request["max_tokens"] == 4096
    assert not any(key in request for key in CONNECTION_KEYS)


async def test_role_options_reach_the_provider_call(
    chat: ChatRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOCAL_GATEWAY_KEY", FAKE_KEY)
    configured = settings(
        {
            "interviewer": {
                "api_base": "http://localhost:11434/v1",
                "api_key_env": "LOCAL_GATEWAY_KEY",
                "api_version": "2026-01-01",
                "timeout_seconds": 7.5,
                "max_tokens": 900,
            }
        }
    )
    await chat_model(configured, "interviewer").complete(QUESTION)
    (request,) = chat.requests
    assert request["api_base"] == "http://localhost:11434/v1"
    assert request["api_key"] == FAKE_KEY
    assert request["api_version"] == "2026-01-01"
    assert request["timeout"] == 7.5
    assert request["max_tokens"] == 900


async def test_each_role_uses_only_its_own_options(chat: ChatRecorder) -> None:
    configured = settings(
        {
            "interviewer": {"api_base": "http://interviewer.test/v1", "max_tokens": 500},
            "drafter": {"api_base": "https://drafter.test", "timeout_seconds": 20},
        },
        model_answerer="hosted/answerer",
    )
    for role in ("interviewer", "drafter", "answerer"):
        await chat_model(configured, role).complete(QUESTION)
    interviewer, drafter, answerer = chat.requests
    assert (interviewer["api_base"], interviewer["max_tokens"], interviewer["timeout"]) == (
        "http://interviewer.test/v1",
        500,
        60.0,
    )
    assert (drafter["api_base"], drafter["max_tokens"], drafter["timeout"]) == (
        "https://drafter.test",
        4096,
        20.0,
    )
    assert answerer["model"] == "hosted/answerer"
    assert "api_base" not in answerer


async def test_one_attempt_is_one_provider_request(
    chat: ChatRecorder, embedding: EmbeddingRecorder
) -> None:
    """The audit records one attempt per call, so the SDK must not retry on its own."""
    await chat_model(settings(), "drafter").complete(QUESTION)
    embedder = litellm_embedder(settings(model_embedding="hosted/embed"), "embedding")
    assert embedder is not None
    embedder.embed([RedactedText("text")])
    assert chat.requests[0]["max_retries"] == 0
    assert embedding.requests[0]["max_retries"] == 0


async def test_a_missing_credential_fails_before_any_provider_call(
    chat: ChatRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ABSENT_GATEWAY_KEY", raising=False)
    model = chat_model(settings({"drafter": {"api_key_env": "ABSENT_GATEWAY_KEY"}}), "drafter")
    with pytest.raises(ModelError, match="ABSENT_GATEWAY_KEY is not set"):
        await model.complete(QUESTION)
    assert chat.requests == []


async def test_a_provider_error_never_carries_the_custom_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOCAL_GATEWAY_KEY", FAKE_KEY)
    monkeypatch.setattr(
        "litellm.acompletion", ChatRecorder(error=RuntimeError(f"rejected key {FAKE_KEY}"))
    )
    model = chat_model(settings({"drafter": {"api_key_env": "LOCAL_GATEWAY_KEY"}}), "drafter")
    with pytest.raises(ModelError) as caught:
        await model.complete(QUESTION)
    assert FAKE_KEY not in str(caught.value)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


def test_embedding_options_reach_the_provider_call(
    embedding: EmbeddingRecorder, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EMBED_KEY", FAKE_KEY)
    configured = settings(
        {
            "embedding": {
                "api_base": "https://embed.test/v1",
                "api_key_env": "EMBED_KEY",
                "timeout_seconds": 9,
            }
        },
        model_embedding="hosted/embed",
        model_artifact_embedding="hosted/artifact-embed",
    )
    runbook = litellm_embedder(configured, "embedding")
    artifacts = litellm_embedder(configured, "artifact_embedding")
    assert runbook is not None and artifacts is not None
    runbook.embed([RedactedText("one")])
    artifacts.embed([RedactedText("two")])
    first, second = embedding.requests
    assert (first["api_base"], first["api_key"], first["timeout"]) == (
        "https://embed.test/v1",
        FAKE_KEY,
        9.0,
    )
    assert first["dimensions"] == 256
    assert second["model"] == "hosted/artifact-embed"
    assert second["timeout"] == 60.0
    assert not any(key in second for key in CONNECTION_KEYS)


def test_an_unconfigured_embedding_role_has_no_provider_adapter() -> None:
    assert litellm_embedder(settings(), "embedding") is None
    assert litellm_embedder(settings(), "artifact_embedding") is None


def test_a_required_chat_role_without_a_model_is_a_configuration_error() -> None:
    bare = Settings(_env_file=None, database_url=DATABASE_URL)
    with pytest.raises(ConfigError, match="EKI_MODEL_DRAFTER"):
        chat_model(bare, "drafter")
    with pytest.raises(ConfigError, match="EKI_MODEL_ANSWERER"):
        chat_model(bare, "answerer")


INVALID_OPTIONS = {
    "not JSON": "{not json",
    "not an object": "[1, 2]",
    "unknown role": {"summariser": {"max_tokens": 10}},
    "role value is not an object": {"drafter": "fast"},
    "unknown option": {"drafter": {"temperature": 0.2}},
    "inline credential": {"drafter": {"api_key": "INLINE-SECRET-VALUE"}},
    "URL without a scheme": {"drafter": {"api_base": "localhost:11434"}},
    "URL with another scheme": {"drafter": {"api_base": "ftp://models.test"}},
    "URL holding a credential": {"drafter": {"api_base": "https://user:INLINE-SECRET-VALUE@h"}},
    "URL with a query": {"drafter": {"api_base": "https://h/v1?key=INLINE-SECRET-VALUE"}},
    "zero timeout": {"drafter": {"timeout_seconds": 0}},
    "negative timeout": {"embedding": {"timeout_seconds": -1}},
    "zero output cap": {"drafter": {"max_tokens": 0}},
    "fractional output cap": {"drafter": {"max_tokens": 10.5}},
    "output cap on an embedding role": {"embedding": {"max_tokens": 100}},
    "credential value instead of a variable name": {"drafter": {"api_key_env": "sk-not a name"}},
    "blank API version": {"drafter": {"api_version": " "}},
}


@pytest.mark.parametrize("options", INVALID_OPTIONS.values(), ids=INVALID_OPTIONS.keys())
def test_invalid_options_are_refused_when_settings_load(options: Any) -> None:
    with pytest.raises(ValidationError) as caught:
        settings(options)
    message = str(caught.value)
    assert "EKI_MODEL_OPTIONS" in message
    assert "INLINE-SECRET-VALUE" not in message
    assert "DB-PASSWORD-VALUE" not in message


def test_a_blank_options_setting_means_no_options() -> None:
    assert chat_configuration(settings(""), "drafter") == chat_configuration(settings(), "drafter")


async def test_runtime_services_build_their_models_through_the_factories(
    chat: ChatRecorder, embedding: EmbeddingRecorder
) -> None:
    configured = settings(
        {
            "drafter": {"api_base": "https://drafter.test"},
            "interviewer": {"api_base": "https://interviewer.test"},
            "answerer": {"api_base": "https://answerer.test"},
            "embedding": {"api_base": "https://embedding.test"},
            "artifact_embedding": {"api_base": "https://artifacts.test"},
        },
        model_answerer="hosted/answerer",
        model_embedding="hosted/embed",
        model_artifact_embedding="hosted/artifact-embed",
    )
    service = build_service(configured)
    await service.drafter.complete(QUESTION)
    await service.interviewer.complete(QUESTION)
    answers = build_answers(configured, search=SimpleNamespace())  # type: ignore[arg-type]
    assert answers.model is not None
    await answers.model._inner.complete(QUESTION)  # type: ignore[attr-defined]
    assert [request["api_base"] for request in chat.requests] == [
        "https://drafter.test",
        "https://interviewer.test",
        "https://answerer.test",
    ]
    build_embedder(configured).inner.embed([RedactedText("a")])  # type: ignore[attr-defined]
    artifact_embedder(configured).inner.embed([RedactedText("b")])  # type: ignore[attr-defined]
    assert [request["api_base"] for request in embedding.requests] == [
        "https://embedding.test",
        "https://artifacts.test",
    ]
