"""Application settings.

Every value comes from an ``EKI_``-prefixed environment variable (or the local
``.env`` file). Nothing secret has a default, and secrets are held as
``SecretStr`` so they never appear in logs, reprs or JSON dumps.
"""

import json
import re
from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from pathlib import Path
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

ModelRole = Literal["interviewer", "drafter", "answerer", "embedding", "artifact_embedding"]
ChatRole = Literal["interviewer", "drafter", "answerer"]
EmbeddingRole = Literal["embedding", "artifact_embedding"]
MODEL_ROLES: tuple[ModelRole, ...] = get_args(ModelRole)
CHAT_ROLES: tuple[ChatRole, ...] = get_args(ChatRole)

_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_API_VERSION = re.compile(r"[A-Za-z0-9._-]{1,64}")


class RoleOptions(BaseModel):
    """How one model role reaches its provider. Absent fields keep the defaults.

    A credential is named by the environment variable that holds it; its value is
    never part of the settings.
    """

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    api_base: str | None = None
    api_key_env: str | None = None
    api_version: str | None = None
    timeout_seconds: float | None = Field(default=None, gt=0)
    max_tokens: StrictInt | None = Field(default=None, gt=0)
    """Chat roles only."""

    @field_validator("api_base")
    @classmethod
    def http_endpoint(cls, value: str | None) -> str | None:
        if value is None:
            return None
        url = urlsplit(value)
        try:
            port = url.port
        except ValueError:
            raise ValueError("invalid") from None
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.query
            or url.fragment
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError("invalid")
        return value.rstrip("/")

    @field_validator("api_key_env")
    @classmethod
    def variable_name(cls, value: str | None) -> str | None:
        if value is not None and not _ENV_NAME.fullmatch(value):
            raise ValueError("invalid")
        return value

    @field_validator("api_version")
    @classmethod
    def version_label(cls, value: str | None) -> str | None:
        if value is not None and not _API_VERSION.fullmatch(value):
            raise ValueError("invalid")
        return value


def parse_model_options(raw: str) -> dict[ModelRole, RoleOptions]:
    """``EKI_MODEL_OPTIONS`` as typed options per role.

    Errors name the role and option only. A submitted value is never repeated: an
    operator who pastes a key into the wrong place must not see it in a log.
    """
    if not raw.strip():
        return {}
    try:
        data: Any = json.loads(raw)
    except ValueError:
        raise ValueError("EKI_MODEL_OPTIONS must be a JSON object keyed by model role") from None
    if not isinstance(data, dict):
        raise ValueError("EKI_MODEL_OPTIONS must be a JSON object keyed by model role")
    options: dict[ModelRole, RoleOptions] = {}
    for role in data:
        if role not in MODEL_ROLES:
            raise ValueError("EKI_MODEL_OPTIONS has an unknown role; use " + ", ".join(MODEL_ROLES))
    for role in MODEL_ROLES:
        if role not in data:
            continue
        if not isinstance(data[role], dict):
            raise ValueError(f"EKI_MODEL_OPTIONS: {role} must be a JSON object of options")
        try:
            parsed = RoleOptions.model_validate(data[role])
        except ValidationError as error:
            first = error.errors(include_input=False, include_url=False)[0]
            name = str(first["loc"][0]) if first["loc"] else "options"
            if first["type"] == "extra_forbidden":
                allowed = ", ".join(RoleOptions.model_fields)
                raise ValueError(
                    f"EKI_MODEL_OPTIONS: {role} has an unknown option; use {allowed}. "
                    "Credentials are named with api_key_env, never written inline"
                ) from None
            raise ValueError(f"EKI_MODEL_OPTIONS: {role}.{name} is not valid") from None
        if parsed.max_tokens is not None and role not in CHAT_ROLES:
            raise ValueError(f"EKI_MODEL_OPTIONS: {role}.max_tokens applies to chat roles only")
        options[role] = parsed
    return options


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="EKI_",
        env_file=".env",
        env_file_encoding="utf-8",
        # .env is shared with Docker Compose, so it holds keys that are not ours.
        extra="ignore",
        # A validation error names the setting; it never repeats the values supplied.
        hide_input_in_errors=True,
    )

    api_tokens: SecretStr = SecretStr("[]")
    api_token: SecretStr | None = None

    env: Literal["dev", "test", "prod"] = "dev"
    public_origin: str = "http://localhost:8000"
    session_cookie_secure: bool = True
    session_idle_hours: float = Field(default=8, gt=0, le=168)
    session_max_days: float = Field(default=7, gt=0, le=365)
    trusted_proxies: str = ""
    """Comma-separated proxy addresses or networks whose X-Forwarded-For is believed.
    Empty (default): the connecting address is the client, even if it is a proxy."""
    database_url: SecretStr
    langfuse_host: str = "http://localhost:3000"
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None

    # The expert being interviewed and where their source data lives (used by the `eki` CLI).
    expert_name: str | None = None
    expert_email: str | None = None
    work_email_domains: str = "example.com"
    """Comma separated. Email addresses on these domains are kept; all others are redacted."""
    source_dir: Path | None = None

    # Models, reached through LiteLLM. No default on purpose: the choice is the operator's.
    # The provider key is read by LiteLLM from the provider's own variable, never from here.
    search_min_similarity: float = Field(default=0.18, ge=0, le=1)
    model_answerer: str | None = None
    model_embedding: str | None = None
    model_artifact_embedding: str | None = None
    model_interviewer: str | None = None
    model_drafter: str | None = None
    model_timeout_seconds: float = 60.0
    model_options: SecretStr = SecretStr("")
    """JSON object keyed by model role; see ``RoleOptions``. Held masked so a
    misplaced inline credential cannot reach a log or repr."""

    @model_validator(mode="after")
    def validate_session_configuration(self) -> "Settings":
        origin = urlsplit(self.public_origin)
        try:
            port = origin.port
        except ValueError:
            raise ValueError("EKI_PUBLIC_ORIGIN must be a valid HTTP origin") from None
        if (
            origin.scheme not in ("http", "https")
            or not origin.hostname
            or origin.username is not None
            or origin.password is not None
            or origin.path not in ("", "/")
            or origin.query
            or origin.fragment
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise ValueError("EKI_PUBLIC_ORIGIN must be a valid HTTP origin")
        self.public_origin = self.public_origin.rstrip("/")
        if self.env == "prod" and (not self.session_cookie_secure or origin.scheme != "https"):
            raise ValueError("production sessions require HTTPS and secure cookies")
        try:
            proxy_networks(self)
        except ValueError:
            raise ValueError("EKI_TRUSTED_PROXIES must list IP addresses or networks") from None
        parse_model_options(self.model_options.get_secret_value())
        return self


class ConfigError(Exception):
    """A setting needed for this command is missing."""


@lru_cache
def get_settings() -> Settings:
    return Settings()


def proxy_networks(settings: Settings) -> tuple[IPv4Network | IPv6Network, ...]:
    return tuple(
        ip_network(item.strip()) for item in settings.trusted_proxies.split(",") if item.strip()
    )


def work_domains(settings: Settings) -> frozenset[str]:
    return frozenset(d.strip().lower() for d in settings.work_email_domains.split(",") if d.strip())


def configured_model(settings: Settings, role: ModelRole) -> str | None:
    """The LiteLLM model name set for a role, or ``None``."""
    name: str | None = getattr(settings, f"model_{role}")
    return name or None


def model_name(settings: Settings, role: ModelRole) -> str:
    """The configured model for a role. Raises ``ConfigError`` when it is not set."""
    name = configured_model(settings, role)
    if not name:
        raise ConfigError(f"EKI_MODEL_{role.upper()} is not set (a LiteLLM model name)")
    return name


def model_options(settings: Settings, role: ModelRole) -> RoleOptions:
    """The role's options from ``EKI_MODEL_OPTIONS``; defaults when it has none."""
    return parse_model_options(settings.model_options.get_secret_value()).get(role, RoleOptions())
