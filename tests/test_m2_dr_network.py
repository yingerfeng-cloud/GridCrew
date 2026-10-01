from __future__ import annotations

import ipaddress
import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from scripts import verify_m2_persistence_restore as gate

PROJECT = "gridcrew-m2-s6-dr-64bb0fde79d4-restore"


def configuration() -> dict[str, str]:
    return {
        "GRIDCREW_COMPOSE_PROJECT_NAME": PROJECT,
        "GRIDCREW_COMPOSE_NETWORK_NAME": PROJECT + "-net",
        "GRIDCREW_M2_DR_EXPLICIT_SUBNET": "10.250.0.0/24",
    }


def inventory(monkeypatch: pytest.MonkeyPatch, networks: list[dict[str, Any]], routes: str) -> None:
    monkeypatch.setattr("scripts.verify_m2_persistence_restore.sys.platform", "darwin")
    monkeypatch.setattr(
        gate,
        "_docker",
        lambda arguments: (
            "network-id"
            if arguments[1] == "ls"
            else "\n".join(json.dumps(item) for item in networks)
        ),
    )
    monkeypatch.setattr(
        "scripts.verify_m2_persistence_restore.subprocess.run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args[0], 0, stdout=routes),
    )


def test_network_opt_in_does_not_change_ordinary_compose() -> None:
    assert gate.target_network_arguments({}) == []


def test_route_inventory_handles_abbreviations_and_default_route() -> None:
    routes = gate.host_route_networks(
        "default gateway\n0.0.0.0/0 gateway\n10 link\n"
        "192.168.1 link\n192.168.1.9 link\n172.16/12 link\n"
    )
    assert routes == [
        ipaddress.IPv4Network(value)
        for value in ("10.0.0.0/8", "192.168.1.0/24", "192.168.1.9/32", "172.16.0.0/12")
    ]


@pytest.mark.parametrize(
    "subnet", ["127.0.0.0/24", "8.8.8.0/24", "10.0.0.0/8", "10.250.0.1/24", "::1/128"]
)
def test_unapproved_network_ranges_are_rejected_before_inspection(subnet: str) -> None:
    configured = {**configuration(), "GRIDCREW_M2_DR_EXPLICIT_SUBNET": subnet}
    with pytest.raises((RuntimeError, ValueError)):
        gate.target_network_arguments(configured)


@pytest.mark.parametrize(
    "project", ["gridcrew-m1-round3a", "gridcrew-m2-s6-dr-64bb0fde79d4-source"]
)
def test_explicit_network_cannot_modify_user_or_source_project(project: str) -> None:
    configured = {
        **configuration(),
        "GRIDCREW_COMPOSE_PROJECT_NAME": project,
        "GRIDCREW_COMPOSE_NETWORK_NAME": project + "-net",
    }
    with pytest.raises(RuntimeError, match="owned restore target"):
        gate.target_network_arguments(configured)


def test_network_rejects_existing_docker_overlap(monkeypatch: pytest.MonkeyPatch) -> None:
    inventory(
        monkeypatch,
        [{"name": "other", "labels": {}, "ipam": [{"Subnet": "10.250.0.0/16"}]}],
        "default gateway\n",
    )
    with pytest.raises(RuntimeError, match="Docker network"):
        gate.target_network_arguments(configuration())


def test_network_rejects_broader_host_route(monkeypatch: pytest.MonkeyPatch) -> None:
    inventory(monkeypatch, [], "default gateway\n10/8 link\n")
    with pytest.raises(RuntimeError, match="host route"):
        gate.target_network_arguments(configuration())


def test_network_accepts_only_matching_owned_existing_network(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    own: dict[str, Any] = {
        "name": PROJECT + "-net",
        "labels": {"com.docker.compose.project": PROJECT, "com.docker.compose.network": "gridcrew"},
        "ipam": [{"Subnet": "10.250.0.0/24"}],
    }
    inventory(monkeypatch, [own], "default gateway\n192.168.1 link\n")
    assert gate.target_network_arguments(configuration()) == [
        "-f",
        "infra/compose/disaster-recovery-network.yaml",
    ]
    own["labels"]["com.docker.compose.project"] = "other"
    with pytest.raises(RuntimeError, match="ownership"):
        gate.target_network_arguments(configuration())


def test_network_override_contains_only_opt_in_ipam() -> None:
    import yaml  # type: ignore[import-untyped]

    document = yaml.safe_load(
        (
            Path(__file__).resolve().parents[1] / "infra/compose/disaster-recovery-network.yaml"
        ).read_text()
    )
    assert document == {
        "networks": {
            "gridcrew": {
                "ipam": {
                    "config": [
                        {
                            "subnet": "${GRIDCREW_M2_DR_EXPLICIT_SUBNET:"
                            "?approved target subnet required}"
                        }
                    ]
                }
            }
        }
    }


def test_temporal_ui_transport_alias_remains_locked_and_rejects_latest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[dict[str, str]] = []

    def run(*_args: Any, **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        seen.append(kwargs["env"])
        return subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")

    monkeypatch.setattr("scripts.verify_m2_persistence_restore.subprocess.run", run)
    configured = {"GRIDCREW_COMPOSE_PROJECT_NAME": "gridcrew-m2-verify-abcdef123456"}
    monkeypatch.setenv("TEMPORAL_UI_IMAGE", "docker.m.daocloud.io/temporalio/ui:2.54.1")
    gate.compose(tmp_path / "source.env", configured, "config")
    assert seen[-1]["TEMPORAL_UI_IMAGE"] == "docker.m.daocloud.io/temporalio/ui:2.54.1"
    monkeypatch.setenv("TEMPORAL_UI_IMAGE", "temporalio/ui:latest")
    with pytest.raises(RuntimeError, match="not an approved locked alias"):
        gate.compose(tmp_path / "source.env", configured, "config")
    assert len(seen) == 1
