"""Subprocess memory ports only; no Docker, native capture, service or credential IO."""

from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
import sys
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest

from scripts.m3_infrastructure_capture import INSPECT, Epoch, PinnedDockerCLI
from scripts.m3_infrastructure_semantic_configuration import (
    ALLOWED_ENV_KEYS,
    CONFIGURATION_INSPECT,
    MAX_PROJECTION_BYTES,
    capture_semantic_configuration,
)


def raw(value: object) -> bytes:
    return json.dumps(value, sort_keys=True).encode() + b"\n"


def epoch() -> Epoch:
    return Epoch(
        "a" * 64,
        "sha256:" + "b" * 64,
        "2026-11-02T01:00:00Z",
        "0001-01-01T00:00:00Z",
        True,
        101,
        0,
        False,
        0,
        False,
        {"Type": "local", "Config": {}},
    )


def projection(expected: Epoch) -> dict[str, Any]:
    return dict(
        id=expected.id,
        image=expected.image,
        started_at=expected.started_at,
        running=True,
        hostname="synthetic-owned",
        networks=[
            dict(
                name="synthetic_owned_network",
                network_id="d" * 64,
                ipv4_address="192.0.2.7",
                global_ipv6_address="2001:db8::7",
                aliases=["synthetic-owned", "synthetic-service"],
            )
        ],
        environment=[
            "BIND_ON_IP=0.0.0.0",
            "TEMPORAL_BROADCAST_ADDRESS=synthetic-owned",
            *[key + "=7000" for key in ALLOWED_ENV_KEYS if key.endswith("_PORT")],
        ],
    )


class MemoryRun:
    """Explicit fake response queue for the real fixed-command caller algorithm."""

    def __init__(self, expected: Epoch) -> None:
        self.expected = expected
        self.before = raw(asdict(expected))
        self.after = self.before
        self.projection = raw(projection(expected))
        self.returncode = 0
        self.stderr = b""
        self.error: Exception | None = None
        self.calls: list[list[str]] = []

    def __call__(self, command: list[str], **options: Any) -> subprocess.CompletedProcess[bytes]:
        if command[-2] == INSPECT:
            assert options.pop("close_fds") is (sys.platform != "darwin")
            if sys.platform == "darwin":
                assert command[:4] == [sys.executable, "-I", "-S", "-c"]
                command = command[5:]
        self.calls.append(command)
        assert options == dict(
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
            env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"},
        )
        assert command[3:5] == ["inspect", "--format"]
        assert command[-1] == self.expected.id
        if command[-2] == CONFIGURATION_INSPECT:
            if self.error is not None:
                raise self.error
            return subprocess.CompletedProcess(
                command, self.returncode, self.projection, self.stderr
            )
        assert command[-2] == INSPECT
        return subprocess.CompletedProcess(
            command, 0, self.before if len(self.calls) == 1 else self.after, b""
        )


@pytest.fixture
def memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[PinnedDockerCLI, Epoch, MemoryRun]:
    binary = tmp_path / "synthetic-docker"
    binary.write_bytes(b"synthetic pinned binary; never executed")
    cli = PinnedDockerCLI(
        binary, hashlib.sha256(binary.read_bytes()).hexdigest(), "unix:///synthetic/docker.sock"
    )
    expected = epoch()
    port = MemoryRun(expected)
    monkeypatch.setattr(subprocess, "run", port)
    return cli, expected, port


def test_three_fixed_readonly_inspects_return_exact_originals_and_typed_facts(
    memory: tuple[PinnedDockerCLI, Epoch, MemoryRun],
) -> None:
    cli, expected, port = memory
    result = capture_semantic_configuration(cli, expected)
    assert result.before_inspect_raw == port.before
    assert result.projection_stdout == port.projection
    assert result.after_inspect_raw == port.after
    assert len(port.calls) == 3
    assert [command[-2] for command in port.calls] == [INSPECT, CONFIGURATION_INSPECT, INSPECT]
    assert all(command[:3] == [str(cli.binary), "--host", cli.socket] for command in port.calls)
    assert result.command == tuple(port.calls[1])
    assert result.binary_sha256 == cli.binary_sha256 and result.socket == cli.socket
    assert result.assessment == "configuration_facts_only"
    assert result.facts.hostname == "synthetic-owned" and result.facts.running is True
    assert result.facts.networks[0].ipv4_address == "192.0.2.7"
    assert result.facts.networks[0].aliases == ("synthetic-owned", "synthetic-service")
    assert set(dict(result.facts.environment)) == set(ALLOWED_ENV_KEYS)


def test_fixed_template_selects_only_exact_nonsecret_keys_and_no_command_fields() -> None:
    assert len(ALLOWED_ENV_KEYS) == len(set(ALLOWED_ENV_KEYS)) == 12
    assert '{{$key := index (split . "=") 0}}{{if or ' in CONFIGURATION_INSPECT
    assert all('(eq $key "' + key + '")' in CONFIGURATION_INSPECT for key in ALLOWED_ENV_KEYS)
    assert "{{json .Config.Env}}" not in CONFIGURATION_INSPECT
    assert all(
        field not in CONFIGURATION_INSPECT
        for field in (".Config.Cmd", ".Args", ".Config.Labels", ".Mounts")
    )
    # The memory renderer models filtering, and is explicitly not a native Go-template proof.
    configured = [
        "PASSWORD=example-forbidden-value",
        "MODEL_API_KEY=example-forbidden-value",
        "BIND_ON_IP_SECRET=example-forbidden-value",
        "BIND_ON_IP=127.0.0.1",
    ]
    filtered = [v for v in configured if v.partition("=")[0] in ALLOWED_ENV_KEYS]
    assert filtered == ["BIND_ON_IP=127.0.0.1"]


@pytest.mark.parametrize(
    "changed", ["id", "image", "started_at", "running", "restart_count", "container_pid"]
)
def test_after_epoch_change_cannot_return_configuration_facts(
    memory: tuple[PinnedDockerCLI, Epoch, MemoryRun], changed: str
) -> None:
    cli, expected, port = memory
    value = asdict(expected)
    value[changed] = {
        "id": "f" * 64,
        "image": "sha256:" + "f" * 64,
        "started_at": "2026-11-02T02:00:00Z",
        "running": False,
        "restart_count": 1,
        "container_pid": 102,
    }[changed]
    port.after = raw(value)
    with pytest.raises(ValueError, match="after_epoch"):
        capture_semantic_configuration(cli, expected)
    assert len(port.calls) == 3


@pytest.mark.parametrize("damage", ["exit", "stderr", "timeout", "oversize"])
def test_abnormal_command_is_rejected_after_same_epoch_closing_read(
    memory: tuple[PinnedDockerCLI, Epoch, MemoryRun], damage: str
) -> None:
    cli, expected, port = memory
    if damage == "exit":
        port.returncode = 1
    elif damage == "stderr":
        port.stderr = b"synthetic error output"
    elif damage == "timeout":
        port.error = subprocess.TimeoutExpired(
            "synthetic", 10, output=b"synthetic forbidden partial output"
        )
    else:
        port.projection = b" " * (MAX_PROJECTION_BYTES + 1)
    with pytest.raises(ValueError) as caught:
        capture_semantic_configuration(cli, expected)
    assert "synthetic forbidden" not in str(caught.value)
    assert len(port.calls) == 3


@pytest.mark.parametrize(
    "damage",
    [
        "extra",
        "env_extra",
        "env_duplicate",
        "port",
        "bind",
        "network_extra",
        "network_duplicate",
        "alias_duplicate",
        "IP",
        "running_number",
    ],
)
def test_unknown_duplicate_and_untyped_projection_fields_never_succeed(
    memory: tuple[PinnedDockerCLI, Epoch, MemoryRun], damage: str
) -> None:
    cli, expected, port = memory
    value = projection(expected)
    if damage == "extra":
        value["raw_Env"] = ["PASSWORD=example-forbidden-value"]
    elif damage == "env_extra":
        value["environment"].append("MODEL_API_KEY=example-forbidden-value")
    elif damage == "env_duplicate":
        value["environment"] = ["BIND_ON_IP=127.0.0.1", "BIND_ON_IP=0.0.0.0"]
    elif damage == "port":
        value["environment"] = ["FRONTEND_GRPC_PORT=65536"]
    elif damage == "bind":
        value["environment"] = ["BIND_ON_IP=https://synthetic-invalid@host"]
    elif damage == "network_extra":
        value["networks"][0]["unknown"] = "synthetic body"
    elif damage == "network_duplicate":
        value["networks"].append(copy.deepcopy(value["networks"][0]))
    elif damage == "alias_duplicate":
        value["networks"][0]["aliases"] = ["same", "same"]
    elif damage == "IP":
        value["networks"][0]["ipv4_address"] = "999.1.2.3"
    else:
        value["running"] = 1
    port.projection = raw(value)
    with pytest.raises(ValueError) as caught:
        capture_semantic_configuration(cli, expected)
    assert "example-forbidden-value" not in str(caught.value)


def test_duplicate_JSON_key_and_wrong_projection_epoch(
    memory: tuple[PinnedDockerCLI, Epoch, MemoryRun],
) -> None:
    cli, expected, port = memory
    port.projection = port.projection.replace(
        b'"running": true', b'"running": true, "running": true'
    )
    with pytest.raises(ValueError, match="strict_JSON"):
        capture_semantic_configuration(cli, expected)
    value = projection(expected)
    value["started_at"] = "2026-11-02T02:00:00Z"
    port.projection = raw(value)
    port.calls.clear()
    with pytest.raises(ValueError, match="projection_epoch"):
        capture_semantic_configuration(cli, expected)


def test_invalid_pin_and_nonrunning_expected_epoch_start_no_command(
    memory: tuple[PinnedDockerCLI, Epoch, MemoryRun],
) -> None:
    cli, expected, port = memory
    with pytest.raises(ValueError, match="pinned"):
        capture_semantic_configuration(replace(cli, binary_sha256="f" * 64), expected)
    assert port.calls == []
    with pytest.raises(ValueError, match="expected_running"):
        capture_semantic_configuration(cli, replace(expected, running=False))
    assert port.calls == []


def test_absent_or_explicit_empty_environment_and_null_alias_are_observed_not_inferred(
    memory: tuple[PinnedDockerCLI, Epoch, MemoryRun],
) -> None:
    cli, expected, port = memory
    value = projection(expected)
    value["environment"] = ["FRONTEND_GRPC_PORT="]
    value["networks"][0]["aliases"] = None
    port.projection = raw(value)
    result = capture_semantic_configuration(cli, expected)
    assert result.facts.environment == (("FRONTEND_GRPC_PORT", ""),)
    assert result.facts.networks[0].aliases == ()
    assert result.projection_stdout == port.projection
