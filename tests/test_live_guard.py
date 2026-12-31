"""Live validation never silently chooses a model or starts a paid provider call."""

from types import SimpleNamespace
from typing import Any

import pytest

from tests.live_support import LIVE_OPT_IN, PROVIDER_KEYS, has_provider_key, opted_in
from tests.test_live_retrieval import live_settings


@pytest.mark.parametrize("role", ["embedding", "answerer"])
def test_live_checks_skip_before_any_work_without_model(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    settings = SimpleNamespace(model_embedding=None, model_answerer=None)
    monkeypatch.setattr("tests.test_live_retrieval.get_settings", lambda: settings)
    scratch: Any = SimpleNamespace(dsn="unused")
    with pytest.raises(pytest.skip.Exception, match="not configured"):
        live_settings(scratch, role)


def test_live_checks_skip_without_explicit_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = SimpleNamespace(model_embedding="test/model", model_answerer="test/model")
    monkeypatch.setattr("tests.test_live_retrieval.get_settings", lambda: settings)
    for key in PROVIDER_KEYS:
        monkeypatch.delenv(key, raising=False)
    scratch: Any = SimpleNamespace(dsn="unused")
    with pytest.raises(pytest.skip.Exception, match="no explicit provider credential"):
        live_settings(scratch, "embedding")


def test_an_exported_groq_key_counts_as_an_explicit_credential(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in PROVIDER_KEYS:
        monkeypatch.delenv(key, raising=False)
    assert not has_provider_key()
    monkeypatch.setenv("GROQ_API_KEY", "FAKE-not-a-real-key")
    assert has_provider_key()


def test_a_keyless_or_custom_credential_run_needs_the_explicit_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F23: a local endpoint has no provider key to export, so consent is its own variable."""
    for key in (*PROVIDER_KEYS, LIVE_OPT_IN):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LOCAL_GATEWAY_KEY", "FAKE-not-a-real-key")
    assert not opted_in()
    for refused in ("0", "true", "yes", ""):
        monkeypatch.setenv(LIVE_OPT_IN, refused)
        assert not opted_in()
    monkeypatch.setenv(LIVE_OPT_IN, "1")
    assert opted_in()


def test_a_provider_key_still_opts_in_without_the_new_variable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for key in (*PROVIDER_KEYS, LIVE_OPT_IN):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "FAKE-not-a-real-key")
    assert opted_in()


def test_live_checks_run_for_a_keyless_deployment_after_the_opt_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = SimpleNamespace(
        model_embedding="local/embed",
        model_answerer=None,
        model_copy=lambda update: update,
    )
    monkeypatch.setattr("tests.test_live_retrieval.get_settings", lambda: settings)
    for key in PROVIDER_KEYS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv(LIVE_OPT_IN, "1")
    scratch: Any = SimpleNamespace(dsn="postgresql://scratch")
    updated: Any = live_settings(scratch, "embedding")
    assert updated["database_url"].get_secret_value() == "postgresql://scratch"
