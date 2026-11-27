"""No running actor or unrelated resource change can pass the M3 restore gate."""

from __future__ import annotations

import copy
import socket
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, Mock

import pytest

from scripts import m2_backup_restore as shared
from scripts import verify_m3_persistent_restore as recovery
from scripts.m3_backup_scope import OriginalM3BackupGuard
from tests.test_m3_backup_scope import original_scope


def test_history_identity_preserves_all_values_and_event_order_across_SDK_serializations() -> None:
    original = b'{"events":[{"id":"1","fields":{"actor":true,"count":1}},{"id":"2"}]}'
    reordered_keys = '{"events":[{"fields":{"count":1,"actor":true},"id":"1"},{"id":"2"}]}'
    digest = recovery.history_content_sha256(original)
    assert recovery.history_content_sha256(reordered_keys) == digest
    for altered in (
        original.replace(b"true", b"1"),
        original.replace(b'"count":1', b'"count":2'),
        original.replace(b',"count":1', b""),
        b'{"events":[{"id":"2"},{"id":"1","fields":{"actor":true,"count":1}}]}',
    ):
        assert recovery.history_content_sha256(altered) != digest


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
        endpoints[identity] = {
            "EndpointID": "original",
            "IPv4Address": "10.0.0.1/24",
            "MacAddress": "02:00:00:00:00:01",
        }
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


@pytest.mark.parametrize("mode", ["dynamic", "static", "same_endpoint", "no_restart"])
def test_address_change_is_limited_to_a_reallocated_dynamic_MAC(tmp_path: Path, mode: str) -> None:
    guard, before = inventory(tmp_path)
    after = copy.deepcopy(before)
    identity = guard.resources["containers"]["keycloak"]["id"]
    endpoint = after["networks"][guard.resources["network_id"]]["containers"][identity]
    endpoint["MacAddress"] = "02:00:00:00:00:02"
    if mode != "same_endpoint":
        endpoint["EndpointID"] = "reattached"
    if mode != "no_restart":
        after["containers"][identity]["started"] = "restored"
    if mode == "static":
        guard.pack.compose["services"]["keycloak"]["mac_address"] = "02:00:00:00:00:01"
    if mode == "dynamic":
        recovery.resource_equivalence(before, after, guard)
    else:
        with pytest.raises(RuntimeError, match="resource changed"):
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


def test_unscored_source_stops_before_target_or_backup_creation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard = Mock(spec=OriginalM3BackupGuard)
    guard.pack.plan = {"project": "owned", "namespace": "business", "ports": {"postgres": 35432}}
    guard.pack.host = {"GRIDCREW_TEMPORAL_ADDRESS": "unused"}
    guard.original_inventory.return_value = {
        key: {"state": {"Running": True, "Health": {"Status": "healthy"}}}
        for key in ("postgres", "keycloak", "temporal", "seaweedfs")
    }
    source = Mock(databases={"gridcrew": "source-only"})
    monkeypatch.setattr(recovery, "environment", Mock(return_value=source))
    monkeypatch.setattr(recovery, "require_no_actors", Mock())
    monkeypatch.setattr(recovery, "require_native_idle", AsyncMock())
    check = AsyncMock(side_effect=shared.BackupError("M3 formal evaluation results are absent"))
    monkeypatch.setattr(recovery, "require_source_score_rows", check)
    resources = Mock(side_effect=AssertionError("Target or source service was touched"))
    monkeypatch.setattr(recovery, "docker_resource_inventory", resources)
    monkeypatch.setattr(recovery, "compose", resources)
    monkeypatch.setattr(shared, "_docker", resources)
    new_cut = tmp_path / "new-cut"
    with pytest.raises(shared.BackupError, match="formal evaluation results are absent"):
        recovery.run(guard, new_cut)
    guard.original_inventory.assert_called_once_with()
    check.assert_awaited_once_with("source-only", before_first_score=False)
    resources.assert_not_called()
    assert not new_cut.exists()


def test_failed_retained_pin_never_interrupts_original_services(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guard = Mock(spec=OriginalM3BackupGuard)
    guard.pack.plan = {"project": "owned", "namespace": "business", "ports": {"postgres": 35432}}
    monkeypatch.setattr(recovery, "environment", Mock())
    quiesce = Mock(side_effect=AssertionError("online recovery must not stop original actors"))
    monkeypatch.setattr(recovery, "require_no_actors", quiesce)
    (tmp_path / "manifest.json").write_text("{}")
    with pytest.raises(shared.BackupError, match="retained manifest checksum"):
        recovery.run(guard, tmp_path / "new-target", sealed_backup=(tmp_path, "0" * 64))
    quiesce.assert_not_called()
    guard.original_inventory.assert_not_called()
    assert not (tmp_path / "new-target").exists()


@pytest.mark.parametrize("with_inventory", [False, True])
def test_source_recovery_can_start_only_exact_original_temporal_and_IdP(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_inventory: bool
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
    _, original = inventory(tmp_path)
    temporal = guard.resources["containers"]["temporal"]["id"]
    idp = guard.resources["containers"]["keycloak"]["id"]
    original["networks"][guard.resources["network_id"]]["containers"][temporal]["IPv4Address"] = (
        "10.0.0.12/24"
    )
    recovery.restore_original_services(guard, original if with_inventory else None)
    assert calls == ([idp, temporal] if with_inventory else [temporal, idp])
