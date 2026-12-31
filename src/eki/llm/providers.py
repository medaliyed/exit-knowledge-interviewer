"""One construction path for chat models, shared by the runtime, the grader and live tests.

A role is configured by its ``EKI_MODEL_<ROLE>`` name plus optional
``EKI_MODEL_OPTIONS`` (endpoint, credential variable, API version, limits).
Embedding adapters are built the same way by ``eki.search.embedding``.
"""

from typing import Any

from eki.config import ChatRole, ModelRole, Settings, model_name, model_options, work_domains
from eki.llm.litellm_model import DEFAULT_MAX_TOKENS, Endpoint, LiteLLMModel


def endpoint(settings: Settings, role: ModelRole) -> Endpoint:
    options = model_options(settings, role)
    return Endpoint(
        api_base=options.api_base,
        api_version=options.api_version,
        api_key_env=options.api_key_env,
    )


def timeout_seconds(settings: Settings, role: ModelRole) -> float:
    return model_options(settings, role).timeout_seconds or settings.model_timeout_seconds


def chat_configuration(settings: Settings, role: ChatRole) -> dict[str, Any]:
    """The settings that change what a chat role produces, for recovery fingerprints.

    Without options this is exactly the mapping saved before options existed, so
    unfinished work keeps its fingerprint. The credential is not part of it:
    rotating a key does not change the deployment.
    """
    options = model_options(settings, role)
    configuration: dict[str, Any] = {
        "timeout_seconds": timeout_seconds(settings, role),
        "max_tokens": options.max_tokens or DEFAULT_MAX_TOKENS,
    }
    if options.api_base:
        configuration["api_base"] = options.api_base
    if options.api_version:
        configuration["api_version"] = options.api_version
    return configuration


def chat_model(
    settings: Settings,
    role: ChatRole,
    *,
    work_email_domains: frozenset[str] | None = None,
    output_cap: int | None = None,
) -> LiteLLMModel:
    """The role's model as configured. Raises ``ConfigError`` when no model is named.

    ``output_cap`` can only lower the role's output limit, for a call that needs
    very little, such as a connectivity check.
    """
    configuration = chat_configuration(settings, role)
    max_tokens: int = configuration["max_tokens"]
    return LiteLLMModel(
        model_name(settings, role),
        timeout=configuration["timeout_seconds"],
        max_tokens=max_tokens if output_cap is None else min(max_tokens, output_cap),
        work_email_domains=(
            work_domains(settings) if work_email_domains is None else work_email_domains
        ),
        endpoint=endpoint(settings, role),
    )
