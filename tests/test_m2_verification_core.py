"""The source subgate cannot omit any M0/M1/M2 path or claim final acceptance."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import m2_verification_core as core
from scripts.m2_verification_runner import APP_SERVICES, OBSERVABILITY_SERVICES, SourceStack


class FakeStack:
    project = "gridcrew-m2-verify-abcdef123456"
    env_file = Path("/private/source.env")

    def __init__(self) -> None:
        self.configured = {
            "GRIDCREW_POSTGRES_PASSWORD": "test-only",
            "GRIDCREW_POSTGRES_PORT": "25432",
        }
        self.calls: list[tuple[str, Any]] = []

    def start_prerequisites(self) -> None:
        self.calls.append(("prerequisites", None))

    def compose(self, *arguments: str) -> None:
        self.calls.append(("compose", arguments))

    def environment(self) -> dict[str, str]:
        self.calls.append(("environment", None))
        return {
            "GRIDCREW_COMPOSE_PROJECT_NAME": self.project,
            "GRIDCREW_INTEGRATION_BEARER_TOKEN": "test-only-token",
        }

    def run(self, label: str, command: list[str], *, environment: dict[str, str]) -> None:
        self.calls.append((label, (command, environment)))

    def pytest(
        self, label: str, files: tuple[str, ...], *, environment: dict[str, str]
    ) -> dict[str, int | str]:
        self.calls.append((label, (files, environment)))
        return {"group": label, "passed": 1}

    def playwright(
        self, label: str, specs: tuple[str, ...], *, environment: dict[str, str]
    ) -> dict[str, str]:
        self.calls.append((label, (specs, environment)))
        return {"group": label}

    def stop_app(self) -> None:
        self.calls.append(("stop-app", None))


def test_source_core_runs_every_required_group_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeStack()
    groups: dict[str, tuple[str, ...]] = {
        "platform": ("tests/integration/test_platform_smoke.py",),
        "execution": ("tests/integration/test_m2_task_delivery.py",),
        "execution_browser": ("tests/integration/test_m2_s7_task_browser.py",),
    }
    monkeypatch.setattr(core, "integration_groups", lambda _root: groups)
    monkeypatch.setattr(core, "jwt_subject", lambda _token: "owned-service-subject")
    result = core.source_core(cast(SourceStack, fake))
    assert list(result) == ["platform", "platform_browser", "execution", "execution_browser"]
    assert [label for label, _ in fake.calls] == [
        "compose",
        "prerequisites",
        "compose",
        "compose",
        "environment",
        "bootstrap-identity",
        "platform-integration",
        "platform-temporal-smoke",
        "platform-worker-recovery",
        "platform-browser",
        "stop-app",
        "execution-00-m2-task-delivery",
        "execution-browser-00-m2-s7-task-browser",
    ]
    assert fake.calls[0] == ("compose", ("build", *APP_SERVICES))
    assert fake.calls[2] == ("compose", ("run", "--rm", "--no-deps", "migrate"))
    assert fake.calls[3] == ("compose", ("up", "-d", "--wait", "--wait-timeout", "240"))
    bootstrap_command, bootstrap_environment = fake.calls[5][1]
    assert bootstrap_command[0] == sys.executable
    assert bootstrap_command[-1] == "owned-service-subject"
    assert bootstrap_environment["GRIDCREW_DATABASE_URL"].endswith("@127.0.0.1:25432/gridcrew")
    assert fake.calls[9][1][0] == core.PLATFORM_BROWSER_SPECS
    assert fake.calls[9][1][1]["GRIDCREW_E2E_AUTH"] == "true"
    assert fake.calls[9][1][1]["GRIDCREW_PLAYWRIGHT_CHANNEL"] == "chrome"
    assert result["execution"]["passed"] == 1


def test_failed_image_build_never_starts_prerequisites(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeStack()
    groups = {
        "platform": ("platform",),
        "execution": ("execution",),
        "execution_browser": ("execution_browser",),
    }
    monkeypatch.setattr(core, "integration_groups", lambda _: groups)

    def failed_build(*arguments: str) -> None:
        fake.calls.append(("compose", arguments))
        raise RuntimeError("owned build failed")

    monkeypatch.setattr(fake, "compose", failed_build)
    with pytest.raises(RuntimeError, match="owned build failed"):
        core.source_core(cast(SourceStack, fake))
    assert fake.calls == [("compose", ("build", *APP_SERVICES))]


def test_checked_prerequisites_are_not_reinitialized(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeStack()
    monkeypatch.setattr(
        core,
        "integration_groups",
        lambda _: {
            "platform": ("platform",),
            "execution": ("execution",),
            "execution_browser": ("execution_browser",),
        },
    )
    monkeypatch.setattr(core, "bootstrap_identity", lambda *_: None)
    monkeypatch.setattr(core, "execute_source_tests", lambda *_: {})
    core.source_core(cast(SourceStack, fake), prerequisites_ready=True)
    assert fake.calls[:3] == [
        ("compose", ("build", *APP_SERVICES)),
        ("compose", ("run", "--rm", "--no-deps", "migrate")),
        (
            "compose",
            (
                "up",
                "-d",
                "--no-deps",
                "--wait",
                "--wait-timeout",
                "240",
                *OBSERVABILITY_SERVICES,
                *APP_SERVICES,
            ),
        ),
    ]
    assert "prerequisites" not in [label for label, _ in fake.calls]


def test_execution_files_get_distinct_python_processes() -> None:
    fake = FakeStack()
    files = (
        "tests/integration/test_m2_task_delivery.py",
        "tests/integration/test_m2_task_compensation.py",
    )
    result = core.run_isolated_files(
        cast(SourceStack, fake), "execution", files, {"GRIDCREW_ENV": "test"}
    )
    assert result["passed"] == 2
    assert [label for label, _ in fake.calls] == [
        "execution-00-m2-task-delivery",
        "execution-01-m2-task-compensation",
    ]
    assert [call[1][0] for call in fake.calls] == [(files[0],), (files[1],)]


@pytest.mark.parametrize("missing", ["platform", "execution", "execution_browser"])
def test_source_core_rejects_missing_group_before_creating_resources(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    fake = FakeStack()
    groups: dict[str, tuple[str, ...]] = {
        "platform": ("platform",),
        "execution": ("execution",),
        "execution_browser": ("execution_browser",),
    }
    groups[missing] = ()
    monkeypatch.setattr(core, "integration_groups", lambda _root: groups)
    with pytest.raises(RuntimeError, match="no required"):
        core.source_core(cast(SourceStack, fake))
    assert fake.calls == []


def test_bootstrap_refuses_foreign_project_without_starting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = FakeStack()
    monkeypatch.setattr(core, "jwt_subject", lambda _token: "owned-service-subject")
    with pytest.raises(RuntimeError, match="project differs"):
        core.bootstrap_identity(
            cast(SourceStack, fake),
            {
                "GRIDCREW_COMPOSE_PROJECT_NAME": "gridcrew-m1-round3a",
                "GRIDCREW_INTEGRATION_BEARER_TOKEN": "foreign",
            },
        )
    assert fake.calls == []
