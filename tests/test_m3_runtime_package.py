"""Offline package and native-proof software checks; Docker/PG are not executed."""

import copy
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from dotenv import dotenv_values

from scripts import m3_runtime_support as support
from scripts import manage_m3_runtime as manager
from scripts.m3_database_support import ROOT
from scripts.m3_runtime_resources import (
    owned_resources,
    require_absent,
    verify_inventory,
    verify_stop_inventory,
)
from scripts.prepare_m3_runtime import prepare
from tests.fixtures.m3_runtime_package import SyntheticDocker


@pytest.fixture
def pack(tmp_path: Path) -> support.RuntimePack:
    directory = tmp_path.resolve() / "package"
    prepare(ROOT, directory)
    return support.load_pack(directory / "plan.json")


def forbidden(*args: object, **kwargs: object) -> Any:
    raise AssertionError("offline preparation/review must not contact services or spawn commands")


def test_prepare_and_default_review_keep_models_closed_without_existing_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    original = Path.read_text

    def guarded(path: Path, *args: Any, **kwargs: Any) -> str:
        assert path.name not in {".env", ".env.m3"}
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", guarded)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setenv("GRIDCREW_M3_BAILIAN_API_KEY", "ambient-key-must-not-be-read")
    monkeypatch.setenv("GRIDCREW_M3_CALLS_ENABLED", "true")
    monkeypatch.setenv("POSTGRES_IMAGE", "unreviewed:latest")
    directory = tmp_path.resolve() / "new"
    value = prepare(ROOT, directory)
    actual = support.load_pack(directory / "plan.json")
    assert value["status"] == "prepared_not_started" and value["model_run_ready"] is False
    assert actual.host["GRIDCREW_M3_CALLS_ENABLED"] == "false"
    assert set(actual.compose["services"]) == set(support.SERVICES)
    assert not {"api", "web", "worker-agent", "worker-task"} & set(actual.compose["services"])
    assert "ambient-key-must-not-be-read" not in repr(actual)
    assert all(secret not in repr(actual) for secret in actual.private.values())
    monkeypatch.setattr(sys, "argv", ["manage_m3_runtime", "--plan", str(directory / "plan.json")])
    manager.main()
    assert "No Docker" in capsys.readouterr().out
    assert not (directory / "operation.lock").exists() and not (directory / "start").exists()


def test_package_has_private_credentials_and_a_nonsecret_readable_realm(
    pack: support.RuntimePack,
) -> None:
    assert stat.S_IMODE(pack.directory.stat().st_mode) == 0o700
    for name in ("plan.json", "private.env", "host.env", "compose.runtime.yaml"):
        assert stat.S_IMODE((pack.directory / name).stat().st_mode) == 0o600
    assert stat.S_IMODE((pack.directory / "realm.json").stat().st_mode) == 0o644
    realm = (pack.directory / "realm.json").read_text()
    assert all(value not in realm for value in pack.private.values())
    assert "${GRIDCREW_OIDC_CLIENT_SECRET}" in realm
    assert len(set(pack.private.values())) == len(support.SECRET_NAMES)
    assert not any(key.startswith("GRIDCREW_M3_") for key in pack.private)
    assert pack.plan["funding"]["actual_balances"] is None
    assert pack.plan["funding"]["automatically_enroll"] is False


def test_all_endpoints_and_redirects_belong_to_this_package(pack: support.RuntimePack) -> None:
    ports = pack.plan["ports"]
    realm = json.loads((pack.directory / "realm.json").read_text())
    web = next(client for client in realm["clients"] if client["clientId"] == "gridcrew-web")
    assert web["redirectUris"] == [f"http://127.0.0.1:{ports['api']}/auth/callback"]
    assert web["webOrigins"] == [f"http://127.0.0.1:{ports['web']}"]
    for key in (
        "GRIDCREW_OIDC_ISSUER",
        "GRIDCREW_OIDC_TOKEN_ENDPOINT",
        "GRIDCREW_OIDC_JWKS_URI",
        "GRIDCREW_OIDC_END_SESSION_ENDPOINT",
    ):
        assert pack.host[key].startswith(f"http://127.0.0.1:{ports['oidc']}/realms/gridcrew-local")
    assert (
        pack.compose["services"]["keycloak"]["environment"]["KC_HOSTNAME"]
        == f"http://127.0.0.1:{ports['oidc']}"
    )
    assert pack.host["GRIDCREW_TEMPORAL_NAMESPACE"] == pack.plan["namespace"]
    child = json.loads((pack.directory / "database-validation/plan.json").read_text())
    assert child["port"] not in ports.values() and child["database"] != "gridcrew"


def test_two_packages_share_no_namespace_names_credentials_or_storage(tmp_path: Path) -> None:
    a = prepare(ROOT, tmp_path.resolve() / "first")
    b = prepare(ROOT, tmp_path.resolve() / "second")
    assert all(
        a[key] != b[key]
        for key in ("run", "project", "network", "namespace", "initialization_request_id")
    )
    first = dotenv_values(tmp_path / "first/private.env", interpolate=False)
    second = dotenv_values(tmp_path / "second/private.env", interpolate=False)
    assert not set(first.values()) & set(second.values())
    assert not set(a["volumes"].values()) & set(b["volumes"].values())


@pytest.mark.parametrize(
    "change",
    [
        "source",
        "services",
        "models",
        "calibration",
        "api",
        "namespace",
        "ports",
        "funding",
        "unknown",
        "nil-request",
    ],
)
def test_scope_or_source_substitution_is_refused_before_any_service_io(
    pack: support.RuntimePack, change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(subprocess, "run", forbidden)
    value = copy.deepcopy(pack.plan)
    if change == "source":
        value["source_sha256"] = "0" * 64
    elif change == "services":
        value["services"].append("api")
    elif change == "models":
        value["normal_model_calls_enabled"] = True
    elif change == "calibration":
        value["calibration_enabled"] = True
    elif change == "api":
        value["api_or_frontend_started"] = True
    elif change == "namespace":
        value["namespace"] = "default"
    elif change == "ports":
        value["ports"]["api"] = value["ports"]["postgres"]
    elif change == "funding":
        value["funding"]["automatically_enroll"] = True
    elif change == "unknown":
        value["approve_model_calls"] = True
    else:
        value["initialization_request_id"] = "00000000-0000-0000-0000-000000000000"
    (pack.directory / "plan.json").write_text(json.dumps(value))
    with pytest.raises(ValueError):
        support.load_pack(pack.directory / "plan.json")


def test_host_endpoint_or_model_switch_cannot_be_inherited_from_old_environment(
    pack: support.RuntimePack,
) -> None:
    path = pack.directory / "host.env"
    path.write_text(
        path.read_text().replace(
            "GRIDCREW_M3_CALLS_ENABLED=false", "GRIDCREW_M3_CALLS_ENABLED=true"
        )
    )
    with pytest.raises(ValueError, match="host configuration"):
        support.load_pack(pack.directory / "plan.json")


@pytest.mark.parametrize("target", ["compose", "realm"])
def test_self_consistent_hashes_do_not_allow_unreviewed_generated_behavior(
    pack: support.RuntimePack, target: str
) -> None:
    import hashlib

    value = copy.deepcopy(pack.plan)
    if target == "compose":
        source = copy.deepcopy(pack.compose)
        source["services"]["postgres"]["restart"] = "always"
        text = yaml.safe_dump(source)
        (pack.directory / "compose.runtime.yaml").write_text(text)
        value["compose_sha256"] = hashlib.sha256(text.encode()).hexdigest()
    else:
        source = json.loads((pack.directory / "realm.json").read_text())
        next(c for c in source["clients"] if c["clientId"] == "gridcrew-web")["redirectUris"] = [
            "http://other.invalid/callback"
        ]
        text = json.dumps(source)
        (pack.directory / "realm.json").write_text(text)
        value["realm_sha256"] = hashlib.sha256(text.encode()).hexdigest()
    (pack.directory / "plan.json").write_text(json.dumps(value))
    with pytest.raises(ValueError, match="generated inputs"):
        support.load_pack(pack.directory / "plan.json")


@pytest.mark.parametrize(
    "unsafe", ["directory-mode", "file-mode", "symlink", "hardlink", "realm-mode"]
)
def test_package_file_ownership_and_link_boundaries(pack: support.RuntimePack, unsafe: str) -> None:
    path = pack.directory / "plan.json"
    if unsafe == "directory-mode":
        pack.directory.chmod(0o755)
    elif unsafe == "file-mode":
        path.chmod(0o644)
    elif unsafe == "hardlink":
        os.link(path, pack.directory / "extra.json")
    elif unsafe == "realm-mode":
        (pack.directory / "realm.json").chmod(0o666)
    else:
        real = pack.directory / "original.json"
        path.rename(real)
        path.symlink_to(real)
    with pytest.raises(ValueError):
        support.load_pack(path)


def test_stop_ownership_can_be_loaded_after_product_source_changes(
    pack: support.RuntimePack, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(support, "source_fingerprint", lambda root: "0" * 64)
    with pytest.raises(ValueError):
        support.load_pack(pack.directory / "plan.json")
    stopped = support.load_pack(pack.directory / "plan.json", stopping=True)
    assert stopped.checksum == pack.checksum


def test_full_native_software_proof_retains_original_ids_and_persistent_volumes(
    pack: support.RuntimePack,
) -> None:
    docker = SyntheticDocker(pack)
    before = docker.inventory()
    require_absent(before, pack)
    docker.started = True
    verify_inventory(before, docker.inventory(), pack)
    original = owned_resources(docker, pack, ready=True)
    assert len(original["containers"]) == 7 and len(original["volumes"]) == 2
    assert original["complete"] is True and original["plan_checksum"] == pack.checksum
    with pytest.raises(RuntimeError, match="absent"):
        require_absent(docker.inventory(), pack)


@pytest.mark.parametrize("prefix", ["/host_mnt", "/unreviewed_vm_root"])
def test_desktop_mount_namespace_requires_the_exact_reviewed_host_source(
    pack: support.RuntimePack, prefix: str
) -> None:
    docker = SyntheticDocker(pack)
    docker.started = True
    for row in docker.containers.values():
        for mount in row["mounts"]:
            if mount["Type"] == "bind":
                mount["Source"] = prefix + mount["Source"]
    if prefix == "/host_mnt":
        assert owned_resources(docker, pack, ready=True)["complete"] is True
    else:
        with pytest.raises(RuntimeError, match="mounts differ"):
            owned_resources(docker, pack, ready=True)


@pytest.mark.parametrize(
    "fault",
    [
        "project",
        "package",
        "image-id",
        "digest",
        "ports",
        "network",
        "mount",
        "restart",
        "health",
        "job-exit",
        "foreign-member",
        "volume-time",
        "volume-label",
    ],
)
def test_native_counterexamples_cannot_be_treated_as_proven_ownership_or_readiness(
    pack: support.RuntimePack, fault: str
) -> None:
    docker = SyntheticDocker(pack)
    docker.started = True
    row = docker.containers["postgres"]
    if fault == "project":
        row["labels"]["com.docker.compose.project"] = "other"
    elif fault == "package":
        row["labels"]["gridcrew.m3.runtime.package"] = "0" * 64
    elif fault == "image-id":
        row["image"] = "sha256:" + "0" * 64
    elif fault == "digest":
        docker.images[row["reference"]]["repo_digests"] = []
    elif fault == "ports":
        # Explicit negative fixture: this software port never binds a real socket.
        next(iter(row["ports"].values()))[0]["HostIp"] = "0.0.0.0"  # noqa: S104
    elif fault == "network":
        row["networks"] = {"bridge": {"NetworkID": docker.network_id}}
    elif fault == "mount":
        row["mounts"].append({"Type": "bind", "Source": "/", "Destination": "/host", "RW": True})
    elif fault == "restart":
        row["restart"] = "always"
    elif fault == "health":
        row["health"]["Status"] = "unhealthy"
    elif fault == "job-exit":
        docker.containers["keycloak-init"]["exit_code"] = 1
    elif fault == "foreign-member":
        docker.foreign_network_member = True
    elif fault == "volume-time":
        next(iter(docker.volumes.values()))["created_at"] = None
    else:
        next(iter(docker.volumes.values()))["labels"]["gridcrew.m3.runtime.run"] = "other"
    with pytest.raises(RuntimeError):
        owned_resources(docker, pack, ready=True)


def test_existing_resource_changes_are_not_a_bridge_or_vm_exception(
    pack: support.RuntimePack,
) -> None:
    docker = SyntheticDocker(pack)
    before = docker.inventory()
    docker.started = True
    after = docker.inventory()
    existing = next(iter(before["networks"]))
    after["networks"][existing]["id"] = "0" * 64
    with pytest.raises(RuntimeError, match="preexisting"):
        verify_inventory(before, after, pack)


def test_stopping_changes_only_running_flags_and_own_network_membership(
    pack: support.RuntimePack,
) -> None:
    docker = SyntheticDocker(pack)
    docker.started = True
    proof = owned_resources(docker, pack, ready=True)
    before = docker.inventory()
    for row in docker.containers.values():
        row["running"] = False
    verify_stop_inventory(before, docker.inventory(), proof)
    assert owned_resources(docker, pack, ready=False) == proof
    docker.foreign_running = False
    with pytest.raises(RuntimeError, match="preexisting"):
        verify_stop_inventory(before, docker.inventory(), proof)
