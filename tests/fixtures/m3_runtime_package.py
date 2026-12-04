"""Explicit synthetic Docker/socket ports; never evidence of real infrastructure."""

from __future__ import annotations

import copy
import hashlib
from typing import Any

from scripts.m3_runtime_support import LONG_SERVICES, RuntimePack
from scripts.verify_m3_database import Docker


def identity(value: str) -> str:
    return hashlib.sha256(("synthetic-runtime-port:" + value).encode()).hexdigest()


class SyntheticDocker(Docker):
    def __init__(self, pack: RuntimePack) -> None:
        self.pack = pack
        self.command = ["synthetic-docker-port", "--host", "unix:///synthetic-runtime.sock"]
        self.calls: list[list[str]] = []
        self.started = False
        self.fail_up = False
        self.job_wait_output = "0\n0\n"
        self.mutate_foreign_on_stop = False
        self.foreign_running = True
        self.foreign_network_member = False
        self.network_id = identity("network")
        self.volumes: dict[str, dict[str, Any]] = {}
        for key, name in pack.plan["volumes"].items():
            self.volumes[name] = {
                "name": name,
                "driver": "local",
                "created_at": "synthetic-volume-created-once",
                "labels": {
                    **pack.compose["volumes"][key]["labels"],
                    "com.docker.compose.project": pack.plan["project"],
                    "com.docker.compose.volume": key,
                },
            }
        self.network = {
            "id": self.network_id,
            "name": pack.plan["network"],
            "driver": "bridge",
            "labels": {
                **pack.compose["networks"]["private"]["labels"],
                "com.docker.compose.project": pack.plan["project"],
                "com.docker.compose.network": "private",
            },
        }
        self.containers: dict[str, dict[str, Any]] = {}
        self.images: dict[str, dict[str, Any]] = {}
        for service, spec in pack.compose["services"].items():
            image_id = "sha256:" + identity(spec["image"])
            reference, digest = spec["image"].rsplit("@", 1)
            self.images[spec["image"]] = {
                "id": image_id,
                "repo_digests": [reference.rsplit(":", 1)[0] + "@" + digest],
            }
            bindings: dict[str, list[dict[str, str]]] = {}
            for port in spec.get("ports", []):
                host, number, target = port.split(":")
                bindings[target + "/tcp"] = [{"HostIp": host, "HostPort": number}]
            mounts: list[dict[str, Any]] = []
            for mount in spec.get("volumes", []):
                volume = mount["type"] == "volume"
                mounts.append(
                    {
                        "Type": mount["type"],
                        "Name" if volume else "Source": pack.plan["volumes"][mount["source"]]
                        if volume
                        else mount["source"],
                        "Destination": mount["target"],
                        "RW": not mount.get("read_only", False),
                    }
                )
            self.containers[service] = {
                "id": identity(service),
                "name": "/" + pack.plan["containers"][service],
                "image": image_id,
                "reference": spec["image"],
                "labels": {
                    **spec["labels"],
                    "com.docker.compose.project": pack.plan["project"],
                    "com.docker.compose.service": service,
                },
                "running": service in LONG_SERVICES,
                "paused": False,
                "exit_code": 0,
                "health": {"Status": "healthy"} if service in LONG_SERVICES else None,
                "ports": bindings,
                "network_mode": pack.plan["network"],
                "restart": "no",
                "mounts": mounts,
                "networks": {pack.plan["network"]: {"NetworkID": self.network_id}},
            }

    def call(
        self, arguments: list[str], *, timeout: int = 30, input_text: str | None = None
    ) -> str:
        self.calls.append(list(arguments))
        if arguments[0] == "compose":
            if "--wait" in arguments:
                assert arguments[-4:] == ["postgres", "keycloak", "temporal", "seaweedfs"]
            else:
                assert arguments[-3:] == ["--no-deps", "keycloak-init", "temporal-namespace"]
            self.started = True
            if self.fail_up:
                raise RuntimeError("explicit synthetic infrastructure health failure")
            return "synthetic-up"
        if arguments[0] == "wait":
            assert arguments[1:] == [
                self.containers[name]["id"] for name in ("keycloak-init", "temporal-namespace")
            ]
            return self.job_wait_output
        if arguments[:2] == ["container", "stop"]:
            matches = [row for row in self.containers.values() if row["id"] == arguments[-1]]
            assert len(matches) == 1
            matches[0]["running"] = False
            if self.mutate_foreign_on_stop:
                self.foreign_running = False
            return "synthetic-stop"
        if arguments[0] == "logs":
            assert arguments[-1] == self.containers["keycloak-init"]["id"]
            return 'Synthetic local IdP job\n{\n "id": "33000000-0000-4000-8000-000000000001"\n}\n'
        raise AssertionError("unexpected synthetic Docker command: " + arguments[0])

    def rows(self, arguments: list[str]) -> list[dict[str, Any]]:
        self.calls.append(list(arguments))
        if arguments[0] == "inspect":
            rows = [r for r in self.containers.values() if r["name"] == "/" + arguments[-1]]
        elif arguments[:2] == ["image", "inspect"]:
            rows = [self.images[arguments[-1]]]
        elif arguments[:2] == ["volume", "inspect"]:
            rows = [self.volumes[arguments[-1]]]
        elif arguments[:2] == ["network", "inspect"]:
            members = {
                r["id"]: {"Name": r["name"]} for r in self.containers.values() if r["running"]
            }
            if self.foreign_network_member:
                members[identity("unreviewed-member")] = {"Name": "unreviewed"}
            rows = [{**self.network, "containers": members}]
        else:
            raise AssertionError("unexpected synthetic inspect")
        assert len(rows) == 1
        return copy.deepcopy(rows)

    def inventory(self) -> dict[str, dict[str, Any]]:
        before: dict[str, dict[str, Any]] = {
            "containers": {
                identity("foreign"): {
                    "id": identity("foreign"),
                    "name": "/user-keep",
                    "image": "unchanged",
                    "running": self.foreign_running,
                    "paused": False,
                    "started": "same",
                    "restarts": 0,
                    "project": "user-other",
                }
            },
            "volumes": {"user-data": {"name": "user-data", "driver": "local", "labels": {}}},
            "networks": {
                identity("bridge"): {
                    "id": identity("bridge"),
                    "name": "bridge",
                    "driver": "bridge",
                    "labels": {},
                    "containers": {},
                    "subnets": [],
                }
            },
        }
        if self.started:
            for row in self.containers.values():
                before["containers"][row["id"]] = {
                    k: row[k] for k in ("id", "name", "image", "running", "paused")
                }
                before["containers"][row["id"]].update(
                    started="same", restarts=0, project=self.pack.plan["project"]
                )
            before["volumes"].update(
                {
                    name: {k: r[k] for k in ("name", "driver", "labels")}
                    for name, r in self.volumes.items()
                }
            )
            before["networks"][self.network_id] = {
                **self.network,
                "subnets": [],
                "containers": {
                    r["id"]: {"Name": r["name"]} for r in self.containers.values() if r["running"]
                },
            }
        return copy.deepcopy(before)


class SyntheticSocket:
    def __enter__(self) -> SyntheticSocket:
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def bind(self, address: object) -> None:
        pass
