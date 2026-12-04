"""Bounded original-byte configuration codec; no IO or native/privacy authority.

Only the fixed nonsecret Docker projection is accepted. The protected caller
selects the raw producer object and independently verified container opening;
neither encoded claims nor these immutable facts are a source capability.
"""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, Never, Protocol, cast

PROFILE = "gridcrew.infrastructure-configuration.v1"
CONFIGURATION_INSPECT_SHA256 = "dfd818a48d701dcb21b1f9b13338eb62e069f9c324c4dc024f3f3f04248694ce"
MAX_BLOB_BYTES = 262144
ALLOWED_ENV_KEYS = frozenset(
    {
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
    }
)
_ORIGINAL_BOUNDS = {
    "before_inspect_raw": 32768,
    "projection_stdout": 65536,
    "after_inspect_raw": 32768,
}
_EPOCH_FIELDS = frozenset(
    {
        "id",
        "image",
        "started_at",
        "finished_at",
        "running",
        "container_pid",
        "exit_code",
        "oom",
        "restart_count",
        "tty",
        "logging",
    }
)
_HEX = re.compile(r"[0-9a-f]{64}")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}")


class ConfigurationCapture(Protocol):
    @property
    def before_inspect_raw(self) -> bytes: ...

    @property
    def projection_stdout(self) -> bytes: ...

    @property
    def after_inspect_raw(self) -> bytes: ...

    @property
    def command(self) -> tuple[str, ...]: ...

    @property
    def binary_sha256(self) -> str: ...

    @property
    def socket(self) -> str: ...


@dataclass(frozen=True, slots=True)
class ConfigurationNetwork:
    name: str
    network_id: str
    ipv4_address: str
    global_ipv6_address: str
    aliases: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConfigurationFacts:
    id: str
    image: str
    started_at: str
    running: Literal[True]
    hostname: str
    networks: tuple[ConfigurationNetwork, ...]
    environment: tuple[tuple[str, str], ...]


def _need(value: Any, code: str) -> None:
    if not value:
        raise ValueError(code)


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in values:
        _need(key not in result, "configuration_duplicate_JSON_key")
        result[key] = value
    return result


def _nonfinite(_: str) -> Never:
    raise ValueError("configuration_nonfinite_JSON")


def _object(raw: bytes, bound: int) -> dict[str, Any]:
    _need(type(raw) is bytes and len(raw) <= bound, "configuration_original_byte_bound")
    try:
        value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite)
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("configuration_strict_JSON_required") from None
    _need(type(value) is dict, "configuration_exact_object_required")
    return cast(dict[str, Any], value)


def _time(value: Any) -> bool:
    if type(value) is not str or not 20 <= len(value) <= 40:
        return False
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).tzinfo is not None
    except ValueError:
        return False


def _epoch(raw: bytes) -> dict[str, Any]:
    value = _object(raw, 32768)
    _need(set(value) == _EPOCH_FIELDS, "configuration_complete_epoch_fields_required")
    _need(
        type(value["id"]) is str
        and _HEX.fullmatch(value["id"])
        and type(value["image"]) is str
        and re.fullmatch(r"sha256:[0-9a-f]{64}", value["image"])
        and _time(value["started_at"])
        and not value["started_at"].startswith("0001-")
        and _time(value["finished_at"])
        and value["running"] is True
        and value["oom"] is False
        and value["tty"] is False
        and all(type(value[k]) is int for k in ("container_pid", "exit_code", "restart_count"))
        and value["container_pid"] > 0
        and value["restart_count"] == 0,
        "configuration_typed_running_epoch_required",
    )
    logging = value["logging"]
    _need(
        type(logging) is dict
        and set(logging) == {"Type", "Config"}
        and logging["Type"] == "local"
        and logging["Config"] in ({}, {"mode": "blocking"}),
        "configuration_exact_logging_profile_required",
    )
    return value


def _label(value: Any) -> str:
    _need(type(value) is str and _LABEL.fullmatch(value), "configuration_label_shape_required")
    return cast(str, value)


def _ip(value: Any, version: int) -> str:
    _need(type(value) is str and len(value) <= 45, "configuration_IP_shape_required")
    if value:
        try:
            _need(ipaddress.ip_address(value).version == version, "configuration_IP_family_differs")
        except ValueError:
            raise ValueError("configuration_IP_family_or_shape_differs") from None
    return cast(str, value)


def _environment(items: Any) -> tuple[tuple[str, str], ...]:
    _need(type(items) is list and len(items) <= 12, "configuration_env_shape_required")
    result: dict[str, str] = {}
    for item in items:
        _need(type(item) is str and len(item) <= 300, "configuration_env_string_required")
        key, separator, value = item.partition("=")
        _need(
            separator and key in ALLOWED_ENV_KEYS and key not in result,
            "configuration_env_key_or_duplicate",
        )
        if value:
            if key.endswith("_PORT"):
                _need(
                    re.fullmatch(r"[0-9]{1,5}", value) and 1 <= int(value) <= 65535,
                    "configuration_port_shape_required",
                )
            else:
                try:
                    ipaddress.ip_address(value)
                except ValueError:
                    _need(key == "TEMPORAL_BROADCAST_ADDRESS", "configuration_bind_IP_required")
                    _label(value)
        result[key] = value
    return tuple(sorted(result.items()))


def _projection(raw: bytes, epoch: dict[str, Any]) -> ConfigurationFacts:
    value = _object(raw, 65536)
    _need(
        set(value)
        == {"id", "image", "started_at", "running", "hostname", "networks", "environment"},
        "configuration_exact_projection_fields_required",
    )
    _need(
        (value["id"], value["image"], value["started_at"], value["running"])
        == (epoch["id"], epoch["image"], epoch["started_at"], True)
        and value["running"] is True,
        "configuration_projection_epoch_differs",
    )
    items = value["networks"]
    _need(type(items) is list and len(items) <= 16, "configuration_network_shape_required")
    networks, names, identities = [], set(), set()
    for item in items:
        _need(
            type(item) is dict
            and set(item)
            == {"name", "network_id", "ipv4_address", "global_ipv6_address", "aliases"},
            "configuration_exact_network_fields_required",
        )
        name, identity = _label(item["name"]), item["network_id"]
        _need(
            type(identity) is str
            and _HEX.fullmatch(identity)
            and name not in names
            and identity not in identities,
            "configuration_network_identity_differs",
        )
        aliases = item["aliases"]
        _need(
            aliases is None or (type(aliases) is list and len(aliases) <= 16),
            "configuration_alias_shape_required",
        )
        alias_values = tuple(_label(alias) for alias in aliases or [])
        _need(len(alias_values) == len(set(alias_values)), "configuration_duplicate_alias")
        names.add(name)
        identities.add(identity)
        networks.append(
            ConfigurationNetwork(
                name,
                identity,
                _ip(item["ipv4_address"], 4),
                _ip(item["global_ipv6_address"], 6),
                alias_values,
            )
        )
    return ConfigurationFacts(
        epoch["id"],
        epoch["image"],
        epoch["started_at"],
        True,
        _label(value["hostname"]),
        tuple(networks),
        _environment(value["environment"]),
    )


def read_configuration_originals(
    raw: bytes,
    *,
    resource: Mapping[str, str],
    expected_epoch: Mapping[str, Any],
    docker_binary: str,
    docker_socket: str,
    docker_binary_sha256: str,
) -> ConfigurationFacts:
    """Recheck selected raw originals against the independently verified opening."""
    blob = _object(raw, MAX_BLOB_BYTES)
    _need(
        set(blob) == {"profile", "originals", "command", "binary_sha256", "socket"}
        and blob["profile"] == PROFILE,
        "configuration_blob_profile_or_fields_required",
    )
    members = blob["originals"]
    _need(
        type(members) is dict and set(members) == set(_ORIGINAL_BOUNDS),
        "configuration_three_originals_required",
    )
    originals = {}
    for name, bound in _ORIGINAL_BOUNDS.items():
        member = members[name]
        _need(
            type(member) is dict
            and set(member) == {"base64", "bytes", "sha256"}
            and type(member["base64"]) is str
            and type(member["bytes"]) is int
            and 0 <= member["bytes"] <= bound
            and type(member["sha256"]) is str
            and _HEX.fullmatch(member["sha256"]),
            "configuration_original_reference_shape_required",
        )
        try:
            body = base64.b64decode(member["base64"], validate=True)
        except (ValueError, UnicodeError):
            raise ValueError("configuration_original_base64_required") from None
        _need(
            len(body) == member["bytes"]
            and _sha(body) == member["sha256"]
            and base64.b64encode(body).decode("ascii") == member["base64"],
            "configuration_original_bytes_or_hash_differs",
        )
        originals[name] = body
    before, after = (
        _epoch(originals[name]) for name in ("before_inspect_raw", "after_inspect_raw")
    )
    _need(
        before == after == dict(expected_epoch)
        and (before["id"], before["image"]) == (resource["id"], resource["image_id"]),
        "configuration_original_resource_or_opening_epoch_differs",
    )
    command = blob["command"]
    _need(
        type(command) is list
        and len(command) == 7
        and all(type(arg) is str for arg in command)
        and type(docker_binary) is str
        and docker_binary.startswith("/")
        and type(docker_socket) is str
        and docker_socket.startswith("unix:///")
        and type(docker_binary_sha256) is str
        and _HEX.fullmatch(docker_binary_sha256)
        and command[:5] == [docker_binary, "--host", docker_socket, "inspect", "--format"]
        and command[6] == before["id"]
        and _sha(command[5].encode()) == CONFIGURATION_INSPECT_SHA256
        and blob["socket"] == docker_socket
        and blob["binary_sha256"] == docker_binary_sha256,
        "configuration_exact_pinned_command_required",
    )
    return _projection(originals["projection_stdout"], before)


def encode_configuration_originals(capture: ConfigurationCapture) -> bytes:
    """Encode only the three raw originals and pinned command, never capture.facts."""
    _need(
        type(capture.command) is tuple
        and len(capture.command) == 7
        and all(type(arg) is str for arg in capture.command)
        and type(capture.binary_sha256) is str
        and _HEX.fullmatch(capture.binary_sha256)
        and type(capture.socket) is str
        and capture.socket.startswith("unix:///"),
        "configuration_original_command_tuple_required",
    )
    originals = {name: getattr(capture, name) for name in _ORIGINAL_BOUNDS}
    _need(
        all(
            type(body) is bytes and len(body) <= _ORIGINAL_BOUNDS[name]
            for name, body in originals.items()
        ),
        "configuration_original_byte_bound",
    )
    blob = {
        "profile": PROFILE,
        "originals": {
            name: {
                "base64": base64.b64encode(body).decode("ascii"),
                "bytes": len(body),
                "sha256": _sha(body),
            }
            for name, body in originals.items()
        },
        "command": list(capture.command),
        "binary_sha256": capture.binary_sha256,
        "socket": capture.socket,
    }
    raw = json.dumps(blob, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    before = _epoch(originals["before_inspect_raw"])
    read_configuration_originals(
        raw,
        resource={"id": before["id"], "image_id": before["image"]},
        expected_epoch=before,
        docker_binary=capture.command[0],
        docker_socket=capture.socket,
        docker_binary_sha256=capture.binary_sha256,
    )
    return raw
