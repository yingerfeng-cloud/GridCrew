"""Lifecycle ordering and refusal with explicit Docker/SQL/socket ports, not live proof."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from scripts import manage_m3_runtime as manager
from scripts.m3_database_support import ROOT, write_private
from scripts.m3_runtime_support import RuntimePack, load_pack
from scripts.prepare_m3_runtime import prepare
from scripts.verify_m3_database import load_pack as load_database_pack
from tests.fixtures.m3_runtime_package import SyntheticDocker, SyntheticSocket


@pytest.fixture
def ports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[RuntimePack, SyntheticDocker]:
    directory = tmp_path.resolve() / "package"
    prepare(ROOT, directory)
    pack = load_pack(directory / "plan.json")
    docker = SyntheticDocker(pack)
    monkeypatch.setattr(manager, "docker_for", lambda directory, endpoint=None: docker)
    monkeypatch.setattr(manager, "socket", SyntheticSocket)
    return pack, docker


def allow_database(monkeypatch: pytest.MonkeyPatch) -> None:
    # Explicit synthetic port only. No test report from here is a real database gate.
    monkeypatch.setattr(
        manager,
        "database_proof",
        lambda pack: {"status": "passed", "source": "synthetic test port"},
    )


def test_start_requires_actual_database_proof_before_any_native_start_or_port_probe(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, docker = ports

    def forbidden() -> Any:
        raise AssertionError("database proof must be checked before host port activity")

    monkeypatch.setattr(manager, "socket", forbidden)
    with pytest.raises(FileNotFoundError):
        manager.start(pack)
    assert not docker.calls and not (pack.directory / "start").exists()


def test_start_and_stop_preserve_ids_other_resources_and_every_volume(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, docker = ports
    allow_database(monkeypatch)
    with manager.operation_lock(pack):
        result = manager.start(pack)
    assert result["status"] == "started" and result["model_calls_started"] is False
    compose_calls = [command for command in docker.calls if command[0] == "compose"]
    assert len(compose_calls) == 2
    assert "--wait" in compose_calls[0] and "--wait" not in compose_calls[1]
    original = copy.deepcopy(result["resources"])
    stopped = manager.stop(pack)
    assert stopped["status"] == "stopped" and stopped["volumes_removed"] is False
    assert docker.foreign_running and len(docker.volumes) == 2
    stops = [cmd for cmd in docker.calls if cmd[:2] == ["container", "stop"]]
    assert len(stops) == 4 and all(
        cmd[-1] in {row["id"] for row in original["containers"].values()} for cmd in stops
    )
    assert not any(cmd[0] in {"rm", "prune", "system"} or "down" in cmd for cmd in docker.calls)
    repeated = manager.stop(pack)
    assert repeated["status"] == "stopped"
    assert len([cmd for cmd in docker.calls if cmd[:2] == ["container", "stop"]]) == 4


@pytest.mark.parametrize("exits", ["1\n0\n", "0\n", "0\n0\n0\n"])
def test_one_shot_jobs_need_two_actual_zero_exits_and_are_never_restarted(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch, exits: str
) -> None:
    pack, docker = ports
    allow_database(monkeypatch)
    docker.job_wait_output = exits
    with pytest.raises(RuntimeError, match="both complete"):
        manager.start(pack)
    with pytest.raises(FileExistsError):
        manager.start(pack)
    assert len([command for command in docker.calls if command[0] == "compose"]) == 2
    assert not any(command[0] in {"rm", "restart"} for command in docker.calls)


def test_foreign_resource_change_during_stop_is_recorded_and_never_restarted(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, docker = ports
    allow_database(monkeypatch)
    manager.start(pack)
    docker.mutate_foreign_on_stop = True
    with pytest.raises(RuntimeError, match="preexisting"):
        manager.stop(pack)
    results = list((pack.directory / "stop").glob("*/result.json"))
    assert len(results) == 1 and json.loads(results[0].read_text())["status"] == "failed"
    assert not any("restart" in cmd or "start" in cmd for cmd in docker.calls)


def test_changed_container_id_cannot_be_guessed_as_the_original_stop_target(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, docker = ports
    allow_database(monkeypatch)
    manager.start(pack)
    docker.containers["postgres"]["id"] = "1" * 64
    with pytest.raises(RuntimeError, match="guess replacements"):
        manager.stop(pack)
    assert not [cmd for cmd in docker.calls if cmd[:2] == ["container", "stop"]]


def test_start_failure_retains_originals_and_does_not_create_an_automatic_second_attempt(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, docker = ports
    allow_database(monkeypatch)
    docker.fail_up = True
    with pytest.raises(RuntimeError, match="synthetic infrastructure"):
        manager.start(pack)
    assert (pack.directory / "start/failure.txt").is_file()
    assert (pack.directory / "start/partial-owned-resources.json").is_file()
    with pytest.raises(FileExistsError):
        manager.start(pack)
    assert len([cmd for cmd in docker.calls if cmd[0] == "compose"]) == 1
    assert manager.stop(pack)["status"] == "stopped"


def test_symlinked_observation_folder_is_refused_before_placing_logs(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pack, _ = ports
    allow_database(monkeypatch)
    manager.start(pack)
    unrelated = tmp_path / "keep"
    unrelated.mkdir()
    (pack.directory / "stop").symlink_to(unrelated, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic"):
        manager.stop(pack)
    assert not list(unrelated.iterdir())


def test_kernel_lock_rejects_a_live_competing_holder_but_not_an_old_file(
    ports: tuple[RuntimePack, SyntheticDocker],
) -> None:
    pack, _ = ports
    with manager.operation_lock(pack):
        with pytest.raises(RuntimeError, match="actual process"):
            with manager.operation_lock(pack):
                pass
    with manager.operation_lock(pack):
        pass


@pytest.mark.parametrize(
    "raw",
    [
        "",
        '{"id":"unbound"}',
        '{"id":"00000000-0000-0000-0000-000000000000"}',
        '{"id":"33000000-0000-4000-8000-000000000001"}\n{"id":"33000000-0000-4000-8000-000000000002"}',
        "x" * 65537,
    ],
)
def test_idp_job_subject_requires_one_bounded_actual_json_source(raw: str) -> None:
    with pytest.raises(ValueError):
        manager.service_subject_from_log(raw)


def test_subject_parser_keeps_the_actual_multiline_keycloak_job_id() -> None:
    subject = str(uuid4())
    assert (
        manager.service_subject_from_log('Job complete\n{\n "id": "' + subject + '"\n}\n')
        == subject
    )


def test_initialize_uses_only_owned_subject_exact_plan_and_migrator_configuration(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, _ = ports
    allow_database(monkeypatch)
    manager.start(pack)
    observed: list[tuple[str, list[str], dict[str, str]]] = []

    def run(directory: Path, label: str, command: list[str], environment: dict[str, str]) -> None:
        observed.append((label, command, environment))
        assert environment["GRIDCREW_M3_CALLS_ENABLED"] == "false"
        assert environment["GRIDCREW_DATABASE_URL"] == pack.host["GRIDCREW_MIGRATION_DATABASE_URL"]
        assert environment["GRIDCREW_ENV_FILE"] == str(pack.directory / "host.env")
        assert not any(
            k in environment for k in ("GRIDCREW_M3_BAILIAN_API_KEY", "GRIDCREW_M3_ARK_API_KEY")
        )

    async def actual(p: RuntimePack, subject: str) -> dict[str, Any]:
        assert p is pack and subject == "33000000-0000-4000-8000-000000000001"
        return {
            "status": "initialized",
            "model_run_ready": False,
            "source": "synthetic SQL inspection port",
        }

    monkeypatch.setattr(manager, "run_check", run)
    monkeypatch.setattr(manager, "inspect_initialization", actual)
    result = manager.initialize(pack)
    assert result["status"] == "initialized" and result["model_run_ready"] is False
    assert [entry[0] for entry in observed] == ["migrate", "schema-check", "identity-bootstrap"]
    command = observed[-1][1]
    assert command[command.index("--initialization-plan-sha256") + 1] == pack.checksum
    assert (
        command[command.index("--initialization-request-id") + 1]
        == pack.plan["initialization_request_id"]
    )
    with pytest.raises(FileExistsError):
        manager.initialize(pack)
    before = len(observed)
    assert manager.initialize(pack, inspect_only=True)["status"] == "observed"
    assert len(observed) == before


def test_unknown_initialization_is_not_retried_but_can_be_inspected(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, _ = ports
    allow_database(monkeypatch)
    manager.start(pack)

    observed: list[str] = []

    def fail(directory: Path, label: str, command: list[str], environment: dict[str, str]) -> None:
        observed.append(label)
        if label == "identity-bootstrap":
            raise RuntimeError("synthetic unknown initialization outcome")

    async def inspect(p: RuntimePack, subject: str) -> dict[str, Any]:
        assert p is pack and subject == "33000000-0000-4000-8000-000000000001"
        return {"status": "initialized", "source": "synthetic SQL observation port"}

    monkeypatch.setattr(manager, "run_check", fail)
    monkeypatch.setattr(manager, "inspect_initialization", inspect)
    with pytest.raises(RuntimeError, match="unknown initialization"):
        manager.initialize(pack)
    with pytest.raises(FileExistsError):
        manager.initialize(pack)
    assert (pack.directory / "initialize/failure.txt").is_file()
    assert observed == ["migrate", "schema-check", "identity-bootstrap"]
    assert manager.initialize(pack, inspect_only=True)["status"] == "observed"
    assert observed == ["migrate", "schema-check", "identity-bootstrap"]


def test_database_proof_requires_raw_results_and_complete_independent_collection(
    ports: tuple[RuntimePack, SyntheticDocker], monkeypatch: pytest.MonkeyPatch
) -> None:
    pack, _ = ports
    child = load_database_pack(Path(pack.plan["database_validation_plan"]))
    output = child.directory / "execution"
    output.mkdir(mode=0o700)
    write_private(
        output / "result.json",
        json.dumps(
            {
                "status": "passed",
                "scope": "postgresql_only",
                "run": child.plan["run"],
                "owned_resources_cleaned": True,
            }
        ),
    )
    with pytest.raises(RuntimeError, match="actual JSON report"):
        manager.database_proof(pack)

    def report(nodes: list[str]) -> str:
        return json.dumps(
            {
                "schema_version": 1,
                "collected": nodes,
                "test_cases": [{"nodeid": n, "outcome": "passed"} for n in nodes],
                "passed": len(nodes),
                "failed": 0,
                "skipped": 0,
                "unexpected": 0,
                "exit_code": 0,
            }
        )

    empty = child.plan["empty_upgrade_case"]
    synthetic_required = [
        empty,
        *(name + "::synthetic_required_case" for name in child.plan["database_modules"]),
    ]
    write_private(output / "empty-and-m2-upgrade.json", report([empty]))
    write_private(output / "m3-database-integration.json", report(synthetic_required[1:]))
    monkeypatch.setattr(manager, "collect_current_database_scope", lambda p: synthetic_required)
    assert manager.database_proof(pack)["passed"] == len(synthetic_required)
    monkeypatch.setattr(
        manager,
        "collect_current_database_scope",
        lambda p: [*synthetic_required, child.plan["database_modules"][0] + "::missing_case"],
    )
    with pytest.raises(RuntimeError, match="lost"):
        manager.database_proof(pack)
