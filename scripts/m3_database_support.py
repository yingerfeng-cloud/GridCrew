"""Exact ownership and offline inputs for the isolated M3 PostgreSQL gate.

Importing this module never contacts Docker, a database or an account service.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

ROOT = Path(__file__).resolve().parents[1]
RUN = re.compile(r"[0-9a-f]{12}")
IDENTITY = re.compile(r"sha256:[0-9a-f]{64}")
CONTAINER = re.compile(r"[0-9a-f]{64}")
DATABASE_MODULES = tuple(
    "tests/integration/test_m3_" + name + ".py"
    for name in (
        "registry_migrations",
        "registry_api",
        "assembly_migrations",
        "assembly_draft_api",
        "assembly_candidate_api",
        "position_blueprints",
        "runtime_policy_api",
        "knowledge_api",
        "environment_api",
        "platform_handlers",
        "model_call_schema",
        "model_budget",
        "model_budget_admission",
        "model_calibration",
        "model_calibration_registration",
        "terra_none",
        "budget_task_binding",
        "evaluation_datasets",
        "evaluation_suites",
        "evaluation_dispatch_backpressure",
        "model_unknown_stop",
        "fragment_context_suite_constraints",
        "role_v2_constraints",
        "file_structure_role_constraints",
        "role_v4_constraints",
        "role_v5_constraints",
        "source_shape_suite_constraints",
        "observer_source_suite_constraints",
        "typed_structure_suite_constraints",
        "prompt_parameter_suite_constraints",
        "explicit_case_request_constraints",
        "required_fact_prompt_constraints",
        "revision_source_suite_constraints",
        "revision_source_identity_queries",
        "complete_request_view_constraints",
        "reference_access_view_constraints",
        "document_fact_prompt_constraints",
        "source_observation_window_constraints",
        "compact_prompt_suite_constraints",
        "sandbox_task_constraints",
        "sandbox_suite_constraints",
        "file_v2_results",
        "file_v3_results",
        "business_request_manifest",
        "prior_fault_records",
        "prior_fault_input_constraints",
        "ordered_context_suite_constraints",
        "privacy_witness_suite_constraints",
        "role_scope_suite_constraints",
        "delivery_duty_suite_constraints",
        "citation_duty_suite_constraints",
        "bound_input_suite_constraints",
        "native_argument_suite_constraints",
        "native_argument_key_suite_constraints",
        "file_composition_suite_constraints",
        "compact_prompt29_suite_constraints",
        "review_prompt30_suite_constraints",
        "review_plan_inputs_suite_constraints",
        "review_claim_source_constraints",
        "privacy_index",
        "task_delivery_constraints",
        "preview_registration_migrations",
        "task_deliverable_queries",
        "release_execution_schema",
        "initial_local_authorization",
        "model_budget_enrollment_read",
    )
)
EMPTY_UPGRADE = (
    "tests/integration/test_m3_registry_migrations.py::"
    "test_empty_upgrade_and_m2_upgrade_preserve_all_existing_rows"
)
PASSWORDS = (
    "GRIDCREW_POSTGRES_ADMIN_PASSWORD",
    "GRIDCREW_POSTGRES_PASSWORD",
    "GRIDCREW_MIGRATION_POSTGRES_PASSWORD",
    "GRIDCREW_TEMPORAL_POSTGRES_PASSWORD",
    "GRIDCREW_KEYCLOAK_POSTGRES_PASSWORD",
)


def names(run: str) -> dict[str, str]:
    if RUN.fullmatch(run) is None:
        raise ValueError("an exact twelve-digit M3 run identity is required")
    project = "gridcrew-m3-db-" + run
    return {
        "run": run,
        "project": project,
        "container": project + "-postgres",
        "network": project + "-net",
        "volume": project + "-data",
        "database": "gridcrew_test_m3_s1_" + run,
    }


def migration_head(root: Path = ROOT) -> str:
    script = ScriptDirectory.from_config(Config(root / "migrations/alembic.ini"))
    heads = script.get_heads()
    if len(heads) != 1:
        raise ValueError("M3 database gate requires one unambiguous migration head")
    head = str(heads[0])
    if len(head) > 32:
        raise ValueError("M3 migration head exceeds the existing Alembic version_num length")
    return head


def locked_image(root: Path = ROOT) -> str:
    source = yaml.safe_load((root / "infra/compose/compose.yaml").read_text())
    value = source["services"]["postgres"]["image"]
    match = re.fullmatch(
        r"\$\{POSTGRES_IMAGE:-(postgres:[a-zA-Z0-9_.-]+)\}@(sha256:[0-9a-f]{64})", value
    )
    if match is None:
        raise ValueError("the PostgreSQL image must have its reviewed repository and digest")
    return match[1] + "@" + match[2]


def source_fingerprint(root: Path = ROOT) -> str:
    """Hash executable inputs, public fixtures and locks, never local environment files."""
    paths = {root / name for name in ("pyproject.toml", "uv.lock", "infra/compose/compose.yaml")}
    for directory in ("scripts", "migrations", "packages/py", "apps/api", "workers", "tests"):
        for path in (root / directory).rglob("*"):
            if path.suffix in {".py", ".json", ".toml"} and not any(
                part.startswith(".") or part in {"__pycache__", "node_modules"}
                for part in path.relative_to(root).parts
            ):
                paths.add(path)
    paths.update((root / "infra/postgres/init").glob("*.sh"))
    digest = hashlib.sha256()
    for path in sorted(paths):
        if path.is_symlink() or not path.is_file():
            raise ValueError("verification sources must be regular local files")
        digest.update(str(path.relative_to(root)).encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def write_private(path: Path, content: str) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
        stream.write(content)


def read_private(path: Path) -> str:
    """No symlink/hard-link substitution or group/world-readable execution inputs."""
    if any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("private execution inputs must not traverse symlinks")
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(descriptor, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or stat.S_IMODE(info.st_mode) != 0o600
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or info.st_size > 4 * 1024 * 1024
        ):
            raise ValueError("execution inputs require owned regular 0600 files")
        return stream.read()


def controlled_environment(environment: Mapping[str, str]) -> dict[str, str]:
    # Do not inherit provider keys, database URLs, pytest flags or Compose/Docker overrides.
    allowed = ("PATH", "HOME", "TMPDIR", "LANG", "LC_ALL", "USER", "LOGNAME", "SYSTEMROOT")
    return {key: environment[key] for key in allowed if key in environment}


def require_database_url(value: str, run: str) -> int:
    try:
        parsed = make_url(value)
        valid = (
            parsed.drivername == "postgresql+asyncpg"
            and parsed.username == "gridcrew_migrator"
            and bool(parsed.password)
            and parsed.host == "127.0.0.1"
            and parsed.database == names(run)["database"]
            and parsed.port is not None
            and 1024 <= parsed.port <= 65535
            and not parsed.query
        )
        if valid:
            return int(parsed.port)  # type: ignore[arg-type]
    except (ArgumentError, TypeError, ValueError):
        pass
    raise ValueError("M3 database URL must name its own migrator and loopback database") from None


def require_runtime_database_url(migration_url: str, runtime_url: str) -> str:
    """The runtime role may connect only to the already-proven migrator's exact database."""
    try:
        migration, runtime = make_url(migration_url), make_url(runtime_url)
        same_database = all(
            getattr(runtime, key) == getattr(migration, key)
            for key in ("drivername", "host", "port", "database", "query")
        )
        if runtime.username == "gridcrew" and runtime.password and same_database:
            return runtime_url
    except (ArgumentError, TypeError, ValueError):
        pass
    raise ValueError("runtime connection must use the same exact owned database") from None


def require_owned_container(
    inspected: Mapping[str, Any],
    image: Mapping[str, Any],
    *,
    run: str,
    container_id: str,
    port: int,
    reference: str,
) -> None:
    """Compare a manifest reference to RepoDigests, a container image to config ID."""
    owned = names(run)
    image_id = image.get("id", "")
    digest = reference.split("@")[-1]
    allowed_digests = {"postgres@" + digest, "docker.io/library/postgres@" + digest}
    labels = inspected.get("labels") or {}
    bindings = (inspected.get("ports") or {}).get("5432/tcp") or []
    modern = inspected.get("name") == "/" + owned["container"]
    legacy = inspected.get("name") == "/gridcrew-m3-s1-20261012-" + run
    if not (
        CONTAINER.fullmatch(container_id)
        and inspected.get("id") == container_id
        and (modern or legacy)
        and labels.get("gridcrew.m3.s1.run") == run
        and (not modern or labels.get("com.docker.compose.project") == owned["project"])
        and (not modern or labels.get("gridcrew.m3.database.run") == run)
        and IDENTITY.fullmatch(image_id)
        and allowed_digests.intersection(image.get("repo_digests") or [])
        and inspected.get("image") == image_id
        and inspected.get("reference") == reference
        and inspected.get("running") is True
        and inspected.get("paused") is False
        and bindings == [{"HostIp": "127.0.0.1", "HostPort": str(port)}]
    ):
        raise ValueError("database target is not the exact owned running PostgreSQL")


CONTAINER_FORMAT = (
    '{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},'
    '"reference":{{json .Config.Image}},"labels":{{json .Config.Labels}},'
    '"running":{{json .State.Running}},"paused":{{json .State.Paused}},'
    '"ports":{{json .NetworkSettings.Ports}},"mounts":{{json .Mounts}},'
    '"networks":{{json .NetworkSettings.Networks}}}'
)
IMAGE_FORMAT = '{"id":{{json .Id}},"repo_digests":{{json .RepoDigests}}}'


def local_docker_command(binary: str, endpoint: str | None = None) -> list[str]:
    """Resolve once, then pin an explicit local Unix socket for every Docker call."""
    if endpoint is None:
        environment = controlled_environment(os.environ)
        try:
            result = subprocess.run(
                [binary, "context", "show"],
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
            context = result.stdout.strip()
            if not re.fullmatch(r"[a-zA-Z0-9_.-]{1,128}", context):
                raise ValueError("invalid local Docker context")
            result = subprocess.run(
                [
                    binary,
                    "context",
                    "inspect",
                    context,
                    "--format",
                    "{{json .Endpoints.docker.Host}}",
                ],
                env=environment,
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
            endpoint = json.loads(result.stdout)
        except (subprocess.SubprocessError, OSError, ValueError):
            raise ValueError("local Docker context could not be verified") from None
    if (
        not isinstance(endpoint, str)
        or not endpoint.startswith("unix:///")
        or "\n" in endpoint
        or not stat.S_ISSOCK(Path(endpoint.removeprefix("unix://")).stat().st_mode)
    ):
        raise ValueError("M3 database gate requires an explicit local Unix Docker socket")
    return [binary, "--host", endpoint]


def inspect_owned_database(
    docker_command: Sequence[str], value: str, run: str, container_id: str
) -> None:
    port = require_database_url(value, run)
    if CONTAINER.fullmatch(container_id) is None:
        raise ValueError("an exact owned container identity is required")
    environment = controlled_environment(os.environ)
    reference = locked_image()
    try:
        rows = []
        for suffix in (
            ["inspect", "--format", CONTAINER_FORMAT, container_id],
            ["image", "inspect", "--format", IMAGE_FORMAT, reference],
        ):
            result = subprocess.run(
                [*docker_command, *suffix],
                env=environment,
                capture_output=True,
                text=True,
                timeout=20,
                check=True,
            )
            rows.append(json.loads(result.stdout))
        require_owned_container(
            rows[0], rows[1], run=run, container_id=container_id, port=port, reference=reference
        )
    except (subprocess.SubprocessError, OSError, ValueError, TypeError, KeyError):
        raise ValueError("owned PostgreSQL identity could not be verified") from None
