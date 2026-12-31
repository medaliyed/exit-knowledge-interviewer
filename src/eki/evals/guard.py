"""Consent for live model calls from tests and graded runs.

A live test or a graded run calls a model only when the operator opted in from
the process environment: by exporting one of the provider credentials below,
or, for a keyless local endpoint or a credential under a custom variable name,
by exporting ``EKI_LIVE_OPT_IN=1``. A ``.env`` entry alone is never consent.
"""

import os

PROVIDER_KEYS = (
    "GROQ_API_KEY",
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "MISTRAL_API_KEY",
    "AZURE_API_KEY",
    "COHERE_API_KEY",
    "AWS_SECRET_ACCESS_KEY",
)


LIVE_OPT_IN = "EKI_LIVE_OPT_IN"


def has_provider_key() -> bool:
    return any(os.environ.get(key) for key in PROVIDER_KEYS)


def opted_in() -> bool:
    """True when the process environment itself authorizes live model calls."""
    return has_provider_key() or os.environ.get(LIVE_OPT_IN) == "1"
