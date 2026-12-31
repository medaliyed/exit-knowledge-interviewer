"""``eki models check``: what each model role is configured to use.

A local preflight. By default it reads settings, the process environment and
the model list that ships with the pinned LiteLLM. It calls no provider and
prints no credential, so a clean report is a hint, not proof that a deployment
works: an unlisted or custom deployment is reported as unknown, not as broken,
and an expired key still counts as present.

``--ping`` adds the proof: one small real call per configured role, through the
same factories, redaction and audit as every other model call. The interviewer
is asked for a tool call and an embedder must return 256-dimension vectors.
"""

import asyncio
import os
from time import perf_counter
from typing import Any, cast

from eki.audit import AuditedModel, AuditRecorder
from eki.config import (
    CHAT_ROLES,
    MODEL_ROLES,
    EmbeddingRole,
    ModelRole,
    Settings,
    configured_model,
    model_options,
)
from eki.ingest.redaction import RedactedText
from eki.llm import Message, ModelError, ToolSpec
from eki.llm.litellm_model import DEFAULT_MAX_TOKENS, _litellm
from eki.llm.providers import chat_model, timeout_seconds
from eki.search.embedding import AuditedEmbedder, litellm_embedder

PING_OUTPUT_CAP = 512
"""Enough for a reasoning model to think briefly and still answer; small enough to cost little."""
PING_TOOL = ToolSpec(
    name="report_ready",
    description="Report that you are reachable.",
    parameters={
        "type": "object",
        "properties": {"status": {"type": "string"}},
        "required": ["status"],
    },
)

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


async def ping(settings: Settings, role: ModelRole, recorder: AuditRecorder) -> tuple[str, bool]:
    """One small audited call to the role's deployment. Returns the result and whether it failed.

    The provider's own error text can echo a key or a prompt, so only the
    sanitized ``ModelError`` is shown. An audit failure is not caught: without a
    stored audit event there is no provider call.
    """
    started = perf_counter()
    try:
        if role in CHAT_ROLES:
            model = AuditedModel(
                chat_model(settings, role, output_cap=PING_OUTPUT_CAP),
                recorder,
                "check_model",
                run_ids=(),
            )
            if role == "interviewer":
                prompt = 'Call the report_ready tool with status "ok".'
                reply = await model.complete(
                    [Message("user", RedactedText(prompt))], tools=[PING_TOOL]
                )
                if not reply.tool_calls:
                    return "ping: answered without a tool call", True
                detail = ", tool call returned"
            else:
                await model.complete([Message("user", RedactedText("Reply with the word OK."))])
                detail = ""
        else:
            inner = litellm_embedder(settings, cast(EmbeddingRole, role))
            if inner is None:
                return "ping: skipped (no model configured)", False
            embedder = AuditedEmbedder(inner, recorder, run_ids=())
            await asyncio.to_thread(embedder.embed, [RedactedText("connectivity check")])
            detail = ", 256 dimensions returned"
    except ModelError as error:
        return f"ping: failed ({error})", True
    return f"ping: ok in {perf_counter() - started:.1f}s{detail}", False


async def _report(settings: Settings, recorder: AuditRecorder | None) -> int:
    litellm = _litellm()
    if recorder is not None:
        # A failed ping is an expected result here; keep the SDK's help banner out of the table.
        litellm.suppress_debug_info = True
    header = "Role\tModel\tEndpoint\tTimeout\tMax tokens\tCredential\tCapability"
    print(header + ("\tPing" if recorder else ""))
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
        row = (
            f"{role}\t{model}\t{endpoint}\t{timeout_seconds(settings, role):g}s\t{limit}"
            f"\t{key}\t{able}"
        )
        if recorder is not None:
            if key_problem:
                row += "\tping: skipped (credential missing)"
            else:
                result, failed = await ping(settings, role, recorder)
                problems += failed
                row += f"\t{result}"
        print(row, flush=True)
    if recorder is None:
        print(
            "No provider was called. LiteLLM's model list is a hint: "
            "only a real call proves that a deployment works (--ping makes one)."
        )
    else:
        print(
            "Each configured role was called once. A successful ping shows the deployment "
            "answers now; it says nothing about answer quality."
        )
    if problems:
        print(f"{problems} problem{'s' if problems != 1 else ''} found.")
    return int(bool(problems))


def check(settings: Settings, *, ping: bool = False) -> int:
    recorder = AuditRecorder(settings.database_url.get_secret_value()) if ping else None
    return asyncio.run(_report(settings, recorder))
