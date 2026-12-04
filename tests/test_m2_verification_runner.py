"""Software checks for private output, fresh ownership and complete actual result gating."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import m2_verification_runner as runner
from scripts.m2_verification_scope import VERIFICATION_PROJECT


def stack_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> runner.SourceStack:
    directory = tmp_path / "gridcrew-m2-verify-test"
    directory.mkdir(mode=0o700)
    monkeypatch.setattr(
        "scripts.m2_verification_runner.tempfile.mkdtemp", lambda **_: str(directory)
    )
    return runner.SourceStack()


def test_resource_inventory_inspects_containers_volumes_and_networks_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "docker_inventory", lambda: {"c1": {"id": "c1"}})

    def inspect(command: list[str], **_: Any) -> bytes:
        kind = command[1]
        if command[2] == "ls":
            return b"v1\n" if kind == "volume" else b"n1\n"
        template = command[4]
        assert ".Config.Env" not in template and ".Options" not in template
        return json.dumps(
            {"name": "v1", "project": None, "driver": "local"}
            if kind == "volume"
            else {
                "name": "net1",
                "id": "n1",
                "project": None,
                "driver": "bridge",
                "subnets": [],
                "containers": {},
            }
        ).encode()

    monkeypatch.setattr("scripts.m2_verification_runner.subprocess.check_output", inspect)
    inventory = runner.docker_resource_inventory()
    assert set(inventory) == {"containers", "volumes", "networks"}
    assert set(inventory["containers"]) == {"c1"}
    assert set(inventory["volumes"]) == {"v1"}
    assert set(inventory["networks"]) == {"n1"}


@pytest.mark.parametrize("kind", ["containers", "volumes", "networks"])
@pytest.mark.parametrize("change", ["missing", "modified", "leaked"])
def test_final_resource_gate_refuses_loss_mutation_and_new_leaks(
    monkeypatch: pytest.MonkeyPatch, kind: str, change: str
) -> None:
    before = {
        name: {"original": {"name": "unchanged"}} for name in ("containers", "volumes", "networks")
    }
    after = {name: dict(rows) for name, rows in before.items()}
    if change == "missing":
        after[kind].clear()
    elif change == "modified":
        after[kind]["original"] = {"name": "recreated"}
    else:
        after[kind]["leaked"] = {"name": "new"}
    monkeypatch.setattr(runner, "docker_resource_inventory", lambda: after)
    with pytest.raises(RuntimeError, match="inventory changed"):
        runner.verify_preexisting_resources(before)


def test_final_resource_gate_requires_complete_snapshot_and_accepts_exact_match(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before: dict[str, Any] = {"containers": {}, "volumes": {}, "networks": {}}
    monkeypatch.setattr(runner, "docker_resource_inventory", lambda: before)
    runner.verify_preexisting_resources(before)
    with pytest.raises(RuntimeError, match="complete before inventory"):
        runner.verify_preexisting_resources({"containers": {}})


def test_source_always_mints_new_private_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GRIDCREW_COMPOSE_PROJECT_NAME", "gridcrew-m1-round3a")
    monkeypatch.setenv("GRIDCREW_INTEGRATION_BEARER_TOKEN", "foreign-identity")
    monkeypatch.setenv("GRIDCREW_TEST_UNRELATED", "foreign-fixture")
    stack = stack_at(tmp_path, monkeypatch)
    assert VERIFICATION_PROJECT.fullmatch(stack.project)
    assert stack.configured["GRIDCREW_COMPOSE_PROJECT_NAME"] == stack.project
    keycloak_port = stack.configured["GRIDCREW_M2_DR_KEYCLOAK_PORT"]
    assert keycloak_port != "8081"
    assert stack.configured["GRIDCREW_OIDC_ISSUER"] == (
        f"http://127.0.0.1:{keycloak_port}/realms/gridcrew-local"
    )
    monkeypatch.setattr(
        "scripts.m2_verification_runner.service_access_token", lambda *_, **__: "token"
    )
    assert stack.environment()["GRIDCREW_TEST_KEYCLOAK_URL"] == (
        f"http://127.0.0.1:{keycloak_port}"
    )
    assert "foreign" not in stack.environment()["GRIDCREW_INTEGRATION_BEARER_TOKEN"]
    assert "GRIDCREW_TEST_UNRELATED" not in stack.environment()
    for name, environment_key, suffix in (
        ("GRIDCREW_M2_DR_OTLP_GRPC_PORT", "GRIDCREW_TEST_OTLP_ENDPOINT", ""),
        ("GRIDCREW_M2_DR_OTEL_METRICS_PORT", "GRIDCREW_TEST_OTEL_METRICS_URL", "/metrics"),
        ("GRIDCREW_M2_DR_JAEGER_PORT", "GRIDCREW_TEST_JAEGER_URL", ""),
    ):
        assert stack.environment()[environment_key] == (
            f"http://127.0.0.1:{stack.configured[name]}{suffix}"
        )
    assert stack.env_file.stat().st_mode & 0o777 == 0o600
    assert stack.directory.stat().st_mode & 0o777 == 0o700
    assert "change-me" not in stack.env_file.read_text()
    assert stack.created is False and stack.results == []


@pytest.mark.parametrize("occupied", ["container", "volume", "network"])
def test_preexisting_project_resources_fail_before_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, occupied: str
) -> None:
    stack = stack_at(tmp_path, monkeypatch)

    def inspect(command: list[str], **_: Any) -> bytes:
        assert command[0] == "docker"
        assert f"label=com.docker.compose.project={stack.project}" in command
        return b"existing-resource" if command[1] == occupied else b""

    monkeypatch.setattr("scripts.m2_verification_runner.subprocess.check_output", inspect)
    with pytest.raises(RuntimeError, match="no preexisting project resources"):
        stack.preflight()
    assert stack.created is False


def test_resume_refuses_missing_or_ambiguous_prerequisites(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = stack_at(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "scripts.m2_verification_runner.subprocess.check_output", lambda *_args, **_kwargs: b""
    )
    with pytest.raises(RuntimeError, match="service inventory differs"):
        runner.SourceStack.resume_prerequisites(stack.directory)
    stack.env_file.chmod(0o644)
    with pytest.raises(RuntimeError, match="owned private"):
        runner.SourceStack.resume_prerequisites(stack.directory)


def test_stopped_source_resume_refuses_partial_inventory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = stack_at(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "scripts.m2_verification_runner.subprocess.check_output", lambda *_args, **_kwargs: b""
    )
    with pytest.raises(RuntimeError, match="service inventory differs"):
        runner.SourceStack.resume_stopped_source(stack.directory)


def test_preflight_checks_the_owned_identity_port_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = stack_at(tmp_path, monkeypatch)
    checked: list[int] = []
    monkeypatch.setattr(
        "scripts.m2_verification_runner.subprocess.check_output", lambda *_args, **_kwargs: b""
    )
    monkeypatch.setattr("scripts.m2_verification_runner.require_free_ports", checked.extend)
    stack.preflight()
    assert int(stack.configured["GRIDCREW_M2_DR_KEYCLOAK_PORT"]) in checked
    assert 8000 in checked and 5173 in checked


@pytest.mark.parametrize("ports", [[8000, 8000], [80], [65536]])
def test_invalid_or_duplicate_ports_fail_without_bind(ports: list[int]) -> None:
    with pytest.raises(RuntimeError, match="unique and unprivileged"):
        runner.require_free_ports(ports)


def test_actual_child_output_stays_private_and_cannot_be_overwritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    stack = stack_at(tmp_path, monkeypatch)
    command = [sys.executable, "-c", "print('private-output-marker')"]
    stack.run("software-output", command, environment=dict(os.environ))
    assert "private-output-marker" not in capsys.readouterr().out
    log = stack.directory / "software-output.log"
    assert log.stat().st_mode & 0o777 == 0o600
    assert log.read_text().strip() == "private-output-marker"
    assert stack.results[0]["exit_code"] == 0
    with pytest.raises(FileExistsError):
        stack.run("software-output", command, environment=dict(os.environ))


def test_timed_out_gate_is_recorded_and_cannot_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = stack_at(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="timed out"):
        stack.run(
            "software-timeout",
            [sys.executable, "-c", "import time; time.sleep(2)"],
            environment=dict(os.environ),
            timeout_seconds=1,
        )
    assert stack.results[0]["timed_out"] is True
    assert stack.results[0]["exit_code"] is None
    assert (stack.directory / "software-timeout.log").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("disable_autoload", [False, True])
def test_actual_software_pytest_invocation_records_complete_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, disable_autoload: bool
) -> None:
    if disable_autoload:
        monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "1")
    else:
        monkeypatch.delenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", raising=False)
    stack = stack_at(tmp_path, monkeypatch)
    result = stack.pytest(
        "software-result-probe",
        ["tests/test_m2_verification_scope.py"],
        environment={**os.environ, "PYTEST_ADDOPTS": "-k nonexistent"},
    )
    assert result["passed"] == 12 and result["unexpected"] == 0
    assert stack.results[0]["pytest"] == result
    assert (stack.directory / "software-result-probe.json").stat().st_mode & 0o777 == 0o600


def test_pytest_selection_cannot_hide_required_cases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = stack_at(tmp_path, monkeypatch)
    with pytest.raises(RuntimeError, match="registered group"):
        stack.pytest("empty", [], environment=dict(os.environ))
    with pytest.raises(RuntimeError, match="complete nonintegration"):
        stack.pytest(
            "hidden",
            [],
            environment=dict(os.environ),
            selection=["-k", "one_easy_test"],
        )


def test_browser_gate_records_actual_json_and_forbids_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stack = stack_at(tmp_path, monkeypatch)

    def browser(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        assert command[0].endswith("apps/web/node_modules/.bin/playwright")
        assert "--retries=0" in command
        assert "--forbid-only" in command
        assert "--fail-on-flaky-tests" in command
        kwargs["stdout"].write(
            json.dumps(
                {
                    "config": {"forbidOnly": True, "projects": [{"retries": 0}]},
                    "errors": [],
                    "stats": {"expected": 1, "skipped": 0, "unexpected": 0, "flaky": 0},
                    "suites": [
                        {
                            "file": "tests/e2e/m1-login.spec.ts",
                            "specs": [
                                {
                                    "title": "real login",
                                    "tests": [
                                        {
                                            "status": "expected",
                                            "expectedStatus": "passed",
                                            "results": [{"status": "passed"}],
                                        }
                                    ],
                                }
                            ],
                        }
                    ],
                }
            ).encode()
        )
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr("scripts.m2_verification_runner.subprocess.run", browser)
    result = stack.playwright(
        "browser-result-probe", ["m1-login.spec.ts"], environment=dict(os.environ)
    )
    assert result["passed"] == 1
    assert stack.results[0]["playwright"] == result
    assert (stack.directory / "browser-result-probe.json").stat().st_mode & 0o777 == 0o600
    with pytest.raises(RuntimeError, match="missing required spec"):
        stack.playwright("missing-spec", ["not-a-real.spec.ts"], environment=dict(os.environ))
