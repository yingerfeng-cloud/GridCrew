"""Owned local-child source normalization; no business process is launched here.

Only actual parent-owned binary Popen pipes and native PID/start/argv facts can
issue the opaque capabilities. The launcher must transfer exclusive pipe reads
at its quiescent pre-dispatch opening. Whole-epoch/bootstrap bytes stay private;
the returned Run streams include every observed byte after FD restoration.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import select
import stat
import subprocess
import threading
import time
import weakref
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import IO, Any, SupportsIndex, cast
from uuid import UUID

from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyPlan
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability.privacy_process import (
    native_process_identity,
    parent_waitpid_observation,
)
from gridcrew_observability.privacy_process_seal import replay_process_eof

type NativeTuple = tuple[str, Mapping[str, Any], bytes]
_ISSUER = object()
_MAX_BYTES = 64 * 1024 * 1024
_LOCK = threading.RLock()


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _raw(value: Any) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class OwnedProcessParent:
    __slots__ = ("__weakref__",)

    def __init__(self, issuer: object) -> None:
        if issuer is not _ISSUER:
            raise TypeError("Actual owned Popen capability required")

    def __reduce_ex__(self, protocol: SupportsIndex) -> Any:
        raise TypeError("Owned parent capability cannot be serialized")

    def seal(
        self, records: Sequence[NativeTuple], *, timeout_seconds: float = 10
    ) -> tuple[NativeTuple, NativeTuple, NativeTuple]:
        return _seal(self, records, timeout_seconds)

    def record_task_start(self, metadata: dict[str, Any], raw: bytes) -> None:
        state = _process(self)
        with _LOCK:
            if (
                state.plan is None
                or state.sealed is not None
                or state.waited is not None
                or metadata.get("run_id") != str(state.plan.run_id)
                or state.opening["binding"]["role"] not in {"agent", "tool", "artifact"}
                or not any(
                    str(a.task_id) == metadata.get("task_id") for a in state.plan.assignments
                )
                or not 0 < len(raw) <= 1024 * 1024
                or len(state.task_starts) >= 8192
                or state.start_bytes + len(raw) > _MAX_BYTES
            ):
                raise ValueError("Pending task source is outside the owned live window")
            state.task_starts.append(("runtime_native_task_start", dict(metadata), raw))
            state.start_bytes += len(raw)

    def sealed_task_starts(self) -> tuple[NativeTuple, ...]:
        state = _process(self)
        if state.sealed is None:
            raise ValueError("Original process EOF is required before reading pending task sources")
        return tuple(state.task_starts)

    def observed_task_starts(self, run_id: UUID, task_id: UUID) -> tuple[NativeTuple, ...]:
        """Snapshot one registered Task for a dispatch check while the original worker is live."""
        state = _process(self)
        _live(state)
        with _LOCK:
            if (
                state.plan is None
                or state.plan.run_id != run_id
                or state.sealed is not None
                or state.waited is not None
                or not any(a.task_id == task_id for a in state.plan.assignments)
            ):
                raise ValueError("A registered Task in this live source window is required")
            return tuple(
                (kind, copy.deepcopy(meta), raw)
                for kind, meta, raw in state.task_starts
                if meta["task_id"] == str(task_id)
            )


class OwnedParentOpening:
    __slots__ = ("__weakref__",)

    def __init__(self, issuer: object) -> None:
        if issuer is not _ISSUER:
            raise TypeError("Actual owned opening capability required")

    def __reduce_ex__(self, protocol: SupportsIndex) -> Any:
        raise TypeError("Owned opening capability cannot be serialized")


@dataclass
class _Pipe:
    stream: IO[bytes]
    bootstrap: bytes
    parts: list[bytes] = field(default_factory=list)
    originals: list[dict[str, Any]] = field(default_factory=list)
    total: int = 0
    eof_at: str | None = None
    error: bool = False
    thread: threading.Thread | None = None


@dataclass
class _Process:
    child: subprocess.Popen[bytes]
    opening: dict[str, Any]
    producer: UUID
    pipes: dict[str, _Pipe]
    parent_pid: int
    plan: EvaluationPrivacyPlan | None = None
    waited: tuple[int, int] | None = None
    wait_original: dict[str, Any] | None = None
    gaps: set[str] = field(default_factory=set)
    sealed: tuple[NativeTuple, NativeTuple, NativeTuple] | None = None
    task_starts: list[NativeTuple] = field(default_factory=list)
    start_bytes: int = 0


@dataclass(frozen=True)
class _Opening:
    plan: EvaluationPrivacyPlan
    parents: tuple[OwnedProcessParent, ...]
    routes: tuple[dict[str, Any], ...]


_PROCESSES: weakref.WeakKeyDictionary[OwnedProcessParent, _Process] = weakref.WeakKeyDictionary()
_OPENINGS: weakref.WeakKeyDictionary[OwnedParentOpening, _Opening] = weakref.WeakKeyDictionary()


def _process(cap: object) -> _Process:
    with _LOCK:
        if type(cap) is not OwnedProcessParent or cap not in _PROCESSES:
            raise ValueError("Actual owned parent capability required")
        value = _PROCESSES[cap]
    if os.getpid() != value.parent_pid:
        raise ValueError("Owned capability cannot move to another parent process")
    return value


def _live(value: _Process) -> None:
    identity = value.opening["identity"]
    args = value.child.args
    if (
        value.child.returncode is not None
        or not isinstance(args, (list, tuple))
        or list(args) != identity.get("orig_argv")
        or identity.get("pid") != value.child.pid
        or identity.get("ppid") != os.getpid()
        or identity.get("uid") != os.getuid()
        or type(identity.get("pid")) is not int
    ):
        raise ValueError("Actual owned child PID/parent/UID/argv differs")
    current = native_process_identity(value.child.pid)
    original = bytes.fromhex(identity["ps_stdout_hex"])
    pieces = current.decode().strip().split(None, 7)
    if (
        len(pieces) != 8
        or (int(pieces[0]), int(pieces[1])) != (os.getuid(), os.getpid())
        or " ".join(pieces[2:7]) != identity.get("native_started")
        or pieces[7] != identity.get("native_command")
        or _sha(original) != identity.get("ps_sha256")
        or original != current
    ):
        raise ValueError("Actual owned child native start/command original differs")


def _bootstrap(stream: IO[bytes]) -> bytes:
    chunks: list[bytes] = []
    count = 0
    # Transfer exclusive reads at the owner's quiescent pre-dispatch point.
    # No prefix-zero inference and no filtering by log text or caller flags.
    while select.select([stream], [], [], 0)[0]:
        raw = os.read(stream.fileno(), 65536)
        if not raw:
            raise ValueError("Opening child pipe already reached EOF")
        count += len(raw)
        if count > _MAX_BYTES:
            raise ValueError("Bounded private bootstrap required")
        chunks.append(raw)
    return b"".join(chunks)


def _drain(pipe: _Pipe) -> None:
    try:
        while True:
            raw = os.read(pipe.stream.fileno(), 65536)
            if not raw:
                pipe.eof_at = _now()
                return
            start = pipe.total
            pipe.total += len(raw)
            pipe.originals.append(
                {
                    "start_offset": start,
                    "end_offset": pipe.total,
                    "sha256": _sha(raw),
                    "observed_at": _now(),
                }
            )
            if pipe.total <= _MAX_BYTES:
                pipe.parts.append(raw)
            else:
                pipe.error = True
    except BaseException:
        pipe.error = True


def bind_owned_process(
    child: subprocess.Popen[bytes], process_opening: NativeTuple, *, producer_instance_id: UUID
) -> OwnedProcessParent:
    if not isinstance(child, subprocess.Popen) or getattr(child, "text_mode", False):
        raise ValueError("Actual binary Popen child required")
    kind, row, raw = process_opening
    if kind != "process_opening" or raw or not producer_instance_id.int:
        raise ValueError("Actual native process opening original required")
    opening = json.loads(_raw(dict(row)))
    epoch = UUID(opening["epoch"])
    binding = opening.get("binding", {})
    if not epoch.int or binding.get("role") not in {
        "api",
        "agent",
        "tool",
        "artifact",
        "dispatcher",
        "source",
    }:
        raise ValueError("Fixed actual process role/epoch required")
    streams = {"stdout": child.stdout, "stderr": child.stderr}
    if any(stream is None for stream in streams.values()):
        raise ValueError("Both independent parent pipes required")
    native_streams = {name: stream for name, stream in streams.items() if stream is not None}
    descriptors = [os.fstat(stream.fileno()) for stream in native_streams.values()]
    if (
        any(not stat.S_ISFIFO(item.st_mode) for item in descriptors)
        or descriptors[0].st_ino == descriptors[1].st_ino
    ):
        raise ValueError("Independent actual stdout/stderr pipes required")
    value = _Process(child, opening, producer_instance_id, {}, os.getpid())
    _live(value)
    for name, stream in native_streams.items():
        value.pipes[name] = _Pipe(stream, _bootstrap(stream))
    cap = OwnedProcessParent(_ISSUER)
    with _LOCK:
        if any(item.child is child or item.child.pid == child.pid for item in _PROCESSES.values()):
            raise ValueError("Owned child already has its exclusive parent pipe capture")
        _PROCESSES[cap] = value
    for pipe in value.pipes.values():
        pipe.thread = threading.Thread(target=_drain, args=(pipe,), daemon=True)
        pipe.thread.start()
    return cap


def _plan(plan: EvaluationPrivacyPlan) -> EvaluationPrivacyPlan:
    if not isinstance(plan, EvaluationPrivacyPlan):
        raise ValueError("Original typed source plan required")
    result = EvaluationPrivacyPlan.model_validate(plan.model_dump())
    if result.window_id is None or result.witness_verifier_checksum is None:
        raise ValueError("Original v2 source window required")
    return result


def bind_owned_opening(
    plan: EvaluationPrivacyPlan,
    parents: Sequence[OwnedProcessParent],
    route_records: Sequence[NativeTuple],
) -> OwnedParentOpening:
    plan = _plan(plan)
    values = [_process(cap) for cap in parents]
    roles = {value.opening["binding"]["role"] for value in values}
    identities = {(value.producer, value.opening["epoch"]) for value in values}
    if (
        not 4 <= len(values) <= 32
        or not {"api", "agent", "tool", "artifact"} <= roles
        or len(identities) != len(values)
    ):
        raise ValueError("Complete original owned application roster required")
    api_epochs = {
        value.opening["epoch"] for value in values if value.opening["binding"]["role"] == "api"
    }
    routes = []
    seen = set()
    for kind, metadata, raw in route_records:
        row = json.loads(_raw(dict(metadata)))
        inventory = json.loads(raw)
        if (
            kind != "http_opening"
            or row.get("epoch") not in api_epochs
            or row["epoch"] in seen
            or row.get("run_id") != str(plan.run_id)
            or row.get("plan_checksum") != plan.checksum
            or row.get("scope_checksum") != payload_checksum(plan.scope.model_dump(mode="json"))
            or inventory != row.get("route_inventory")
            or inventory.get("checksum")
            != _sha(_raw({key: value for key, value in inventory.items() if key != "checksum"}))
        ):
            raise ValueError("Actual API opening route inventory differs from original plan")
        seen.add(row["epoch"])
        routes.append(
            {
                "http_opening": row,
                "inventory_raw_sha256": _sha(raw),
                "inventory_raw_json": raw.decode(),
            }
        )
    if seen != api_epochs:
        raise ValueError("Every owned API needs its actual routing inventory original")
    for value in values:
        _live(value)
        if value.plan is not None and value.plan != plan:
            raise ValueError("Owned child already belongs to another original plan")
    cap = OwnedParentOpening(_ISSUER)
    with _LOCK:
        for value in values:
            value.plan = plan
        _OPENINGS[cap] = _Opening(plan, tuple(parents), tuple(routes))
    return cap


def verify_owned_opening(
    cap: object, plan: EvaluationPrivacyPlan
) -> tuple[tuple[dict[str, Any], ...], tuple[dict[str, Any], ...]]:
    with _LOCK:
        if type(cap) is not OwnedParentOpening or cap not in _OPENINGS:
            raise ValueError("Actual nonserialized owned opening required")
        value = _OPENINGS[cap]
    if _plan(plan) != value.plan:
        raise ValueError("Owned opening belongs to another original source plan")
    roster = []
    for parent in value.parents:
        process = _process(parent)
        _live(process)
        roster.append(
            {
                "producer_instance_id": str(process.producer),
                "epoch_id": process.opening["epoch"],
                "role": process.opening["binding"]["role"],
                "identity": copy.deepcopy(process.opening["identity"]),
                "binding": copy.deepcopy(process.opening["binding"]),
            }
        )
    return tuple(roster), copy.deepcopy(value.routes)


def _seal(
    cap: OwnedProcessParent, records: Sequence[NativeTuple], timeout_seconds: float
) -> tuple[NativeTuple, NativeTuple, NativeTuple]:
    value = _process(cap)
    replay = replay_process_eof(records)
    if (
        value.plan is None
        or replay.identity != value.opening["identity"]
        or replay.epoch != value.opening["epoch"]
        or any(
            replay.opening.get(key) != expected
            for key, expected in (
                ("run_id", str(value.plan.run_id)),
                ("plan_checksum", value.plan.checksum),
                ("scope_checksum", payload_checksum(value.plan.scope.model_dump(mode="json"))),
            )
        )
    ):
        raise ValueError("Whole-epoch source differs from its owned original process/Run")
    if value.sealed is not None:
        if value.sealed[0][1]["private_originals_checksum"] != replay.originals_checksum:
            raise ValueError("Owned parent cannot seal different original bytes")
        return copy.deepcopy(value.sealed)
    if not 0 < timeout_seconds <= 60:
        raise ValueError("Bounded native child closure timeout required")
    deadline = time.monotonic() + timeout_seconds
    while value.waited is None and time.monotonic() < deadline:
        try:
            pid, status = os.waitpid(value.child.pid, os.WNOHANG)
        except ChildProcessError:
            value.gaps.add("parent_waitpid_original_unavailable")
            raise ValueError(
                "Another reader already consumed the owned native wait status"
            ) from None
        if pid:
            with _LOCK:
                value.waited = pid, status
            value.child.returncode = os.waitstatus_to_exitcode(status)
            value.wait_original = {
                "pid": pid,
                "parent_pid": os.getpid(),
                "wait_status": status,
                "observed_at": _now(),
            }
        else:
            time.sleep(min(0.005, max(0, deadline - time.monotonic())))
    for pipe in value.pipes.values():
        if pipe.thread is not None:
            pipe.thread.join(timeout=max(0, deadline - time.monotonic()))
    if value.waited is None or any(
        not pipe.eof_at or (pipe.thread is not None and pipe.thread.is_alive())
        for pipe in value.pipes.values()
    ):
        value.gaps.add("parent_waitpid_or_pipe_eof_unavailable")
        raise ValueError("Actual native terminal waitpid and both independent pipe EOF required")
    wait = parent_waitpid_observation(
        value.opening["identity"], *value.waited, _sha(_raw(value.wait_original))
    )
    streams, bodies = {}, {}
    for name, pipe in value.pipes.items():
        tail = b"".join(pipe.parts)
        bodies[name] = (replay.stdout if name == "stdout" else replay.stderr) + tail
        if pipe.error or len(tail) != pipe.total:
            value.gaps.add("parent_pipe_capture_incomplete")
        streams[name] = {
            "run_bytes": len(bodies[name]),
            "run_sha256": _sha(bodies[name]),
            "capture_eof_at": cast(Mapping[str, Any], replay.closing["streams"])[name]["eof_at"],
            "parent_eof_at": pipe.eof_at,
            "parent_tail_bytes": pipe.total,
            "tail_included_bytes": len(tail),
            "bootstrap_bytes": len(pipe.bootstrap),
            "bootstrap_checksum": _sha(pipe.bootstrap),
            "parent_chunks": pipe.originals,
        }
    seal = {
        "identity": copy.deepcopy(value.opening["identity"]),
        "private_originals_checksum": replay.originals_checksum,
        "parent_waitpid": wait,
        "parent_waitpid_original": value.wait_original,
        "streams": streams,
        "gaps": sorted(value.gaps | set(replay.unavailable_codes) | set(wait["gaps"])),
    }
    outer = {"epoch": replay.epoch, "producer_instance_id": str(value.producer)}
    value.sealed = (
        ("process_seal", {**outer, **seal}, _raw(seal)),
        ("process_run_stdout", dict(outer), bodies["stdout"]),
        ("process_run_stderr", dict(outer), bodies["stderr"]),
    )
    return copy.deepcopy(value.sealed)
