"""No running actor or unrelated resource change can pass the M3 restore gate."""

from __future__ import annotations

import copy
import socket
from pathlib import Path
from typing import Any, cast

import pytest

from scripts import m2_backup_restore as shared
from scripts import verify_m3_persistent_restore as recovery
from scripts.m3_backup_scope import OriginalM3BackupGuard
from tests.test_m3_backup_scope import original_scope


def inventory(tmp_path: Path) -> tuple[Any, dict[str, Any]]:
    guard, rows, _ = original_scope(tmp_path)
    network = guard.resources["network_id"]
    before: dict[str, Any] = {"containers": {}, "networks": {}, "volumes": {}}
    endpoints = {}
    for name, row in rows.items():
        identity = row["id"]
        before["containers"][identity] = {
            "id": identity,
            "name": name,
            "started": "original",
            "running": True,
        }
        endpoints[identity] = {"EndpointID": "original", "IPv4Address": "10.0.0.1/24"}
    before["networks"][network] = {"id": network, "name": "owned", "containers": endpoints}
    before["networks"]["b" * 64] = {"id": "b" * 64, "name": "bridge", "containers": {}}
    return guard, before


def test_only_two_exact_owned_start_times_and_endpoint_ids_can_change(tmp_path: Path) -> None:
    guard, before = inventory(tmp_path)
    after = copy.deepcopy(before)
    for name in ("temporal", "keycloak"):
        identity = guard.resources["containers"][name]["id"]
        after["containers"][identity]["started"] = "restored"
        after["networks"][guard.resources["network_id"]]["containers"][identity]["EndpointID"] = (
            "restored"
        )
    recovery.resource_equivalence(before, after, guard)


@pytest.mark.parametrize("change", ["bridge", "extra_restart", "removed", "new", "address"])
def test_bridge_foreign_or_unapproved_source_change_is_never_ignored(
    tmp_path: Path, change: str
) -> None:
    guard, before = inventory(tmp_path)
    after = copy.deepcopy(before)
    identity = guard.resources["containers"]["postgres"]["id"]
    if change == "bridge":
        after["networks"]["b" * 64]["id"] = "changed"
    elif change == "extra_restart":
        after["containers"][identity]["started"] = "changed"
    elif change == "removed":
        del after["containers"][identity]
    elif change == "new":
        after["volumes"]["foreign"] = {"name": "foreign"}
    else:
        target = guard.resources["containers"]["temporal"]["id"]
        after["networks"][guard.resources["network_id"]]["containers"][target]["IPv4Address"] = (
            "changed"
        )
    with pytest.raises(RuntimeError):
        recovery.resource_equivalence(before, after, guard)


def test_running_actor_refuses_before_any_Docker_or_native_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Socket:
        def __enter__(self) -> Socket:
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def settimeout(self, timeout: float) -> None:
            pass

        def connect_ex(self, address: tuple[str, int]) -> int:
            return 0 if address[1] == 39104 else 1

    monkeypatch.setattr(socket, "socket", Socket)
    # An object without any guard methods proves no later infrastructure code ran.
    with pytest.raises(RuntimeError, match="still listening"):
        recovery.run(cast(OriginalM3BackupGuard, AnyGuard()), tmp_path / "new-cut")
    assert not (tmp_path / "new-cut").exists()


class AnyGuard:
    pass


def test_source_recovery_can_start_only_exact_original_temporal_and_IdP(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard, rows, _ = original_scope(tmp_path)
    rows["temporal"]["state"]["Running"] = False
    rows["keycloak"]["state"]["Running"] = False
    monkeypatch.setattr(shared, "containers_for_verified_project", lambda _: rows)
    calls = []

    def start(arguments: list[str]) -> str:
        assert arguments[0] == "start" and len(arguments) == 2
        calls.append(arguments[1])
        for row in rows.values():
            if row["id"] == arguments[1]:
                row["state"]["Running"] = True
        return ""

    monkeypatch.setattr(shared, "_docker", start)
    recovery.restore_original_services(guard)
    assert calls == [guard.resources["containers"][name]["id"] for name in ("temporal", "keycloak")]
