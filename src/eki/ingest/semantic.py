"""Artifact embedding configuration; each query uses the run's recorded model."""

from uuid import UUID

import psycopg

from eki.audit import AuditRecorder
from eki.config import Settings, work_domains
from eki.ingest.embedding import HashingEmbedder
from eki.ingest.index import recorded_model
from eki.llm import ModelError
from eki.search.embedding import (
    AuditedEmbedder,
    LiteLLMEmbedder,
    SearchEmbedder,
    litellm_embedder,
)


def configured(
    settings: Settings, *, run_id: UUID | None = None, identity: str | None = None
) -> SearchEmbedder:
    """The embedder for new indexing, or the one a saved ``identity`` was built with.

    A query must use the vector space its index was built in. A saved identity
    therefore resolves to the matching configured deployment, to the provider's
    default deployment for an identity saved without a custom endpoint, or to an
    error. It never falls back to a different deployment of the same model name.
    """
    if identity == HashingEmbedder.name:
        return HashingEmbedder()
    embedder = litellm_embedder(settings, "artifact_embedding")
    if identity is not None and (embedder is None or embedder.name != identity):
        if identity.startswith("litellm+"):
            raise ModelError(
                "artifact index was built with a custom embedding deployment that is not "
                "configured; restore its EKI_MODEL_ARTIFACT_EMBEDDING and EKI_MODEL_OPTIONS "
                "or run eki reindex-artifacts"
            )
        if not identity.startswith("litellm:") or not identity.endswith(":256"):
            raise ModelError("artifact index uses an unsupported model identity")
        model = identity[len("litellm:") : -len(":256")]
        embedder = LiteLLMEmbedder(model, settings.model_timeout_seconds, work_domains(settings))
    if embedder is None:
        return HashingEmbedder()
    return AuditedEmbedder(
        embedder,
        AuditRecorder(settings.database_url.get_secret_value()),
        run_ids=None if run_id is None else (run_id,),
    )


def for_run(conn: psycopg.Connection, run_id: UUID, settings: Settings) -> SearchEmbedder:
    identity = recorded_model(conn, run_id)
    if identity is None:
        raise ModelError("artifact run not found")
    return configured(settings, run_id=run_id, identity=identity)
