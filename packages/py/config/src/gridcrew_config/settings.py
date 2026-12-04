"""Environment-only service settings with safe secret representation."""

from __future__ import annotations

import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """Settings shared by API and workers.

    The model never loads a dotenv file implicitly. ``load_settings`` opts into
    ``.env`` only outside production, keeping deployed services environment-only.
    """

    model_config = SettingsConfigDict(
        env_prefix="GRIDCREW_",
        case_sensitive=False,
        extra="ignore",
        validate_default=True,
        # Settings can fail before logging is configured. A default Python
        # traceback must not render the full environment input dictionary.
        hide_input_in_errors=True,
    )

    env: Environment = Environment.DEVELOPMENT
    service_name: str = "gridcrew-api"
    runtime_profile: Literal["core", "m3"] = "core"
    m3_first_business_approval: str | None = Field(default=None, repr=False, max_length=8192)
    m3_formal_first_business_approval: str | None = Field(default=None, repr=False, max_length=8192)
    log_level: str = "INFO"
    database_url: SecretStr = Field(repr=False)
    temporal_address: str = "127.0.0.1:7233"
    temporal_namespace: str = "default"
    temporal_worker_build_id: str = Field(
        default="gridcrew-m2-s6-compatible-v1",
        min_length=1,
        max_length=256,
        pattern="^[a-zA-Z0-9][a-zA-Z0-9._-]*$",
    )
    temporal_api_key: SecretStr | None = Field(default=None, repr=False)
    worker_health_port: int = Field(default=9101, ge=1, le=65535)
    worker_health_probe_interval_seconds: float = Field(default=5, ge=1, le=30)
    worker_max_workflow_tasks: int = Field(default=16, ge=1, le=64)
    worker_max_activities: int = Field(default=16, ge=1, le=64)
    worker_max_cached_workflows: int = Field(default=256, ge=1, le=2048)
    execution_observation_interval_seconds: float = Field(default=10, ge=1, le=60)
    execution_observation_max_runs: int = Field(default=512, ge=1, le=2048)
    execution_observation_max_schedules: int = Field(default=64, ge=1, le=256)
    s3_endpoint: str = "http://127.0.0.1:8333"
    s3_access_key: SecretStr = Field(repr=False)
    s3_secret_key: SecretStr = Field(repr=False)
    s3_bucket: str = "gridcrew-local"
    otel_exporter_otlp_endpoint: str = "http://127.0.0.1:4317"
    otel_prometheus_metrics_url: str | None = "http://127.0.0.1:8889/metrics"
    cors_origins: str = "http://127.0.0.1:5173"
    enable_smoke_endpoint: bool | None = None
    api_maintenance_mode: bool = False
    connector_target_manifest_path: Path | None = Field(default=None, repr=False)
    worker_collectors_path: Path | None = Field(default=None, repr=False)
    worker_runtime_path: Path | None = Field(default=None, repr=False)
    oidc_issuer: str = "http://127.0.0.1:8081/realms/gridcrew-local"
    oidc_authorization_endpoint: str = (
        "http://127.0.0.1:8081/realms/gridcrew-local/protocol/openid-connect/auth"
    )
    oidc_token_endpoint: str = (
        "http://keycloak:8080/realms/gridcrew-local/protocol/openid-connect/token"  # noqa: S105
    )
    oidc_jwks_uri: str = "http://keycloak:8080/realms/gridcrew-local/protocol/openid-connect/certs"
    oidc_end_session_endpoint: str | None = (
        "http://127.0.0.1:8081/realms/gridcrew-local/protocol/openid-connect/logout"
    )
    oidc_client_id: str = "gridcrew-web"
    oidc_client_secret: SecretStr | None = Field(default=None, repr=False)
    oidc_api_audience: str = "gridcrew-api"
    oidc_allowed_algorithms: str = "RS256"
    oidc_enable_test_provider: bool = False
    oidc_provider_mode: Literal["external", "test-start-dev"] = "external"
    api_public_base_url: str = "http://127.0.0.1:8000"
    web_base_url: str = "http://127.0.0.1:5173"
    session_cookie_name: str = "gridcrew_session"
    login_binding_cookie_name: str = "gridcrew_login_binding"
    login_transaction_ttl_seconds: int = Field(default=300, ge=60, le=600)
    session_idle_ttl_seconds: int = Field(default=1800, ge=300, le=3600)
    session_absolute_ttl_seconds: int = Field(default=28800, ge=3600, le=43200)
    oidc_jwks_cache_ttl_seconds: int = Field(default=300, ge=30, le=3600)
    oidc_http_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    oidc_clock_skew_seconds: int = Field(default=30, ge=0, le=120)
    event_publisher_poll_interval_seconds: float = Field(default=1.0, gt=0, le=60)
    event_publisher_batch_size: int = Field(default=50, ge=1, le=100)
    event_publisher_lease_seconds: int = Field(default=30, ge=1, le=300)
    event_publisher_max_attempts: int = Field(default=5, ge=1, le=20)
    event_publisher_base_backoff_seconds: float = Field(default=1.0, gt=0, le=300)
    event_publisher_max_backoff_seconds: float = Field(default=60.0, gt=0, le=3600)
    artifact_max_upload_bytes: int = Field(default=10 * 1024 * 1024, ge=1, le=100 * 1024 * 1024)

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        normalized = value.upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("must be a standard Python log level")
        return normalized

    @field_validator("oidc_issuer")
    @classmethod
    def normalize_oidc_issuer(cls, value: str) -> str:
        return value.rstrip("/")

    @field_validator("oidc_allowed_algorithms")
    @classmethod
    def validate_oidc_algorithms(cls, value: str) -> str:
        algorithms = [item.strip() for item in value.split(",") if item.strip()]
        if not algorithms or any(item == "none" or item.startswith("HS") for item in algorithms):
            raise ValueError("must contain only asymmetric signature algorithms")
        return ",".join(algorithms)

    @model_validator(mode="after")
    def enforce_security_boundaries(self) -> Settings:
        if self.session_idle_ttl_seconds > self.session_absolute_ttl_seconds:
            raise ValueError("session idle TTL cannot exceed absolute TTL")
        if self.event_publisher_max_backoff_seconds < self.event_publisher_base_backoff_seconds:
            raise ValueError("event publisher max backoff cannot be less than base backoff")
        if "*" in self.cors_origin_list:
            raise ValueError("wildcard CORS origins are not allowed")
        if self.env is Environment.PRODUCTION:
            if self.enable_smoke_endpoint:
                raise ValueError("the smoke endpoint cannot be enabled in production")
            if self.oidc_enable_test_provider:
                raise ValueError("the test identity provider cannot be enabled in production")
            if self.oidc_provider_mode != "external":
                raise ValueError("start-dev identity providers cannot be used in production")
            if self.oidc_client_secret is None:
                raise ValueError("OIDC client secret is required in production")
            secure_urls = [
                self.oidc_issuer,
                self.oidc_authorization_endpoint,
                self.oidc_token_endpoint,
                self.oidc_jwks_uri,
                self.api_public_base_url,
                self.web_base_url,
                *self.cors_origin_list,
            ]
            if self.oidc_end_session_endpoint:
                secure_urls.append(self.oidc_end_session_endpoint)
            if any(not value.startswith("https://") for value in secure_urls):
                raise ValueError("production identity, browser, and CORS URLs must use HTTPS")
        return self

    @property
    def smoke_endpoint_enabled(self) -> bool:
        if self.enable_smoke_endpoint is not None:
            return self.enable_smoke_endpoint
        return self.env is not Environment.PRODUCTION

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def oidc_algorithm_list(self) -> list[str]:
        return [item.strip() for item in self.oidc_allowed_algorithms.split(",") if item.strip()]

    @property
    def oidc_redirect_uri(self) -> str:
        return f"{self.api_public_base_url.rstrip('/')}/auth/callback"

    @property
    def secure_cookies(self) -> bool:
        return self.env is Environment.PRODUCTION


@lru_cache(maxsize=1)
def load_settings() -> Settings:
    """Load settings, using a local dotenv only for development and tests."""

    raw_environment = os.environ.get("GRIDCREW_ENV", Environment.DEVELOPMENT.value).lower()
    env_file: Path | None = None
    if raw_environment != Environment.PRODUCTION.value:
        candidate = Path(os.environ.get("GRIDCREW_ENV_FILE", ".env"))
        if candidate.is_file():
            env_file = candidate
    return Settings(_env_file=env_file)  # type: ignore[call-arg]
