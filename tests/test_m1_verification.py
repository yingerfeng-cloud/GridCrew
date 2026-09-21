from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.generate_m1_verification_env import generate
from scripts.verification_support import (
    VerificationConfigurationError,
    jwt_subject,
    load_env_file,
    merged_environment,
)
from scripts.verify_m1 import (
    REQUIRED_RUNNING_SERVICES,
    REQUIRED_SECRETS,
    bootstrap_local_identity,
    require_services,
    static_check_environment,
    validate_environment,
)

ROOT = Path(__file__).resolve().parents[1]


def _token(payload: dict[str, str]) -> str:
    encoded = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
    return f"header.{encoded}.signature"


def test_environment_loader_and_token_subject_are_strict(tmp_path: Path) -> None:
    environment = tmp_path / "verification.env"
    environment.write_text("SAFE=value\nQUOTED='local value'\n", encoding="utf-8")
    assert load_env_file(environment) == {"SAFE": "value", "QUOTED": "local value"}
    assert jwt_subject(_token({"sub": "service-subject"})) == "service-subject"

    environment.write_text("export UNSAFE=value\n", encoding="utf-8")
    with pytest.raises(VerificationConfigurationError, match="unsupported environment syntax"):
        load_env_file(environment)
    with pytest.raises(VerificationConfigurationError, match="valid subject"):
        jwt_subject("not-a-jwt")

    loopback_environment = merged_environment({"NO_PROXY": "internal.example"})
    assert loopback_environment["NO_PROXY"].startswith("127.0.0.1,localhost,::1,")
    assert loopback_environment["no_proxy"].startswith("127.0.0.1,localhost,::1")


def test_generator_creates_an_owned_non_placeholder_environment(tmp_path: Path) -> None:
    output = tmp_path / "m1.env"
    generate(
        output=output,
        project_name="gridcrew-m1-test",
        postgres_port=15432,
        postgres_image=None,
        temporal_server_image=None,
        temporal_admin_tools_image=None,
        temporal_ui_image=None,
        postgres_client_image=None,
    )
    values = load_env_file(output)
    assert values["GRIDCREW_COMPOSE_PROJECT_NAME"] == "gridcrew-m1-test"
    assert values["GRIDCREW_COMPOSE_NETWORK_NAME"] == "gridcrew-m1-test-net"
    assert values["GRIDCREW_POSTGRES_PORT"] == "15432"
    assert values["GRIDCREW_LOCAL_TENANT_ID"] == "ad104a6e-62b5-5382-b8d9-68acd5bf958c"
    assert not any("change-me" in value for value in values.values())
    assert output.stat().st_mode & 0o777 == 0o600


def test_verifier_rejects_default_or_placeholder_projects(tmp_path: Path) -> None:
    env_file = tmp_path / "m1.env"
    values = {name: "generated-value" for name in REQUIRED_SECRETS}
    values.update(
        {
            "GRIDCREW_COMPOSE_PROJECT_NAME": "gridcrew-m1-acceptance",
            "GRIDCREW_POSTGRES_PORT": "15432",
        }
    )
    assert validate_environment(env_file, values) == ("gridcrew-m1-acceptance", 15432)

    with pytest.raises(VerificationConfigurationError, match="dedicated"):
        validate_environment(env_file, {**values, "GRIDCREW_COMPOSE_PROJECT_NAME": "gridcrew"})
    with pytest.raises(VerificationConfigurationError, match="placeholder"):
        validate_environment(
            env_file,
            {**values, "GRIDCREW_POSTGRES_PASSWORD": "change-me"},
        )


def test_environment_generator_is_directly_executable(tmp_path: Path) -> None:
    output = tmp_path / "direct.env"
    completed = subprocess.run(  # noqa: S603 - fixed local test command
        [
            sys.executable,
            "scripts/generate_m1_verification_env.py",
            "--output",
            str(output),
            "--project-name",
            "gridcrew-m1-direct",
            "--postgres-port",
            "15432",
        ],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0, completed.stderr
    assert load_env_file(output)["GRIDCREW_COMPOSE_PROJECT_NAME"] == "gridcrew-m1-direct"


def test_service_preflight_uses_jaeger_root_not_empty_services_api(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    endpoints: list[str] = []
    monkeypatch.setattr(
        "scripts.verify_m1.compose",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="\n".join(sorted(REQUIRED_RUNNING_SERVICES)),
            stderr="",
        ),
    )
    monkeypatch.setattr("scripts.verify_m1.require_http_ok", endpoints.append)

    require_services(tmp_path / "ignored.env")

    assert "http://127.0.0.1:16686/" in endpoints
    assert "http://127.0.0.1:16686/api/services" not in endpoints


def test_static_gate_does_not_inherit_runtime_gridcrew_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GRIDCREW_ENABLE_SMOKE_ENDPOINT", "true")
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", "sensitive-runtime-value")
    monkeypatch.setenv("PATH", "/trusted-tools")

    environment = static_check_environment()

    assert environment["PATH"] == "/trusted-tools"
    assert not any(name.startswith("GRIDCREW_") for name in environment)


def test_identity_bootstrap_explicitly_enables_only_the_test_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed: dict[str, str] = {}

    def capture(
        _label: str, _command: list[str], *, environment: dict[str, str] | None = None
    ) -> None:
        assert environment is not None
        executed.update(environment)

    monkeypatch.setattr("scripts.verify_m1.run", capture)
    bootstrap_local_identity(
        {"GRIDCREW_POSTGRES_PASSWORD": "generated", "PATH": "/trusted-tools"},
        _token({"sub": "service-subject"}),
        15432,
    )

    assert executed["GRIDCREW_ENV"] == "test"
    assert executed["GRIDCREW_OIDC_ENABLE_TEST_PROVIDER"] == "true"
    assert executed["GRIDCREW_OIDC_PROVIDER_MODE"] == "test-start-dev"
