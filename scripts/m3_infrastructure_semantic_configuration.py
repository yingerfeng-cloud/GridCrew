"""One fixed nonsecret Docker configuration projection, never a native/privacy permit.

No command runs on import. Raw bytes are returned only after strict validation;
the fixed Go template never emits full Env, Cmd, Args, labels, or credentials.
Callers must archive originals through the existing protected same-Run pipeline.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Never, cast

from scripts.m3_infrastructure_capture import Epoch, PinnedDockerCLI, epoch_gap

# temporalio/temporal v1.31.2 docker/config_template.yaml:168,272-308.
# No database, auth, model, or arbitrary prefix-matched environment variables.
ALLOWED_ENV_KEYS = (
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
_ENV_PREDICATE = " ".join('(eq $key "' + key + '")' for key in ALLOWED_ENV_KEYS)
CONFIGURATION_INSPECT = (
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
    '{{$key := index (split . "=") 0}}{{if or ' + _ENV_PREDICATE + "}}"
    "{{if $firstEnv}}{{$firstEnv = false}}{{else}},{{end}}{{json .}}{{end}}{{end}}]}"
)
MAX_PROJECTION_BYTES = 65536
_HEX = re.compile(r"[0-9a-f]{64}")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,252}")


@dataclass(frozen=True)
class NativeConfigurationNetwork:
    name: str
    network_id: str
    ipv4_address: str
    global_ipv6_address: str
    aliases: tuple[str, ...]


@dataclass(frozen=True)
class NativeConfigurationFacts:
    id: str
    image: str
    started_at: str
    running: Literal[True]
    hostname: str
    networks: tuple[NativeConfigurationNetwork, ...]
    environment: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class NativeConfigurationOriginals:
    before_inspect_raw: bytes
    projection_stdout: bytes
    after_inspect_raw: bytes
    facts: NativeConfigurationFacts
    command: tuple[str, ...]
    binary_sha256: str
    socket: str
    assessment: Literal["configuration_facts_only"] = "configuration_facts_only"


def _need(value: object, code: str) -> None:
    if not value:
        raise ValueError(code)


def _pairs(items: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, item in items:
        _need(key not in value, "configuration_duplicate_JSON_key")
        value[key] = item
    return value


def _invalid_constant(_: str) -> Never:
    raise ValueError("configuration_nonfinite_JSON")


def _load(raw: bytes, bound: int) -> dict[str, object]:
    _need(type(raw) is bytes and len(raw) <= bound, "configuration_original_byte_bound")
    try:
        value = cast(
            object, json.loads(raw, object_pairs_hook=_pairs, parse_constant=_invalid_constant)
        )
    except (ValueError, UnicodeError, RecursionError):
        raise ValueError("configuration_strict_JSON_required") from None
    _need(isinstance(value, dict), "configuration_exact_object_required")
    return cast(dict[str, object], value)


def _time(value: object) -> bool:
    if not isinstance(value, str) or not 20 <= len(value) <= 40:
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _epoch(raw: bytes) -> Epoch:
    value = _load(raw, 32768)
    _need(set(value) == set(Epoch.__dataclass_fields__), "configuration_exact_epoch_fields")
    _need(
        all(type(value[key]) is bool for key in ("running", "oom", "tty"))
        and all(type(value[key]) is int for key in ("container_pid", "exit_code", "restart_count"))
        and _time(value["started_at"])
        and _time(value["finished_at"]),
        "configuration_typed_epoch_required",
    )
    logging = value["logging"]
    _need(
        isinstance(logging, dict)
        and set(logging) == {"Type", "Config"}
        and logging["Type"] == "local"
        and logging["Config"] in ({}, {"mode": "blocking"}),
        "configuration_exact_epoch_logging_required",
    )
    return Epoch.from_raw(raw)


def _label(value: object) -> str:
    _need(
        isinstance(value, str) and _LABEL.fullmatch(value), "configuration_native_label_unavailable"
    )
    return cast(str, value)


def _ip(value: object, version: int) -> str:
    _need(isinstance(value, str) and len(value) <= 45, "configuration_IP_value_unavailable")
    if not value:
        return ""
    try:
        address = ipaddress.ip_address(cast(str, value))
    except ValueError:
        raise ValueError("configuration_IP_value_unavailable") from None
    _need(address.version == version, "configuration_IP_family_differs")
    return cast(str, value)


def _environment(value: object) -> tuple[tuple[str, str], ...]:
    _need(
        isinstance(value, list) and len(value) <= len(ALLOWED_ENV_KEYS),
        "configuration_env_list_bound",
    )
    result: dict[str, str] = {}
    for item in cast(list[object], value):
        _need(isinstance(item, str) and len(item) <= 300, "configuration_typed_env_required")
        key, separator, content = cast(str, item).partition("=")
        _need(
            separator and key in ALLOWED_ENV_KEYS and key not in result,
            "configuration_env_key_or_duplicate",
        )
        if content:
            if key.endswith("_PORT"):
                _need(
                    re.fullmatch(r"[0-9]{1,5}", content) and 1 <= int(content) <= 65535,
                    "configuration_port_value_unavailable",
                )
            else:
                try:
                    ipaddress.ip_address(content)
                except ValueError:
                    _need(key == "TEMPORAL_BROADCAST_ADDRESS", "configuration_bind_IP_required")
                    _label(content)
        result[key] = content
    return tuple(sorted(result.items()))


def _projection(raw: bytes, expected: Epoch) -> NativeConfigurationFacts:
    value = _load(raw, MAX_PROJECTION_BYTES)
    _need(
        set(value)
        == {"id", "image", "started_at", "running", "hostname", "networks", "environment"},
        "configuration_exact_projection_fields_required",
    )
    _need(
        (value["id"], value["image"], value["started_at"], value["running"])
        == (expected.id, expected.image, expected.started_at, True)
        and value["running"] is True,
        "configuration_projection_epoch_differs",
    )
    items = value["networks"]
    _need(isinstance(items, list) and len(items) <= 16, "configuration_network_count_bound")
    networks: list[NativeConfigurationNetwork] = []
    names: set[str] = set()
    identities: set[str] = set()
    for item in cast(list[object], items):
        _need(
            isinstance(item, dict)
            and set(item)
            == {"name", "network_id", "ipv4_address", "global_ipv6_address", "aliases"},
            "configuration_exact_network_fields_required",
        )
        network = cast(dict[str, object], item)
        name = _label(network["name"])
        identity = network["network_id"]
        _need(
            isinstance(identity, str)
            and _HEX.fullmatch(identity)
            and identity not in identities
            and name not in names,
            "configuration_network_identity_or_duplicate",
        )
        aliases = network["aliases"]
        _need(
            aliases is None or (isinstance(aliases, list) and len(aliases) <= 16),
            "configuration_alias_count_bound",
        )
        alias_values = tuple(_label(alias) for alias in cast(list[object], aliases or []))
        _need(len(alias_values) == len(set(alias_values)), "configuration_duplicate_alias")
        names.add(name)
        identities.add(cast(str, identity))
        networks.append(
            NativeConfigurationNetwork(
                name,
                cast(str, identity),
                _ip(network["ipv4_address"], 4),
                _ip(network["global_ipv6_address"], 6),
                alias_values,
            )
        )
    return NativeConfigurationFacts(
        expected.id,
        expected.image,
        expected.started_at,
        True,
        _label(value["hostname"]),
        tuple(networks),
        _environment(value["environment"]),
    )


def capture_semantic_configuration(
    cli: PinnedDockerCLI, expected: Epoch
) -> NativeConfigurationOriginals:
    """Read only this exact running epoch; returned bytes/facts issue no authority."""
    _need(
        type(cli) is PinnedDockerCLI and type(expected) is Epoch,
        "configuration_exact_pinned_port_required",
    )
    _need(
        epoch_gap(expected, expected, terminal=False) is None,
        "configuration_expected_running_epoch_required",
    )
    before = cli.inspect(expected.id)
    before_epoch = _epoch(before)
    _need(
        epoch_gap(expected, before_epoch, terminal=False) is None,
        "configuration_before_epoch_differs",
    )
    command = [*cli._base(), "inspect", "--format", CONFIGURATION_INSPECT, expected.id]
    failed = False
    result: subprocess.CompletedProcess[bytes] | None = None
    try:
        result = subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
            env={"PATH": os.defpath, "LANG": "C", "LC_ALL": "C"},
        )
    except (OSError, subprocess.SubprocessError):
        failed = True
    after = cli.inspect(expected.id)
    after_epoch = _epoch(after)
    _need(
        epoch_gap(expected, after_epoch, terminal=False) is None and before_epoch == after_epoch,
        "configuration_after_epoch_differs",
    )
    _need(not failed and result is not None, "configuration_projection_command_unavailable")
    assert result is not None
    _need(
        result.returncode == 0 and result.stderr == b"", "configuration_projection_exit_or_stderr"
    )
    facts = _projection(result.stdout, expected)
    return NativeConfigurationOriginals(
        before, result.stdout, after, facts, tuple(command), cli.binary_sha256, cli.socket
    )
