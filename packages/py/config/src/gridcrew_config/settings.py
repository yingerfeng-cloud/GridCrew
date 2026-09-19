"""Environment-only service settings with safe secret representation."""

from __future__ import annotations

import os
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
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
    )

    env: Environment = Environment.DEVELOPMENT
    service_name: str = "gridcrew-api"
    log_level: str = "INFO"
    database_url: SecretStr = Field(repr=False)
    temporal_address: str = "127.0.0.1:7233"
    temporal_namespace: str = "default"
    temporal_api_key: SecretStr | None = Field(default=None, repr=False)
    s3_endpoint: str = "http://127.0.0.1:8333"
    s3_access_key: SecretStr = Field(repr=False)
    s3_secret_key: SecretStr = Field(repr=False)
    s3_bucket: str = "gridcrew-local"
    otel_exporter_otlp_endpoint: str = "http://127.0.0.1:4317"
    cors_origins: str = "http://127.0.0.1:5173"
    enable_smoke_endpoint: bool | None = None

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value: str) -> str:
        normalized = value.upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("must be a standard Python log level")
        return normalized

    @property
    def smoke_endpoint_enabled(self) -> bool:
        if self.enable_smoke_endpoint is not None:
            return self.enable_smoke_endpoint
        return self.env is not Environment.PRODUCTION

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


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
