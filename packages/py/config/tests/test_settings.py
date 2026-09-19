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
    monkeypatch.setenv("GRIDCREW_ENV", Environment.PRODUCTION.value)
    monkeypatch.delenv("GRIDCREW_ENABLE_SMOKE_ENDPOINT", raising=False)

    assert load_settings().smoke_endpoint_enabled is False


def test_explicit_production_smoke_setting_is_honored(monkeypatch: pytest.MonkeyPatch) -> None:
    required_environment(monkeypatch)
    monkeypatch.setenv("GRIDCREW_ENV", Environment.PRODUCTION.value)
    monkeypatch.setenv("GRIDCREW_ENABLE_SMOKE_ENDPOINT", "true")

    assert load_settings().smoke_endpoint_enabled is True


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
