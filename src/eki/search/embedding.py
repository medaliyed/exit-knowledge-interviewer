"""Optional semantic embeddings behind the existing redacted-text boundary."""

import hashlib
import json
import math
from collections.abc import Sequence
from typing import Protocol
from uuid import UUID, uuid4

from eki.audit import AuditDetails, AuditRecorder
from eki.config import EmbeddingRole, Settings, configured_model, work_domains
from eki.ingest.embedding import Embedder, HashingEmbedder
from eki.ingest.redaction import RedactedText, redact
from eki.llm import ModelError, http_status
from eki.llm.litellm_model import Endpoint, _litellm
from eki.llm.providers import endpoint as role_endpoint
from eki.llm.providers import timeout_seconds


class SearchEmbedder(Embedder, Protocol):
    name: str


def checked_vectors(vectors: list[list[float]], count: int) -> list[list[float]]:
    if len(vectors) != count or any(
        len(v) != 256 or any(not math.isfinite(x) for x in v) for v in vectors
    ):
        raise ModelError("embedding provider returned invalid vectors")
    return vectors


def embedding_identity(model: str, endpoint: Endpoint) -> str:
    """The vector space an index belongs to: the model and where it is served.

    The provider's default deployment keeps the identity used since before
    endpoints were configurable. A custom endpoint or API version adds a digest
    of the two, so the same model name served elsewhere never shares vectors.
    The identity holds no endpoint text and no credential: rotating a key or
    changing a timeout leaves it unchanged.
    """
    if not endpoint.custom:
        return f"litellm:{model}:256"
    where = json.dumps([endpoint.api_base, endpoint.api_version]).encode()
    return f"litellm+{hashlib.blake2b(where, digest_size=8).hexdigest()}:{model}:256"


class LiteLLMEmbedder:
    dimensions = 256

    def __init__(
        self,
        model: str,
        timeout: float,
        domains: frozenset[str],
        endpoint: Endpoint | None = None,
    ) -> None:
        self.model, self.timeout, self.domains = model, timeout, domains
        self.endpoint = endpoint or Endpoint()
        self.name = embedding_identity(model, self.endpoint)

    def embed(self, texts: Sequence[RedactedText]) -> list[list[float]]:
        if not texts:
            return []
        litellm = _litellm()
        connection = self.endpoint.arguments()
        try:
            response = litellm.embedding(
                model=self.model,
                input=[str(redact(t, work_email_domains=self.domains).text) for t in texts],
                dimensions=256,
                timeout=self.timeout,
                encoding_format="float",
                # One audited attempt is one provider request.
                max_retries=0,
                **connection,
            )
            data = sorted(response.data, key=lambda item: item["index"])
            if [item["index"] for item in data] != list(range(len(texts))):
                raise ValueError
            vectors = [[float(x) for x in item["embedding"]] for item in data]
            return checked_vectors(vectors, len(texts))
        except Exception as error:
            raise ModelError(
                f"embedding provider failed or returned invalid vectors{http_status(error)}"
            ) from None


class AuditedEmbedder:
    def __init__(
        self,
        inner: SearchEmbedder,
        recorder: AuditRecorder,
        run_ids: tuple[UUID, ...] | None = None,
    ) -> None:
        self.inner, self.recorder = inner, recorder
        self.run_ids = run_ids
        self.name, self.dimensions = inner.name, inner.dimensions

    def embed(self, texts: Sequence[RedactedText]) -> list[list[float]]:
        if not texts:
            return []
        call_id = uuid4()
        details = AuditDetails(operation="embedding", model_name=self.name, count=len(texts))
        self.recorder.record("model", "started", details, call_id=call_id, run_ids=self.run_ids)
        try:
            result = self.inner.embed(texts)
        except BaseException:
            self.recorder.record("model", "failed", details, call_id=call_id, run_ids=self.run_ids)
            raise
        self.recorder.record("model", "completed", details, call_id=call_id, run_ids=self.run_ids)
        return result


def litellm_embedder(settings: Settings, role: EmbeddingRole) -> LiteLLMEmbedder | None:
    """The role's provider embedder as configured, or ``None`` when no model is named."""
    model = configured_model(settings, role)
    if not model:
        return None
    return LiteLLMEmbedder(
        model,
        timeout_seconds(settings, role),
        work_domains(settings),
        role_endpoint(settings, role),
    )


def build_embedder(settings: Settings) -> SearchEmbedder:
    embedder = litellm_embedder(settings, "embedding")
    if embedder is None:
        return HashingEmbedder()
    return AuditedEmbedder(embedder, AuditRecorder(settings.database_url.get_secret_value()))
