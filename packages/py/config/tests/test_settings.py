from __future__ import annotations

from collections.abc import Iterator

import pytest
from gridcrew_config import Environment, Settings, load_settings
from pydantic import ValidationError


@pytest.fixture(autouse=True)
def clear_settings_cache() -> Iterator[None]:
    load_settings.cache_clear()
    yield
    load_settings.cache_clear()


def required_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", "postgresql+asyncpg://user:secret@db/app")
    monkeypatch.setenv("GRIDCREW_S3_ACCESS_KEY", "access-secret")
    monkeypatch.setenv("GRIDCREW_S3_SECRET_KEY", "storage-secret")


def production_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    base_url = "https://gridcrew.example"
    monkeypatch.setenv("GRIDCREW_OIDC_CLIENT_SECRET", "client-secret")
    monkeypatch.setenv("GRIDCREW_OIDC_ISSUER", f"{base_url}/realms/gridcrew")
    monkeypatch.setenv("GRIDCREW_OIDC_AUTHORIZATION_ENDPOINT", f"{base_url}/oidc/auth")
    monkeypatch.setenv("GRIDCREW_OIDC_TOKEN_ENDPOINT", f"{base_url}/oidc/token")
    monkeypatch.setenv("GRIDCREW_OIDC_JWKS_URI", f"{base_url}/oidc/certs")
    monkeypatch.setenv("GRIDCREW_OIDC_END_SESSION_ENDPOINT", f"{base_url}/oidc/logout")
    monkeypatch.setenv("GRIDCREW_API_PUBLIC_BASE_URL", base_url)
    monkeypatch.setenv("GRIDCREW_WEB_BASE_URL", base_url)
    monkeypatch.setenv("GRIDCREW_CORS_ORIGINS", base_url)


def test_settings_redact_secrets_and_parse_cors(monkeypatch: pytest.MonkeyPatch) -> None:
    required_environment(monkeypatch)
    monkeypatch.setenv("GRIDCREW_CORS_ORIGINS", "https://one.example, https://two.example")

    settings = load_settings()

    rendered = repr(settings)
    assert "postgresql" not in rendered
    assert "access-secret" not in rendered
    assert "storage-secret" not in rendered
    assert settings.cors_origin_list == ["https://one.example", "https://two.example"]


def test_production_disables_smoke_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    required_environment(monkeypatch)
    production_environment(monkeypatch)
    monkeypatch.setenv("GRIDCREW_ENV", Environment.PRODUCTION.value)
    monkeypatch.delenv("GRIDCREW_ENABLE_SMOKE_ENDPOINT", raising=False)

    assert load_settings().smoke_endpoint_enabled is False


def test_production_rejects_dangerous_auth_and_smoke_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    required_environment(monkeypatch)
    monkeypatch.setenv("GRIDCREW_ENV", Environment.PRODUCTION.value)
    monkeypatch.setenv("GRIDCREW_ENABLE_SMOKE_ENDPOINT", "true")

    with pytest.raises(ValidationError, match="smoke endpoint"):
        load_settings()


def test_production_requires_https_and_oidc_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    required_environment(monkeypatch)
    monkeypatch.setenv("GRIDCREW_ENV", Environment.PRODUCTION.value)

    with pytest.raises(ValidationError, match="OIDC client secret"):
        load_settings()


def test_production_rejects_start_dev_identity_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    required_environment(monkeypatch)
    production_environment(monkeypatch)
    monkeypatch.setenv("GRIDCREW_ENV", Environment.PRODUCTION.value)
    monkeypatch.setenv("GRIDCREW_OIDC_PROVIDER_MODE", "test-start-dev")

    with pytest.raises(ValidationError, match="start-dev"):
        load_settings()


def test_rejects_symmetric_oidc_algorithms(monkeypatch: pytest.MonkeyPatch) -> None:
    required_environment(monkeypatch)
    monkeypatch.setenv("GRIDCREW_OIDC_ALLOWED_ALGORITHMS", "RS256,HS256")

    with pytest.raises(ValidationError, match="asymmetric"):
        load_settings()


def test_event_publisher_backoff_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    required_environment(monkeypatch)
    monkeypatch.setenv("GRIDCREW_EVENT_PUBLISHER_BASE_BACKOFF_SECONDS", "10")
    monkeypatch.setenv("GRIDCREW_EVENT_PUBLISHER_MAX_BACKOFF_SECONDS", "5")

    with pytest.raises(ValidationError, match="max backoff"):
        load_settings()


@pytest.mark.parametrize(
    "field,value",
    [
        ("execution_observation_interval_seconds", 0),
        ("execution_observation_interval_seconds", 61),
        ("execution_observation_max_runs", 0),
        ("execution_observation_max_runs", 2049),
        ("execution_observation_max_schedules", 0),
        ("execution_observation_max_schedules", 257),
    ],
)
def test_execution_observation_config_has_bounded_read_cost(field: str, value: int) -> None:
    with pytest.raises(ValidationError):
        Settings.model_validate(
            {
                "database_url": "postgresql+asyncpg://unit/unit",
                "s3_access_key": "unit",
                "s3_secret_key": "unit",
                field: value,
            }
        )


def test_missing_required_settings_are_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    for key in (
        "GRIDCREW_DATABASE_URL",
        "GRIDCREW_S3_ACCESS_KEY",
        "GRIDCREW_S3_SECRET_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None)  # type: ignore[call-arg]

    missing = {item["loc"] for item in error.value.errors() if item["type"] == "missing"}
    assert missing == {("database_url",), ("s3_access_key",), ("s3_secret_key",)}


@pytest.mark.parametrize(
    "invalid",
    [
        {"worker_health_port": "s6-synthetic-protected-setting"},
        {"env": "production"},
        {"cors_origins": "*"},
    ],
)
def test_startup_validation_keeps_reason_but_never_renders_environment_values(
    invalid: dict[str, str],
) -> None:
    marker = "s6-synthetic-protected-setting"
    with pytest.raises(ValidationError) as refused:
        Settings.model_validate(
            {
                "database_url": "postgresql+asyncpg://user:" + marker + "@db/app",
                "s3_access_key": marker,
                "s3_secret_key": marker,
                **invalid,
            }
        )
    message = str(refused.value)
    assert marker not in message and "input_value" not in message
    assert "validation error" in message


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("GRIDCREW_WORKER_HEALTH_PORT", "0"),
        ("GRIDCREW_WORKER_HEALTH_PROBE_INTERVAL_SECONDS", "31"),
        ("GRIDCREW_WORKER_MAX_WORKFLOW_TASKS", "65"),
        ("GRIDCREW_WORKER_MAX_ACTIVITIES", "0"),
        ("GRIDCREW_WORKER_MAX_CACHED_WORKFLOWS", "2049"),
    ],
)
def test_worker_limits_and_health_are_bounded(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    required_environment(monkeypatch)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        load_settings()
