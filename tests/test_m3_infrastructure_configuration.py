"""Pure configuration-original codec tests with explicit synthetic memory bytes.

The fixed public expression is independent of the producer; no private file,
Docker, network, application, SQL, credential or model is read or executed.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from dataclasses import FrozenInstanceError, dataclass, replace
from typing import Any

import pytest
from gridcrew_observability.privacy_infrastructure_configuration import (
    encode_configuration_originals,
    read_configuration_originals,
)

# Literal public projection, independently reproduced rather than imported from
# scripts or the codec. Only the twelve fixed nonsecret Temporal values appear.
ENV_KEYS = (
    "BIND_ON_IP",
    "TEMPORAL_BROADCAST_ADDRESS",
    "FRONTEND_GRPC_PORT",
    "FRONTEND_MEMBERSHIP_PORT",
    "INTERNAL_FRONTEND_GRPC_PORT",
    "INTERNAL_FRONTEND_MEMBERSHIP_PORT",
    "MATCHING_GRPC_PORT",
    "MATCHING_MEMBERSHIP_PORT",
    "HISTORY_GRPC_PORT",
    "HISTORY_MEMBERSHIP_PORT",
    "WORKER_GRPC_PORT",
    "WORKER_MEMBERSHIP_PORT",
)
PREDICATE = " ".join('(eq $key "' + key + '")' for key in ENV_KEYS)
FORMAT = (
    '{"id":{{json .Id}},"image":{{json .Image}},'
    '"started_at":{{json .State.StartedAt}},"running":{{json .State.Running}},'
    '"hostname":{{json .Config.Hostname}},"networks":['
    "{{$first := true}}{{range $name, $network := .NetworkSettings.Networks}}"
    "{{if $first}}{{$first = false}}{{else}},{{end}}"
    '{"name":{{json $name}},"network_id":{{json $network.NetworkID}},'
    '"ipv4_address":{{json $network.IPAddress}},'
    '"global_ipv6_address":{{json $network.GlobalIPv6Address}},'
    '"aliases":{{json $network.Aliases}}}{{end}}],"environment":['
    "{{$firstEnv := true}}{{range .Config.Env}}"
    '{{$key := index (split . "=") 0}}{{if or ' + PREDICATE + "}}"
    "{{if $firstEnv}}{{$firstEnv = false}}{{else}},{{end}}{{json .}}{{end}}{{end}}]}"
)
FORMAT_SHA = "dfd818a48d701dcb21b1f9b13338eb62e069f9c324c4dc024f3f3f04248694ce"
BINARY = "/synthetic-not-executed/docker"
SOCKET = "unix:///synthetic-not-opened/docker.sock"
BINARY_SHA = "b" * 64


def raw(value: Any) -> bytes:
    return json.dumps(value, indent=2, ensure_ascii=False).encode() + b"\n"


def native_epoch() -> dict[str, object]:
    return dict(
        id="a" * 64,
        image="sha256:" + "c" * 64,
        started_at="2026-11-02T01:00:00Z",
        finished_at="0001-01-01T00:00:00Z",
        running=True,
        container_pid=444,
        exit_code=0,
        oom=False,
        restart_count=0,
        tty=False,
        logging={"Type": "local", "Config": {}},
    )


def projection() -> dict[str, Any]:
    original = native_epoch()
    return dict(
        **{key: original[key] for key in ("id", "image", "started_at", "running")},
        hostname="synthetic-temporal",
        networks=[
            dict(
                name="synthetic-primary",
                network_id="d" * 64,
                ipv4_address="172.18.0.2",
                global_ipv6_address="",
                aliases=["synthetic-temporal"],
            ),
            dict(
                name="synthetic-secondary",
                network_id="e" * 64,
                ipv4_address="",
                global_ipv6_address="fd00::2",
                aliases=None,
            ),
        ],
        environment=[
            "BIND_ON_IP=",
            "FRONTEND_GRPC_PORT=",
            "WORKER_MEMBERSHIP_PORT=6939",
            "TEMPORAL_BROADCAST_ADDRESS=synthetic-temporal",
        ],
    )


@dataclass(frozen=True)
class MemoryCapture:
    before_inspect_raw: bytes
    projection_stdout: bytes
    after_inspect_raw: bytes
    command: tuple[str, ...]
    binary_sha256: str = BINARY_SHA
    socket: str = SOCKET
    facts: object = "synthetic-untrusted-client-facts-must-be-ignored"


def capture() -> MemoryCapture:
    return MemoryCapture(
        raw(native_epoch()),
        raw(projection()),
        raw(native_epoch()),
        (BINARY, "--host", SOCKET, "inspect", "--format", FORMAT, "a" * 64),
    )


def read(body: bytes, **changes: Any) -> Any:
    values: dict[str, Any] = dict(
        resource={"id": "a" * 64, "image_id": "sha256:" + "c" * 64},
        expected_epoch=native_epoch(),
        docker_binary=BINARY,
        docker_socket=SOCKET,
        docker_binary_sha256=BINARY_SHA,
    )
    values.update(changes)
    return read_configuration_originals(body, **values)


def test_independent_fixed_public_projection_has_exact_frozen_checksum() -> None:
    assert hashlib.sha256(FORMAT.encode()).hexdigest() == FORMAT_SHA


def test_memory_originals_roundtrip_preserves_empty_values_null_alias_and_frozen_facts() -> None:
    original = capture()
    body = encode_configuration_originals(original)
    envelope = json.loads(body)
    assert set(envelope) == {"profile", "originals", "command", "binary_sha256", "socket"}
    assert envelope["profile"] == "gridcrew.infrastructure-configuration.v1"
    assert set(envelope["originals"]) == {
        "before_inspect_raw",
        "projection_stdout",
        "after_inspect_raw",
    }
    assert b"synthetic-untrusted-client-facts" not in body
    for field in ("before_inspect_raw", "projection_stdout", "after_inspect_raw"):
        member = envelope["originals"][field]
        original_raw = getattr(original, field)
        assert set(member) == {"base64", "bytes", "sha256"}
        assert member == dict(
            base64=base64.b64encode(original_raw).decode(),
            bytes=len(original_raw),
            sha256=hashlib.sha256(original_raw).hexdigest(),
        )
    assert "facts" not in envelope and "hostname" not in envelope and "networks" not in envelope
    facts = read(body)
    assert (facts.id, facts.image, facts.started_at, facts.running) == (
        "a" * 64,
        "sha256:" + "c" * 64,
        native_epoch()["started_at"],
        True,
    )
    assert facts.hostname == "synthetic-temporal" and facts.networks[1].aliases == ()
    assert facts.networks[0].aliases == ("synthetic-temporal",)
    assert dict(facts.environment)["BIND_ON_IP"] == ""
    assert dict(facts.environment)["FRONTEND_GRPC_PORT"] == ""
    assert dict(facts.environment)["WORKER_MEMBERSHIP_PORT"] == "6939"
    with pytest.raises(FrozenInstanceError):
        facts.hostname = "changed"
    with pytest.raises(FrozenInstanceError):
        facts.networks[0].aliases = ("changed",)
    assert original.projection_stdout == raw(projection())


@pytest.mark.parametrize("defect", ["unknown", "duplicate", "nonfinite"])
def test_unknown_duplicate_or_nonfinite_envelope_does_not_decode(defect: str) -> None:
    encoded = encode_configuration_originals(capture())
    value = json.loads(encoded)
    if defect == "unknown":
        value["unreviewed"] = True
        body = raw(value)
    elif defect == "duplicate":
        key = next(iter(value))
        body = (
            encoded.rstrip()[:-1]
            + b","
            + json.dumps(key).encode()
            + b":"
            + json.dumps(value[key]).encode()
            + b"}"
        )
    else:
        value["binary_sha256"] = float("nan")
        body = raw(value)
    with pytest.raises(ValueError):
        read(body)


@pytest.mark.parametrize(
    "defect", ["resource", "expected_epoch", "binary", "socket", "hash", "format"]
)
def test_original_epoch_resource_command_format_and_pins_must_all_match(defect: str) -> None:
    original, changes = capture(), dict[str, Any]()
    if defect == "resource":
        changes["resource"] = {"id": "f" * 64, "image_id": "sha256:" + "c" * 64}
    elif defect == "expected_epoch":
        changes["expected_epoch"] = {**native_epoch(), "started_at": "2026-11-02T01:00:01Z"}
    elif defect == "binary":
        changes["docker_binary"] = "/other-not-executed/docker"
    elif defect == "socket":
        changes["docker_socket"] = "unix:///other-not-opened/docker.sock"
    elif defect == "hash":
        changes["docker_binary_sha256"] = "0" * 64
    else:
        original = replace(
            original, command=(*original.command[:5], FORMAT + " ", original.command[-1])
        )
    with pytest.raises(ValueError):
        read(encode_configuration_originals(original), **changes)


@pytest.mark.parametrize(
    "defect",
    [
        "secret_env",
        "too_many_env",
        "duplicate_network",
        "ipv4_family",
        "ipv6_family",
        "extra_projection",
        "epoch",
    ],
)
def test_semantically_changed_projection_never_becomes_configuration_facts(defect: str) -> None:
    value = projection()
    if defect == "secret_env":
        value["environment"].append("DATABASE_PASSWORD=synthetic-not-a-secret")
    elif defect == "too_many_env":
        value["environment"] = ["BIND_ON_IP="] * 13
    elif defect == "duplicate_network":
        value["networks"].append(copy.deepcopy(value["networks"][0]))
    elif defect == "ipv4_family":
        value["networks"][0]["ipv4_address"] = "fd00::2"
    elif defect == "ipv6_family":
        value["networks"][1]["global_ipv6_address"] = "172.18.0.2"
    elif defect == "extra_projection":
        value["Cmd"] = ["synthetic-unreviewed"]
    else:
        value["running"] = False
    with pytest.raises(ValueError):
        read(encode_configuration_originals(replace(capture(), projection_stdout=raw(value))))


@pytest.mark.parametrize(
    "defect", ["hash", "length", "base64", "unknown_member", "duplicate_member"]
)
def test_original_byte_envelopes_cannot_change_hash_length_encoding_or_shape(defect: str) -> None:
    value = json.loads(encode_configuration_originals(capture()))
    member = value["originals"]["projection_stdout"]
    if defect == "hash":
        member["sha256"] = "0" * 64
    elif defect == "length":
        member["bytes"] += 1
    elif defect == "base64":
        member["base64"] = "!not-standard-base64!"
    elif defect == "unknown_member":
        member["parsed_facts"] = {}
    body = raw(value)
    if defect == "duplicate_member":
        body = json.dumps(value, separators=(",", ":")).encode()
        encoded_member = json.dumps(member, separators=(",", ":")).encode()
        duplicated = encoded_member[:-1] + b',"bytes":' + str(member["bytes"]).encode() + b"}"
        assert encoded_member in body
        body = body.replace(encoded_member, duplicated, 1)
    with pytest.raises(ValueError):
        read(body)


@pytest.mark.parametrize(
    "field,size", [("before_inspect_raw", 32769), ("projection_stdout", 65537)]
)
def test_each_complete_native_original_keeps_its_independent_byte_bound(
    field: str, size: int
) -> None:
    malformed = (
        replace(capture(), before_inspect_raw=b" " * size)
        if field == "before_inspect_raw"
        else replace(capture(), projection_stdout=b" " * size)
    )
    with pytest.raises(ValueError):
        read(encode_configuration_originals(malformed))
