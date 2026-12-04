"""Real source-stack portion of S7; never a complete M2 acceptance result by itself."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from scripts.m2_verification_results import integration_groups
from scripts.m2_verification_runner import APP_SERVICES, OBSERVABILITY_SERVICES, SourceStack
from scripts.verification_support import jwt_subject
from scripts.verify_m2_persistence_restore import ROOT

PLATFORM_BROWSER_SPECS = (
    "health.spec.ts",
    "m1-login.spec.ts",
    "m1-platform.spec.ts",
)


def bootstrap_identity(stack: SourceStack, environment: Mapping[str, str]) -> None:
    """Use the owned IdP subject and the owned database, never ambient credentials."""
    if environment.get("GRIDCREW_COMPOSE_PROJECT_NAME") != stack.project:
        raise RuntimeError("M2 identity bootstrap project differs from the owned source")
    configured = stack.configured
    database_url = (
        "postgresql+asyncpg://gridcrew:"
        f"{configured['GRIDCREW_POSTGRES_PASSWORD']}"
        f"@127.0.0.1:{configured['GRIDCREW_POSTGRES_PORT']}/gridcrew"
    )
    stack.run(
        "bootstrap-identity",
        [
            sys.executable,
            "scripts/bootstrap_local_identity.py",
            "--human",
            "22000000-0000-4000-8000-000000000001=Local Admin=local-admin@gridcrew.invalid",
            "--human",
            "22000000-0000-4000-8000-000000000002=Local Member=local-member@gridcrew.invalid",
            "--service-subject",
            jwt_subject(environment["GRIDCREW_INTEGRATION_BEARER_TOKEN"]),
        ],
        environment={
            **environment,
            "GRIDCREW_DATABASE_URL": database_url,
            "GRIDCREW_ENV": "test",
            "GRIDCREW_OIDC_ENABLE_TEST_PROVIDER": "true",
            "GRIDCREW_OIDC_PROVIDER_MODE": "test-start-dev",
        },
    )


def required_source_groups(root: Path) -> dict[str, tuple[str, ...]]:
    """Reject missing suites before the source stack is changed."""
    groups = integration_groups(root)
    for group in ("platform", "execution", "execution_browser"):
        if not groups.get(group):
            raise RuntimeError(f"M2 source gate has no required {group} test files")
    for spec in PLATFORM_BROWSER_SPECS:
        if not (root / "tests/e2e" / spec).is_file():
            raise RuntimeError(f"M2 source gate is missing required browser spec: {spec}")
    return groups


def source_core(
    stack: SourceStack, root: Path = ROOT, *, prerequisites_ready: bool = False
) -> dict[str, Any]:
    """Prove M0/M1 plus M2 source paths; restoration is a separate mandatory gate."""
    groups = required_source_groups(root)

    # Build before creating support resources. A failed dependency download must
    # not mint another disposable stack; migration must use this source's image,
    # not an older locally tagged API image. API and migrate share that image.
    stack.compose("build", *APP_SERVICES)
    if not prerequisites_ready:
        stack.start_prerequisites()
    stack.compose("run", "--rm", "--no-deps", "migrate")
    if prerequisites_ready:
        stack.compose(
            "up",
            "-d",
            "--no-deps",
            "--wait",
            "--wait-timeout",
            "240",
            *OBSERVABILITY_SERVICES,
            *APP_SERVICES,
        )
    else:
        stack.compose("up", "-d", "--wait", "--wait-timeout", "240")
    environment = stack.environment()
    bootstrap_identity(stack, environment)
    return execute_source_tests(stack, groups, environment)


def source_tests_on_running_stack(
    stack: SourceStack, root: Path = ROOT, *, suffix: str = "-retry"
) -> dict[str, Any]:
    """Re-run all source tests only after strict attached-stack health validation."""
    if not suffix.startswith("-retry") or not suffix.removeprefix("-").replace("-", "").isalnum():
        raise RuntimeError("M2 source retry label is invalid")
    groups = required_source_groups(root)
    return execute_source_tests(stack, groups, stack.environment(), suffix=suffix)


def execute_source_tests(
    stack: SourceStack,
    groups: Mapping[str, tuple[str, ...]],
    environment: Mapping[str, str],
    *,
    suffix: str = "",
) -> dict[str, Any]:
    results: dict[str, Any] = {}
    results["platform"] = stack.pytest(
        "platform-integration" + suffix, groups["platform"], environment=environment
    )
    stack.run(
        "platform-temporal-smoke" + suffix,
        [sys.executable, "scripts/run_smoke.py", "--env-file", str(stack.env_file)],
        environment=environment,
    )
    stack.run(
        "platform-worker-recovery" + suffix,
        [sys.executable, "scripts/verify_worker_recovery.py", "--env-file", str(stack.env_file)],
        environment=environment,
    )
    results["platform_browser"] = stack.playwright(
        "platform-browser" + suffix,
        PLATFORM_BROWSER_SPECS,
        environment={
            **environment,
            "GRIDCREW_E2E_AUTH": "true",
            "GRIDCREW_E2E_M1_PLATFORM": "true",
            "GRIDCREW_PLAYWRIGHT_CHANNEL": "chrome",
        },
    )
    # Host SDK Workers/API fixtures own the M2 test lifecycle; no duplicate
    # container pollers may race them. Keep only this project's infra/telemetry.
    stack.stop_app()
    results["execution"] = run_isolated_files(
        stack, "execution", groups["execution"], environment, suffix=suffix
    )
    results["execution_browser"] = run_isolated_files(
        stack, "execution-browser", groups["execution_browser"], environment, suffix=suffix
    )
    return results


def run_isolated_files(
    stack: SourceStack,
    group: str,
    files: tuple[str, ...],
    environment: Mapping[str, str],
    *,
    suffix: str = "",
) -> dict[str, Any]:
    """Keep OTel process identity and Worker runtimes independent per file."""
    if not files:
        raise RuntimeError(f"M2 {group} has no registered test files")
    reports: list[dict[str, Any]] = []
    for index, path in enumerate(files):
        stem = Path(path).stem.removeprefix("test_").replace("_", "-")
        label = f"{group}-{index:02d}-{stem}{suffix}"
        reports.append(stack.pytest(label, (path,), environment=environment))
    return {"passed": sum(int(report["passed"]) for report in reports), "files": reports}
