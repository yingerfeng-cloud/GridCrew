"""Same-Run, parent-only infrastructure restoration qualification; no service actions.

The selected byte bundle is supplied by the finite owned host producer, never an
HTTP DTO. Native provenance remains that producer's responsibility. This module
rechecks its complete originals and issues no log-content/privacy assertion.
"""

from __future__ import annotations

import hashlib
import json
import re
import weakref
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Never

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_sealed_sources import (
    runtime_binding,
    validate_native_business_closure,
)
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability.privacy_infrastructure_streams import (
    ContainerStreamEvidence,
    verify_infra_streams,
)

from gridcrew_worker_agent.evaluation_privacy_parent import OwnedParentOpening, verify_owned_opening

LONG = frozenset({"postgres", "keycloak", "temporal", "seaweedfs"})
INIT = frozenset({"keycloak-init", "temporal-schema", "temporal-namespace"})
_EPOCH = frozenset(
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
_ISSUER = object()


def _need(value: Any, code: str) -> None:
    if not value:
        raise InvalidMutation(code)


def _raw(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        _need(key not in result, "Duplicate restoration original member")
        result[key] = value
    return result


def _json(raw: bytes) -> Any:
    _need(type(raw) is bytes and len(raw) <= 16777216, "Bounded complete restoration JSON required")
    return json.loads(raw, object_pairs_hook=_pairs, parse_constant=_nonfinite)


def _nonfinite(value: str) -> Never:
    raise InvalidMutation("Finite restoration original JSON required")


def _time(value: Any) -> datetime:
    _need(isinstance(value, str) and not value.startswith("0001-"), "Native time required")
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    _need(stamp.tzinfo is not None, "Native timezone required")
    return stamp


@dataclass(frozen=True, slots=True)
class InfrastructureRestoreContext:
    """Server-selected original deployment, fixed while all declared parents live."""

    resources_raw: bytes
    source_sha256: str
    schema_head: str
    namespace: str
    opened_at: str
    docker_binary: str
    docker_binary_sha256: str
    docker_socket: str
    follower_uid: int
    follower_parent_pid: int
    temporal_task_queues: tuple[str, ...] = ()
    semantic_configuration_checksum: str | None = None


@dataclass(frozen=True, slots=True)
class InfrastructureRestoreOriginals:
    """Immutable originals selected by the owned host; not a completeness claim."""

    binding_json: bytes
    files: tuple[tuple[str, bytes], ...]

    def __reduce__(self) -> Never:
        raise TypeError("Selected restoration originals are not a caller DTO")


class _Opaque:
    __slots__ = ("__weakref__",)

    def __init__(self, issuer: object) -> None:
        if issuer is not _ISSUER:
            raise TypeError("Owned restoration verifier capability required")

    def __reduce__(self) -> Never:
        raise TypeError("Restoration capability cannot be serialized")


class InfrastructureRestoreOpening(_Opaque):
    __slots__ = ()


class InfrastructureRestored(_Opaque):
    __slots__ = ()


class InfrastructureRestoreArmed(_Opaque):
    __slots__ = ()


@dataclass(frozen=True)
class _Opening:
    binding: bytes
    run_checksum: str
    context: InfrastructureRestoreContext
    roster_checksum: str


@dataclass(frozen=True)
class _Armed:
    opening: _Opening
    closure: object
    closure_checksum: str
    armed_at: str


_OPENINGS: weakref.WeakKeyDictionary[InfrastructureRestoreOpening, _Opening] = (
    weakref.WeakKeyDictionary()
)
_RESTORED: weakref.WeakKeyDictionary[InfrastructureRestored, tuple[bytes, str, str]] = (
    weakref.WeakKeyDictionary()
)
_ARMED: weakref.WeakKeyDictionary[InfrastructureRestoreArmed, _Armed] = weakref.WeakKeyDictionary()


def _closure_checksum(closure: Any) -> str:
    return payload_checksum(
        {
            "run_id": str(closure.run_id),
            "run_checksum": closure.run_checksum,
            "source_plan_checksum": closure.source_plan_checksum,
            "namespace": closure.namespace,
            "native_case_checksums": closure.native_case_checksums,
        }
    )


def prepare_infrastructure_restore(
    record: EvaluationRunReadRecord,
    opening: OwnedParentOpening,
    context: InfrastructureRestoreContext,
) -> InfrastructureRestoreOpening:
    """Call before all declared application parents exit, never restore from JSON."""
    plan = compile_run_privacy_plan(record.snapshot)
    roster, _routes = verify_owned_opening(opening, plan)
    roles = Counter(r["role"] for r in roster)
    tools = roles.get("tool", 0)
    _need(
        1 <= tools <= 4
        and roles
        == Counter(
            {"api": 1, "agent": 1, "tool": tools, "artifact": 1, "dispatcher": 1, "source": 2}
        ),
        "Original complete application parents and one to four Tool Workers required",
    )
    _need(type(context) is InfrastructureRestoreContext, "Frozen server deployment required")
    resources = _json(context.resources_raw)
    _need(
        set(resources["containers"]) == LONG | INIT
        and len({r["id"] for r in resources["containers"].values()}) == 7,
        "Exact seven original infrastructure resources required",
    )
    _need(
        re.fullmatch(r"[0-9a-f]{64}", context.source_sha256)
        and re.fullmatch(r"[0-9a-f]{64}", context.docker_binary_sha256)
        and context.docker_binary.startswith("/")
        and context.docker_socket.startswith("unix:///")
        and context.namespace
        and context.schema_head
        and type(context.follower_uid) is int
        and type(context.follower_parent_pid) is int
        and context.follower_parent_pid > 0
        and context.follower_uid >= 0,
        "Frozen native source and deployment pins required",
    )
    _need(
        type(context.temporal_task_queues) is tuple
        and len(context.temporal_task_queues) <= 32
        and len(set(context.temporal_task_queues)) == len(context.temporal_task_queues)
        and all(
            type(queue) is str
            and 1 <= len(queue) <= 255
            and not any(ord(char) < 32 or ord(char) == 127 for char in queue)
            for queue in context.temporal_task_queues
        ),
        "Frozen bounded native Task Queue identities required",
    )
    _time(context.opened_at)
    _need(
        context.semantic_configuration_checksum is None
        or (
            isinstance(context.semantic_configuration_checksum, str)
            and re.fullmatch(r"[0-9a-f]{64}", context.semantic_configuration_checksum)
        ),
        "Configuration source selection checksum required",
    )
    cap = InfrastructureRestoreOpening(_ISSUER)
    _OPENINGS[cap] = _Opening(
        _raw(runtime_binding(record).model_dump(mode="json")),
        record.receipt.checksum,
        context,
        payload_checksum(list(roster)),
    )
    return cap


def arm_after_business_closure(
    record: EvaluationRunReadRecord,
    opening: InfrastructureRestoreOpening,
    native_business_closure: object,
) -> InfrastructureRestoreArmed:
    """Host calls after online reads/all declared application EOFs, before native stops.

    This local arm does not execute anything. The same opaque opening and actual
    180-read closure are mandatory; its clock cannot be supplied by the caller.
    """
    closure = validate_native_business_closure(record, native_business_closure)
    _need(
        type(opening) is InfrastructureRestoreOpening and opening in _OPENINGS,
        "Actual original complete parent opening required before restoration",
    )
    state = _OPENINGS[opening]
    _need(
        state.binding == _raw(runtime_binding(record).model_dump(mode="json"))
        and state.run_checksum == record.receipt.checksum
        and closure.namespace == state.context.namespace,
        "Same original Run/receipt/namespace required",
    )
    cap = InfrastructureRestoreArmed(_ISSUER)
    _ARMED[cap] = _Armed(state, closure, _closure_checksum(closure), datetime.now(UTC).isoformat())
    return cap


def infrastructure_restore_source_binding(
    record: EvaluationRunReadRecord, armed: InfrastructureRestoreArmed
) -> bytes:
    """Server metadata for the selected original bundle, never native evidence alone."""
    _need(
        type(armed) is InfrastructureRestoreArmed and armed in _ARMED,
        "Actual restoration arm required",
    )
    arm = _ARMED[armed]
    state, c = arm.opening, arm.opening.context
    _need(
        state.binding == _raw(runtime_binding(record).model_dump(mode="json"))
        and state.run_checksum == record.receipt.checksum,
        "Original restoration record required",
    )
    return _raw(
        {
            "binding": _json(state.binding),
            "run_checksum": state.run_checksum,
            "source_sha256": c.source_sha256,
            "resources_sha256": _sha(c.resources_raw),
            "roster_checksum": state.roster_checksum,
            "namespace": c.namespace,
            "semantic_configuration_checksum": c.semantic_configuration_checksum,
            "native_business_source_checksum": arm.closure_checksum,
            "restoration_armed_at": arm.armed_at,
            "docker_binary": c.docker_binary,
            "docker_socket": c.docker_socket,
            "docker_binary_sha256": c.docker_binary_sha256,
            "follower_uid": c.follower_uid,
            "follower_parent_pid": c.follower_parent_pid,
            "temporal_task_queues": c.temporal_task_queues,
        }
    )


def _epoch(value: Any, resource: Any, terminal: bool) -> None:
    _need(type(value) is dict and set(value) == _EPOCH, "Full native inspect projection required")
    _need(
        (value["id"], value["image"]) == (resource["id"], resource["image_id"])
        and re.fullmatch(r"[0-9a-f]{64}", value["id"])
        and re.fullmatch(r"sha256:[0-9a-f]{64}", value["image"]),
        "Native original ID/image differs",
    )
    _time(value["started_at"])
    _need(
        value["restart_count"] == 0
        and type(value["restart_count"]) is int
        and value["oom"] is False
        and value["tty"] is False
        and value["logging"]
        in ({"Type": "local", "Config": {}}, {"Type": "local", "Config": {"mode": "blocking"}})
        and type(value["container_pid"]) is int
        and type(value["exit_code"]) is int,
        "Native restart/logging/exit profile differs",
    )
    _need(
        value["running"] is (not terminal)
        and (
            value["container_pid"] == 0
            and value["exit_code"] in (0, 143)
            and _time(value["finished_at"]) > _time(value["started_at"])
            if terminal
            else value["container_pid"] > 0
        ),
        "Native running/terminal fact unavailable",
    )


def _inventory(before: Any, after: Any, resources: Any) -> None:
    _need(
        set(before) == set(after) == {"containers", "volumes", "networks"},
        "Full inventory required",
    )
    owned = {resources["containers"][name]["id"] for name in LONG}
    _need(
        {r["id"] for r in resources["containers"].values()} <= set(before["containers"])
        and {row["name"] for row in resources["volumes"].values()} <= set(before["volumes"])
        and resources["network_id"] in before["networks"]
        and owned <= set(before["networks"][resources["network_id"]]["containers"]),
        "Original infrastructure inventory is incomplete",
    )
    endpoints = {"EndpointID", "MacAddress", "IPv4Address", "IPv6Address"}
    for kind in before:
        _need(set(before[kind]) == set(after[kind]), "External resource membership changed")
        for identity, original in before[kind].items():
            a, b = dict(original), dict(after[kind][identity])
            if kind == "containers" and identity in owned:
                _need(
                    a["running"] is True and b["running"] is True, "Original service not restored"
                )
                a.pop("started")
                b.pop("started")
            elif kind == "networks" and identity == resources["network_id"]:
                x, y = a.pop("containers"), b.pop("containers")
                _need(set(x) == set(y), "Network membership changed")
                for member in x:
                    drop = endpoints if member in owned else set()
                    _need(
                        {k: v for k, v in x[member].items() if k not in drop}
                        == {k: v for k, v in y[member].items() if k not in drop},
                        "Foreign or unapproved endpoint changed",
                    )
            _need(a == b, "External resource configuration changed")


def verify_infrastructure_restore(
    record: EvaluationRunReadRecord,
    armed: InfrastructureRestoreArmed,
    native_business_closure: object,
    originals: InfrastructureRestoreOriginals,
) -> InfrastructureRestored:
    """Verify real 180-Task closure first; a zero-Task component probe cannot qualify."""
    closure = validate_native_business_closure(record, native_business_closure)
    _need(
        type(armed) is InfrastructureRestoreArmed and armed in _ARMED,
        "Original opaque restoration arm required",
    )
    arm = _ARMED[armed]
    state = arm.opening
    binding = _raw(runtime_binding(record).model_dump(mode="json"))
    _need(
        state.binding == binding
        and state.run_checksum == record.receipt.checksum
        and type(originals) is InfrastructureRestoreOriginals
        and originals.binding_json == binding,
        "Same original Run/plan/window required",
    )
    c = state.context
    _need(
        closure is arm.closure
        and _closure_checksum(closure) == arm.closure_checksum
        and closure.namespace == c.namespace,
        "Original unchanged native closure required",
    )
    _need(
        type(originals.files) is tuple
        and all(
            type(r) is tuple and len(r) == 2 and type(r[0]) is str and type(r[1]) is bytes
            for r in originals.files
        ),
        "Immutable server-selected original bytes required",
    )
    files = dict(originals.files)
    _need(len(files) == len(originals.files), "Duplicate original filename")
    resources = _json(c.resources_raw)

    def document(name: str) -> Any:
        _need(name in files, "Required native restoration original missing")
        return _json(files[name])

    header = _json(infrastructure_restore_source_binding(record, armed))
    _need(document("source-binding.json") == header, "Original restoration source binding differs")
    db = document("database-before.json")
    _need(
        db == document("database-after.json")
        and set(db)
        == {"functions", "head", "identity", "protected_13", "tables", "triggers", "unknown"}
        and db["head"] == c.schema_head
        and len(db["tables"]) == 141
        and len(db["protected_13"]) == 13
        and db["identity"],
        "Original database facts changed",
    )
    before, after = document("inventory-before.json"), document("inventory-after.json")
    _inventory(before, after, resources)
    init = document("initializers-before.json")
    _need(
        init == document("initializers-after.json") and set(init) == INIT,
        "Original initializer changed",
    )
    evidence = {}
    for name in sorted(LONG | INIT):
        folder = "capture-" + name + "/"
        evidence[name] = ContainerStreamEvidence(
            document(folder + "result.json"),
            {
                key.removeprefix(folder): raw
                for key, raw in files.items()
                if key.startswith(folder) and key != folder + "result.json"
            },
            files[folder + "result.json"],
        )
    streams = verify_infra_streams(
        c.resources_raw,
        c.opened_at,
        evidence,
        expected_resource_proof_sha256=_sha(c.resources_raw),
        docker_binary=c.docker_binary,
        docker_socket=c.docker_socket,
        docker_binary_sha256=c.docker_binary_sha256,
        follower_uid=c.follower_uid,
        follower_parent_pid=c.follower_parent_pid,
    )
    # Log-content classification remains unavailable here. Restoration requires
    # every byte/epoch/native-provenance check, never a privacy-passed boolean.
    _need(
        not streams.structural_unavailable
        and not streams.provenance_unavailable
        and len(streams.suffixes) == 8
        and set(streams.initializer_nonparticipants) == INIT,
        "Complete native infrastructure byte evidence unavailable",
    )
    for name, epoch in init.items():
        _need(
            evidence[name].report["native_observations"]["opening"] == epoch
            and before["containers"][epoch["id"]]["started"] == epoch["started_at"]
            and before["containers"][epoch["id"]]["image"] == epoch["image"]
            and before["containers"][epoch["id"]]["running"] is False,
            "Original initializer inventory differs",
        )
    command = [c.docker_binary, "--host", c.docker_socket]
    for name in sorted(LONG):
        native = evidence[name].report["native_observations"]
        old, end = native["opening"], native["closing"]
        _need(
            _time(end["finished_at"]) > _time(arm.armed_at),
            "Native terminal must follow this actual business closure arm",
        )
        restored = document(name + "-restored.inspect.json")
        health = restored.pop("health")
        _epoch(restored, resources["containers"][name], False)
        _need(
            health["Status"] == "healthy"
            and _time(restored["started_at"]) > _time(end["finished_at"])
            and before["containers"][old["id"]]["started"] == old["started_at"]
            and before["containers"][old["id"]]["image"] == old["image"]
            and after["containers"][old["id"]]["started"] == restored["started_at"],
            "Original service restoration/health unavailable",
        )
        for verb in ("stop", "start"):
            action = document(verb + "-" + name + ".result.json")
            expected = [*command, "container", verb]
            if verb == "stop":
                expected += ["--time", "30"]
            _need(
                action["command"] == [*expected, old["id"]] and action["exit_code"] == 0,
                "Original stop/start command unavailable",
            )
            for stream in ("stdout", "stderr"):
                _need(
                    _sha(files[verb + "-" + name + "." + stream + ".bin"])
                    == action[stream + "_sha256"],
                    "Native command original changed",
                )
    cap = InfrastructureRestored(_ISSUER)
    _RESTORED[cap] = (
        binding,
        record.receipt.checksum,
        payload_checksum([(name, _sha(raw)) for name, raw in sorted(files.items())]),
    )
    return cap


def require_infrastructure_restored(
    value: object, binding_json: bytes, *, run_checksum: str
) -> InfrastructureRestored:
    """Collector gate; neither booleans, JSON, same-type shells nor another Run qualify."""
    _need(
        type(value) is InfrastructureRestored and value in _RESTORED,
        "Actual owned restoration capability required",
    )
    assert isinstance(value, InfrastructureRestored)
    _need(
        _RESTORED[value][:2] == (binding_json, run_checksum),
        "Restoration belongs to another Run/receipt/plan/window",
    )
    return value
