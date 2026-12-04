"""Offline counterexamples for database scope and resource safety; no Docker/PG proof."""

from __future__ import annotations

import copy
import json
import shutil
import socket
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from alembic.script import ScriptDirectory
from dotenv import dotenv_values

from scripts import m3_database_support as support
from scripts import verify_m3_database as verifier
from scripts.prepare_m3_database_validation import prepare

ROOT = support.ROOT
RUN = "123456789abc"
ID = "b" * 64


def forbidden(*args: object, **kwargs: object) -> Any:
    raise AssertionError("offline preparation/review must not contact Docker or a database")


def test_preparation_and_default_review_do_no_external_io_and_do_not_read_existing_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(subprocess, "run", forbidden)
    original_read = Path.read_text

    def guarded_read(path: Path, *args: Any, **kwargs: Any) -> str:
        assert path.name not in {".env", ".env.m3"}
        return original_read(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded_read)
    monkeypatch.setenv("GRIDCREW_M3_BAILIAN_API_KEY", "do-not-read-or-copy")
    monkeypatch.setenv("POSTGRES_IMAGE", "unreviewed:latest")
    output = tmp_path / "plan"
    plan = prepare(ROOT, output)
    assert plan["status"] == "prepared_not_run" and plan["requires_user_resume"]
    assert plan["migration_head"] == support.migration_head(ROOT)
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    for path in output.iterdir():
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert "do-not-read-or-copy" not in path.read_text()
    pack = verifier.load_pack(output / "plan.json")
    assert support.require_runtime_database_url(pack.url, pack.runtime_url) == pack.runtime_url
    assert pack.runtime_url not in repr(pack) and pack.url not in repr(pack)
    assert "do-not-read-or-copy" not in repr(pack)
    assert pack.url not in repr(pack)
    values = dotenv_values(output / "private.env", interpolate=False)
    assert set(values) == set(support.PASSWORDS)
    assert len(set(values.values())) == 5
    assert all(value and value not in json.dumps(plan) for value in values.values())
    monkeypatch.setattr(sys, "argv", ["verify_m3_database", "--plan", str(output / "plan.json")])
    verifier.main()
    output_text = capsys.readouterr().out
    assert "Docker was not contacted" in output_text
    assert pack.url not in output_text
    assert not (output / "execution").exists()


def test_two_preparations_do_not_share_resources_or_development_credentials(tmp_path: Path) -> None:
    first = prepare(ROOT, tmp_path / "first")
    second = prepare(ROOT, tmp_path / "second")
    assert all(
        first[key] != second[key] for key in ("run", "project", "volume", "network", "database")
    )
    a = dotenv_values(tmp_path / "first/private.env", interpolate=False)
    b = dotenv_values(tmp_path / "second/private.env", interpolate=False)
    assert not set(a.values()).intersection(b.values())


def test_unrepresentable_migration_is_rejected_before_owned_resource_preparation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(
        ScriptDirectory,
        "from_config",
        lambda _config: SimpleNamespace(get_heads=lambda: ["0083_" + "x" * 28]),
    )
    output = tmp_path / "must-not-be-created"
    with pytest.raises(ValueError, match="version_num length"):
        prepare(ROOT, output)
    assert not output.exists()


@pytest.mark.parametrize("symlink", [False, True])
def test_preparation_never_overwrites_existing_or_linked_output(
    tmp_path: Path, symlink: bool
) -> None:
    existing = tmp_path / "keep"
    existing.mkdir()
    (existing / "sentinel").write_text("preserve")
    output = tmp_path / "link" if symlink else existing
    if symlink:
        output.symlink_to(existing, target_is_directory=True)
    with pytest.raises(ValueError, match="new directory"):
        prepare(ROOT, output)
    assert (existing / "sentinel").read_text() == "preserve"


@pytest.mark.parametrize(
    "change",
    [
        "head",
        "source",
        "shared_volume",
        "public_port",
        "other_image",
        "host_url",
        "readable",
        "symlink",
    ],
)
def test_execution_pack_rejects_drift_or_scope_substitution(tmp_path: Path, change: str) -> None:
    directory = tmp_path / "plan"
    prepare(ROOT, directory)
    path = directory / "plan.json"
    plan = json.loads(path.read_text())
    if change == "head":
        plan["migration_head"] = "0046_m3_evaluation_workflow"
    elif change == "source":
        plan["source_sha256"] = "0" * 64
    elif change == "shared_volume":
        plan["volume"] = "gridcrew-postgres"
    elif change == "public_port":
        source = directory / "compose.database.yaml"
        source.write_text(source.read_text().replace("127.0.0.1:", "0.0.0.0:"))
    elif change == "other_image":
        plan["image"] = "postgres:latest"
    elif change == "host_url":
        source = directory / "host.env"
        source.write_text(source.read_text().replace("127.0.0.1", "192.0.2.1"))
    elif change == "readable":
        (directory / "private.env").chmod(0o644)
    else:
        source = directory / "private.env"
        source.rename(directory / "credentials.saved")
        source.symlink_to(directory / "credentials.saved")
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError):
        verifier.load_pack(path)


def inspection() -> tuple[dict[str, Any], dict[str, Any]]:
    owned = support.names(RUN)
    image_id = "sha256:" + "c" * 64  # Image config identity differs from manifest digest.
    reference = support.locked_image()
    return (
        {
            "id": ID,
            "name": "/" + owned["container"],
            "image": image_id,
            "reference": reference,
            "running": True,
            "paused": False,
            "labels": {
                "gridcrew.m3.s1.run": RUN,
                "gridcrew.m3.database.run": RUN,
                "com.docker.compose.project": owned["project"],
            },
            "ports": {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": "25432"}]},
        },
        {"id": image_id, "repo_digests": ["postgres@" + reference.split("@")[1]]},
    )


def test_manifest_digest_and_image_config_identity_are_verified_separately() -> None:
    container, image = inspection()
    assert container["image"] != support.locked_image().split("@")[1]
    support.require_owned_container(
        container, image, run=RUN, container_id=ID, port=25432, reference=support.locked_image()
    )
    container["name"] = "/gridcrew-m3-s1-20261012-" + RUN
    container["labels"] = {"gridcrew.m3.s1.run": RUN}
    support.require_owned_container(
        container, image, run=RUN, container_id=ID, port=25432, reference=support.locked_image()
    )


@pytest.mark.parametrize(
    "change",
    [
        "id",
        "name",
        "run",
        "project",
        "image",
        "digest",
        "paused",
        "stopped",
        "port",
        "all_hosts",
        "extra_port",
    ],
)
def test_wrong_database_identity_is_rejected_even_if_other_fields_match(change: str) -> None:
    container, image = inspection()
    if change in {"id", "name", "image"}:
        container[change] = "foreign"
    elif change == "run":
        container["labels"]["gridcrew.m3.s1.run"] = "f" * 12
    elif change == "project":
        container["labels"]["com.docker.compose.project"] = "shared-project"
    elif change == "digest":
        image["repo_digests"] = ["postgres@sha256:" + "f" * 64]
    elif change == "paused":
        container["paused"] = True
    elif change == "stopped":
        container["running"] = False
    elif change == "extra_port":
        container["ports"]["5432/tcp"].append({"HostIp": "::", "HostPort": "25432"})
    else:
        public_host = "0.0.0.0"  # noqa: S104 -- rejected vector; no listener is created
        key, value = ("HostPort", "25433") if change == "port" else ("HostIp", public_host)
        container["ports"]["5432/tcp"][0][key] = value
    with pytest.raises(ValueError, match="exact owned"):
        support.require_owned_container(
            container, image, run=RUN, container_id=ID, port=25432, reference=support.locked_image()
        )


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://gridcrew_migrator:private@127.0.0.1:25432/gridcrew",
        "postgresql+asyncpg://postgres:private@127.0.0.1:25432/gridcrew_test_m3_s1_123456789abc",
        "postgresql+asyncpg://gridcrew_migrator:private@192.0.2.1:25432/gridcrew_test_m3_s1_123456789abc",
        "postgresql+asyncpg://gridcrew_migrator:private@127.0.0.1:25432/gridcrew_test_m3_s1_123456789abc?host=elsewhere",
        "broken-private-url",
    ],
)
def test_url_errors_do_not_expose_credentials_or_accept_shared_targets(url: str) -> None:
    with pytest.raises(ValueError) as result:
        support.require_database_url(url, RUN)
    assert "private" not in str(result.value) and url not in str(result.value)


@pytest.mark.parametrize(
    "change",
    ["role", "database", "host", "port", "query", "malformed", "no_password"],
)
def test_runtime_connection_cannot_redirect_the_owned_target(change: str) -> None:
    migration = "postgresql+asyncpg://gridcrew_migrator:private@127.0.0.1:25432/owned"
    runtime = migration.replace("gridcrew_migrator", "gridcrew")
    if change == "role":
        runtime = runtime.replace("gridcrew:", "postgres:")
    elif change == "database":
        runtime = runtime.replace("/owned", "/shared")
    elif change == "host":
        runtime = runtime.replace("127.0.0.1", "192.0.2.1")
    elif change == "port":
        runtime = runtime.replace("25432", "25433")
    elif change == "query":
        runtime += "?host=elsewhere"
    elif change == "malformed":
        runtime = "broken-private-url"
    else:
        runtime = runtime.replace(":private@", "@")
    with pytest.raises(ValueError) as result:
        support.require_runtime_database_url(migration, runtime)
    assert "private" not in str(result.value) and runtime not in str(result.value)


def test_ambient_provider_docker_compose_database_and_pytest_overrides_are_not_inherited() -> None:
    result = support.controlled_environment(
        {
            "PATH": "/bin",
            "HOME": "/local",
            "GRIDCREW_M3_ARK_API_KEY": "never-copy",
            "GRIDCREW_DATABASE_URL": "shared",
            "DOCKER_HOST": "tcp://remote:2375",
            "DOCKER_CONTEXT": "remote",
            "COMPOSE_FILE": "foreign.yml",
            "PYTEST_ADDOPTS": "--last-failed",
        }
    )
    assert result == {"PATH": "/bin", "HOME": "/local"}


@pytest.mark.parametrize("endpoint", ["tcp://remote:2375", "ssh://remote", "unix://relative", ""])
def test_remote_or_ambiguous_docker_endpoint_is_rejected_without_a_call(
    endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", forbidden)
    with pytest.raises(ValueError, match="local Unix"):
        support.local_docker_command("docker", endpoint)


def test_inspection_uses_selected_fields_and_never_requests_container_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    container, image = inspection()
    observed: list[list[str]] = []

    def response(command: list[str], **kwargs: Any) -> SimpleNamespace:
        observed.append(command)
        assert "Config.Env" not in " ".join(command)
        assert "env" in kwargs and "capture_output" in kwargs
        return SimpleNamespace(stdout=json.dumps(image if "image" in command else container))

    monkeypatch.setattr(subprocess, "run", response)
    url = (
        "postgresql+asyncpg://gridcrew_migrator:private@127.0.0.1:25432/gridcrew_test_m3_s1_" + RUN
    )
    support.inspect_owned_database(["docker", "--host", "unix:///owned.sock"], url, RUN, ID)
    assert len(observed) == 2 and all(url not in row for row in observed)


def before_inventory() -> dict[str, dict[str, Any]]:
    return {
        "containers": {"existing": {"name": "/user-service", "running": True}},
        "volumes": {"user-data": {"name": "user-data"}},
        "networks": {"original-bridge-id": {"name": "bridge", "id": "original-bridge-id"}},
    }


@pytest.mark.parametrize("change", ["bridge", "container", "foreign_addition", "leaked_owned"])
def test_preexisting_drift_unknown_resources_and_leaked_cleanup_fail(change: str) -> None:
    before = before_inventory()
    after = copy.deepcopy(before)
    plan = support.names(RUN)
    if change == "bridge":
        after["networks"].pop("original-bridge-id")
        after["networks"]["replacement"] = {"name": "bridge", "id": "replacement"}
    elif change == "container":
        after["containers"]["existing"]["running"] = False
    elif change == "foreign_addition":
        after["volumes"]["foreign"] = {"name": "foreign"}
    else:
        after["volumes"][plan["volume"]] = {"name": plan["volume"]}
    with pytest.raises(RuntimeError):
        verifier.verify_inventory(before, after, plan, cleaned=change == "leaked_owned")
    verifier.verify_inventory(before, before, plan, cleaned=True)


def test_preexisting_owned_name_is_rejected_instead_of_reused() -> None:
    before = before_inventory()
    plan = support.names(RUN)
    before["volumes"][plan["volume"]] = {"name": plan["volume"]}
    with pytest.raises(RuntimeError, match="already exist"):
        verifier.require_absent(before, plan)


def test_cleanup_stops_after_preexisting_drift_instead_of_continuing_deletion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = before_inventory()
    plan = support.names(RUN)
    resources = {"container": ID, "network": "d" * 64, "volume": plan["volume"]}
    commands: list[list[str]] = []

    class CleanupPort:
        """Synthetic inventory fault only; does not represent actual Docker safety."""

        def inventory(self) -> dict[str, dict[str, Any]]:
            result = copy.deepcopy(before)
            if commands:
                result["networks"]["original-bridge-id"]["id"] = "changed"
            return result

        def call(self, arguments: list[str]) -> None:
            commands.append(arguments)

    monkeypatch.setattr(verifier, "owned_resources", lambda *args: resources)
    with pytest.raises(RuntimeError, match="preexisting"):
        verifier.cleanup_owned(cast(verifier.Docker, CleanupPort()), before, plan, resources)
    assert commands == [["container", "stop", "--time", "15", ID]]


def test_failed_start_records_drift_without_retry_or_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    directory = tmp_path / "plan"
    prepare(ROOT, directory)
    pack = verifier.load_pack(directory / "plan.json")
    commands: list[list[str]] = []

    class FakeDocker:
        """Explicit software fault port; never represents actual native resources."""

        def __init__(self, command: list[str], directory: Path) -> None:
            self.command = command
            self.inventories = 0

        def inventory(self) -> dict[str, dict[str, Any]]:
            self.inventories += 1
            result = before_inventory()
            if self.inventories > 1:
                result["networks"] = {"changed": {"name": "bridge", "id": "changed"}}
            return result

        def call(self, arguments: list[str], **kwargs: Any) -> str:
            commands.append(arguments)
            raise RuntimeError("injected start failure")

    class Listener:
        def __enter__(self) -> Listener:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def bind(self, address: object) -> None:
            pass

    monkeypatch.setattr(verifier, "Docker", FakeDocker)
    monkeypatch.setattr(shutil, "which", lambda _: "/bin/docker")
    monkeypatch.setattr(
        verifier, "local_docker_command", lambda _: ["docker", "--host", "unix:///owned.sock"]
    )
    monkeypatch.setattr(socket, "socket", Listener)
    monkeypatch.setattr(verifier, "run_check", forbidden)
    with pytest.raises(RuntimeError, match="injected"):
        verifier.execute(pack)
    assert len(commands) == 1 and commands[0][-1] == "postgres"
    result = json.loads((directory / "execution/result.json").read_text())
    assert result["status"] == "failed" and result["automatic_retry"] is False
    assert result["preexisting_resources_unchanged_at_failure"] is False
    assert (directory / "execution/resources-at-failure.json").is_file()
    assert (directory / "execution/failure.txt").is_file()
    with pytest.raises(FileExistsError):
        verifier.execute(pack)


def test_required_database_scope_is_current_and_empty_upgrade_is_not_lost() -> None:
    from tests.integration.test_m3_registry_migrations import M3_HEAD

    assert M3_HEAD == support.migration_head() == "0152_m3_published_baseline_gate"
    assert support.EMPTY_UPGRADE.split("::")[0] in support.DATABASE_MODULES
    assert "tests/integration/test_m3_initial_local_authorization.py" in support.DATABASE_MODULES
    assert "tests/integration/test_m3_model_budget_enrollment_read.py" in support.DATABASE_MODULES
    assert "tests/integration/test_m3_source_shape_suite_constraints.py" in support.DATABASE_MODULES
    assert (
        "tests/integration/test_m3_file_composition_suite_constraints.py"
        in support.DATABASE_MODULES
    )
    assert (
        "tests/integration/test_m3_observer_source_suite_constraints.py" in support.DATABASE_MODULES
    )
    assert {
        "tests/integration/test_m3_file_structure_role_constraints.py",
        "tests/integration/test_m3_typed_structure_suite_constraints.py",
        "tests/integration/test_m3_prompt_parameter_suite_constraints.py",
        "tests/integration/test_m3_explicit_case_request_constraints.py",
        "tests/integration/test_m3_required_fact_prompt_constraints.py",
        "tests/integration/test_m3_revision_source_suite_constraints.py",
        "tests/integration/test_m3_revision_source_identity_queries.py",
        "tests/integration/test_m3_complete_request_view_constraints.py",
        "tests/integration/test_m3_reference_access_view_constraints.py",
        "tests/integration/test_m3_document_fact_prompt_constraints.py",
        "tests/integration/test_m3_source_observation_window_constraints.py",
        "tests/integration/test_m3_compact_prompt_suite_constraints.py",
        "tests/integration/test_m3_sandbox_task_constraints.py",
        "tests/integration/test_m3_sandbox_suite_constraints.py",
        "tests/integration/test_m3_task_deliverable_queries.py",
        "tests/integration/test_m3_file_v2_results.py",
        "tests/integration/test_m3_preview_registration_migrations.py",
        "tests/integration/test_m3_prior_fault_records.py",
        "tests/integration/test_m3_prior_fault_input_constraints.py",
        "tests/integration/test_m3_privacy_witness_suite_constraints.py",
        "tests/integration/test_m3_privacy_index.py",
    } <= set(support.DATABASE_MODULES)
    assert all((ROOT / path).is_file() for path in support.DATABASE_MODULES)
    assert "tests/integration/test_m3_review_plan_inputs_suite_constraints.py" in (
        support.DATABASE_MODULES
    )
    assert len(support.DATABASE_MODULES) == len(set(support.DATABASE_MODULES))
