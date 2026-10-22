"""Exact native resource proofs for the local M3 infrastructure lifecycle."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from scripts.m3_database_support import IMAGE_FORMAT
from scripts.m3_runtime_support import (
    LONG_SERVICES,
    RUNTIME_CONTAINER_FORMAT,
    SERVICES,
    RuntimePack,
)
from scripts.verify_m3_database import Docker

NATIVE_ID = re.compile(r"[0-9a-f]{64}")
IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


def verify_inventory(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]], pack: RuntimePack
) -> None:
    if set(before) != {"containers", "volumes", "networks"} or set(after) != set(before):
        raise RuntimeError("complete native resource inventories are required")
    expected = {
        "containers": {"/" + name for name in pack.plan["containers"].values()},
        "volumes": set(pack.plan["volumes"].values()),
        "networks": {pack.plan["network"]},
    }
    for kind, original in before.items():
        if any(after[kind].get(key) != row for key, row in original.items()):
            raise RuntimeError("preexisting infrastructure changed; retain resources and inspect")
        additions = [row for key, row in after[kind].items() if key not in original]
        if any(row["name"] not in expected[kind] for row in additions):
            raise RuntimeError("unattributed infrastructure appeared; retain resources and inspect")


def require_absent(inventory: dict[str, dict[str, Any]], pack: RuntimePack) -> None:
    reserved = {
        pack.plan["network"],
        *pack.plan["containers"].values(),
        *pack.plan["volumes"].values(),
    }
    for rows in inventory.values():
        for row in rows.values():
            labels = row.get("labels") or {}
            if (
                row["name"].lstrip("/") in reserved
                or row.get("project") == pack.plan["project"]
                or labels.get("com.docker.compose.project") == pack.plan["project"]
            ):
                raise RuntimeError("the reviewed infrastructure names must be absent before start")


def _one(docker: Docker, args: list[str]) -> dict[str, Any]:
    rows = docker.rows(args)
    if len(rows) != 1:
        raise RuntimeError("one unambiguous native resource observation is required")
    return rows[0]


def _labels(row: dict[str, Any], pack: RuntimePack) -> dict[str, str]:
    value = row.get("labels") or {}
    if (
        value.get("com.docker.compose.project") != pack.plan["project"]
        or value.get("gridcrew.m3.runtime.run") != pack.plan["run"]
        or value.get("gridcrew.m3.runtime.package")
        != hashlib.sha256(str(pack.directory).encode()).hexdigest()
    ):
        raise RuntimeError("native infrastructure ownership labels differ")
    return value


def _expected_ports(service: dict[str, Any]) -> dict[str, Any]:
    result = {}
    for value in service.get("ports", []):
        match = re.fullmatch(r"127\.0\.0\.1:([0-9]+):([0-9]+)", value)
        if match is None:
            raise RuntimeError("only the reviewed loopback port exposures are permitted")
        result[match[2] + "/tcp"] = [{"HostIp": "127.0.0.1", "HostPort": match[1]}]
    return result


def _mounts(service: dict[str, Any], pack: RuntimePack) -> set[tuple[str, str, str, bool]]:
    result = set()
    for entry in service.get("volumes", []):
        source = (
            pack.plan["volumes"][entry["source"]] if entry["type"] == "volume" else entry["source"]
        )
        result.add((entry["type"], source, entry["target"], not entry.get("read_only", False)))
    return result


def _container(
    docker: Docker, pack: RuntimePack, service: str, network_id: str, *, ready: bool
) -> dict[str, Any]:
    row = _one(
        docker, ["inspect", "--format", RUNTIME_CONTAINER_FORMAT, pack.plan["containers"][service]]
    )
    expected = pack.compose["services"][service]
    owner_labels = _labels(row, pack)
    identity = row.get("id", "")
    if (
        not isinstance(identity, str)
        or NATIVE_ID.fullmatch(identity) is None
        or row.get("name") != "/" + pack.plan["containers"][service]
        or owner_labels.get("com.docker.compose.service") != service
        or row.get("reference") != expected["image"]
        or row.get("restart") != "no"
        or row.get("paused") is not False
        or (row.get("ports") or {}) != _expected_ports(expected)
        or row.get("network_mode") != pack.plan["network"]
    ):
        raise RuntimeError("native service identity, image reference or local exposure differs")
    image = _one(docker, ["image", "inspect", "--format", IMAGE_FORMAT, expected["image"]])
    reference, digest = expected["image"].rsplit("@", 1)
    repository = reference.rsplit(":", 1)[0]
    aliases = {repository + "@" + digest}
    if "." not in repository.split("/")[0]:
        aliases.add(
            "docker.io/" + ("library/" if "/" not in repository else "") + repository + "@" + digest
        )
    if (
        not isinstance(image.get("id"), str)
        or IMAGE_ID.fullmatch(image["id"]) is None
        or row.get("image") != image["id"]
        or not aliases.intersection(image.get("repo_digests") or [])
    ):
        raise RuntimeError(
            "native container configuration ID does not prove its pinned image digest"
        )
    networks = row.get("networks") or {}
    if set(networks) != {pack.plan["network"]} or networks[pack.plan["network"]].get(
        "NetworkID"
    ) not in ({network_id} if row.get("running") else {network_id, ""}):
        raise RuntimeError("native service is attached outside its original dedicated network")
    expected_mounts = _mounts(expected, pack)
    actual = set()
    for mount in row.get("mounts") or []:
        source = mount.get("Name") if mount.get("Type") == "volume" else mount.get("Source")
        # Docker Desktop reports the VM's host mount namespace, not the macOS path.
        # Accept only this exact prefix and an otherwise identical reviewed bind.
        if (
            mount.get("Type") == "bind"
            and isinstance(source, str)
            and source.startswith("/host_mnt/")
        ):
            candidate = source.removeprefix("/host_mnt")
            if ("bind", candidate, mount.get("Destination"), mount.get("RW")) in expected_mounts:
                source = candidate
        actual.add((mount.get("Type"), source, mount.get("Destination"), mount.get("RW")))
    if actual != expected_mounts or len(actual) != len(row.get("mounts") or []):
        raise RuntimeError("native service mounts differ from the reviewed private resources")
    if ready:
        if service in LONG_SERVICES:
            if (
                row.get("running") is not True
                or (row.get("health") or {}).get("Status") != "healthy"
            ):
                raise RuntimeError("required infrastructure is not actually healthy")
        elif row.get("running") is not False or row.get("exit_code") != 0:
            raise RuntimeError(
                "one-shot infrastructure initialization did not complete successfully"
            )
    return {"id": identity, "image_id": image["id"], "reference": expected["image"]}


def owned_resources(
    docker: Docker, pack: RuntimePack, *, ready: bool, complete: bool = True
) -> dict[str, Any]:
    observed = docker.inventory()
    network_present = complete or any(
        row["name"] == pack.plan["network"] for row in observed["networks"].values()
    )
    network = (
        _one(
            docker,
            [
                "network",
                "inspect",
                "--format",
                '{"id":{{json .Id}},"name":{{json .Name}},"driver":{{json .Driver}},'
                '"labels":{{json .Labels}},"containers":{{json .Containers}}}',
                pack.plan["network"],
            ],
        )
        if network_present
        else None
    )
    if network is not None and (
        not isinstance(network.get("id"), str)
        or NATIVE_ID.fullmatch(network["id"]) is None
        or network.get("name") != pack.plan["network"]
        or network.get("driver") != "bridge"
        or _labels(network, pack).get("com.docker.compose.network") != "private"
    ):
        raise RuntimeError("the exact original private network is unavailable")
    volumes = {}
    for key, name in pack.plan["volumes"].items():
        if not complete and not any(row["name"] == name for row in observed["volumes"].values()):
            continue
        row = _one(
            docker,
            [
                "volume",
                "inspect",
                "--format",
                '{"name":{{json .Name}},"created_at":{{json .CreatedAt}},"driver":{{json '
                '.Driver}},"labels":{{json .Labels}}}',
                name,
            ],
        )
        if (
            row.get("name") != name
            or row.get("driver") != "local"
            or not isinstance(row.get("created_at"), str)
            or not row["created_at"]
            or _labels(row, pack).get("com.docker.compose.volume") != key
        ):
            raise RuntimeError("the original dedicated persistent volume is unavailable")
        volumes[key] = {"name": name, "created_at": row["created_at"], "labels": row["labels"]}
    selected = (
        SERVICES
        if complete
        else tuple(
            service
            for service in SERVICES
            if any(
                row["name"] == "/" + pack.plan["containers"][service]
                for row in observed["containers"].values()
            )
        )
    )
    if selected and network is None:
        raise RuntimeError("observed native services have no proven dedicated network")
    containers = (
        {
            service: _container(docker, pack, service, network["id"], ready=ready)
            for service in selected
        }
        if network
        else {}
    )
    identities = {row["id"] for row in containers.values()}
    if len(identities) != len(selected) or (
        network is not None and not set(network.get("containers") or {}) <= identities
    ):
        raise RuntimeError("the dedicated network has ambiguous or foreign service members")
    return {
        "containers": containers,
        "network_id": network["id"] if network else None,
        "volumes": volumes,
        "plan_checksum": pack.checksum,
        "complete": len(containers) == len(SERVICES) and len(volumes) == 2 and network is not None,
    }


def verify_stop_inventory(
    before: dict[str, dict[str, Any]], after: dict[str, dict[str, Any]], resources: dict[str, Any]
) -> None:
    if set(before) != {"containers", "volumes", "networks"} or set(after) != set(before):
        raise RuntimeError("complete stop inventories are required")
    owned_ids = {row["id"] for row in resources["containers"].values()}
    for kind in before:
        if set(before[kind]) != set(after[kind]):
            raise RuntimeError("stop cannot add or remove native resources")
        for identity, original in before[kind].items():
            current = after[kind][identity]
            if kind == "containers" and identity in owned_ids:
                original = {k: v for k, v in original.items() if k == "id" or k not in {"running"}}
                current = {k: v for k, v in current.items() if k == "id" or k not in {"running"}}
            elif kind == "networks" and identity == resources["network_id"]:
                original = {k: v for k, v in original.items() if k != "containers"}
                current = {k: v for k, v in current.items() if k != "containers"}
            if current != original:
                raise RuntimeError("stop changed a preexisting resource or persistent identity")
