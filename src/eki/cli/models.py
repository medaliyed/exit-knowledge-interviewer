"""``eki models check``: what each model role is configured to use.

A local preflight. It reads settings, the process environment and the model
list that ships with the pinned LiteLLM. It never calls a provider and never
prints a credential, so a clean report is a hint, not proof that a deployment
works: an unlisted or custom deployment is reported as unknown, not as broken.
"""

import os
from typing import Any

from eki.config import (
    CHAT_ROLES,
    MODEL_ROLES,
    ModelRole,
    Settings,
    configured_model,
    model_options,
)
from eki.llm.litellm_model import DEFAULT_MAX_TOKENS, _litellm
from eki.llm.providers import timeout_seconds

NOT_CHAT = frozenset(
    {
        "embedding",
        "image_generation",
        "audio_transcription",
        "audio_speech",
        "rerank",
        "moderation",
    }
)
UNSET = {
    "answerer": "not configured (extractive answers, no model)",
    "embedding": "not configured (offline hashing)",
    "artifact_embedding": "not configured (offline hashing)",
}


def listed(litellm: Any, model: str) -> dict[str, Any] | None:
    """The model's entry in LiteLLM's bundled list, or ``None``. A dictionary read only."""
    entry = litellm.model_cost.get(model)
    if entry is None and "/" in model:
        provider, _, name = model.partition("/")
        candidate = litellm.model_cost.get(name)
        if candidate is not None and candidate.get("litellm_provider") == provider:
            entry = candidate
    return entry if isinstance(entry, dict) else None


def capability(litellm: Any, role: ModelRole, model: str) -> tuple[str, bool]:
    """What the bundled model list says about the role's requirement, and whether it fails."""
    info = listed(litellm, model)
    chat = role in CHAT_ROLES
    if info is None:
        need = "tool calling" if role == "interviewer" else "chat" if chat else "256 dimensions"
        return f"{need}: unknown (model not in LiteLLM's list)", False
    mode = info.get("mode")
    if not chat:
        if mode != "embedding":
            return f"not an embedding model (listed as {mode})", True
        if info.get("output_vector_size") == 256:
            return "256 dimensions: native", False
        return "256 dimensions: unknown (must accept the dimensions parameter)", False
    if mode in NOT_CHAT:
        return f"not a chat model (listed as {mode})", True
    if role != "interviewer":
        return "chat: listed", False
    tools = info.get("supports_function_calling")
    if tools is None:
        return "tool calling: unknown (not stated in LiteLLM's list)", False
    return ("tool calling: supported", False) if tools else ("tool calling: not supported", True)


def credential(
    litellm: Any, model: str, api_base: str | None, name: str | None
) -> tuple[str, bool]:
    """Whether the role's credential is available. Names only; a value is never read out."""
    if name is not None:
        return (f"{name}: set", False) if os.environ.get(name) else (f"{name}: missing", True)
    try:
        found = litellm.validate_environment(model=model, api_base=api_base)
    except Exception:
        return "provider default: unknown", False
    if found.get("keys_in_environment"):
        return "provider default: found", False
    missing = ", ".join(str(key) for key in found.get("missing_keys") or ())
    return f"provider default: not found ({missing})" if missing else (
        "provider default: unknown"
    ), False


def check(settings: Settings) -> int:
    litellm = _litellm()
    print("Role\tModel\tEndpoint\tTimeout\tMax tokens\tCredential\tCapability")
    problems = 0
    for role in MODEL_ROLES:
        model = configured_model(settings, role)
        if model is None:
            required = role not in UNSET
            problems += required
            print(
                f"{role}\t"
                + (f"EKI_MODEL_{role.upper()} is not set (required)" if required else UNSET[role])
            )
            continue
        options = model_options(settings, role)
        key, key_problem = credential(litellm, model, options.api_base, options.api_key_env)
        able, able_problem = capability(litellm, role, model)
        problems += key_problem + able_problem
        limit = str(options.max_tokens or DEFAULT_MAX_TOKENS) if role in CHAT_ROLES else "-"
        endpoint = options.api_base or "provider default"
        if options.api_version:
            endpoint += f" (API version {options.api_version})"
        print(
            f"{role}\t{model}\t{endpoint}\t{timeout_seconds(settings, role):g}s\t{limit}"
            f"\t{key}\t{able}"
        )
    print(
        "No provider was called. LiteLLM's model list is a hint: "
        "only a real call proves that a deployment works."
    )
    if problems:
        print(f"{problems} problem{'s' if problems != 1 else ''} found.")
    return int(bool(problems))
