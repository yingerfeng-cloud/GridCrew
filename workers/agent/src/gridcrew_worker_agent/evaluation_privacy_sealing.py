"""Owned Run collection before stop, pure byte sealing, restored M1 archival.

This finite source adapter performs no dispatch, launch, infrastructure stop or
model call. Native restoration and log semantics have independent validators.
"""

from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import stat
import time
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_operations import (
    capture_physical_closing,
    physical_prefix_inventory,
)
from gridcrew_application.evaluation_privacy_sealed_sources import (
    NativeBusinessClosure,
    archive_sealed_runtime,
    runtime_binding,
    validate_native_business_closure,
)
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_contracts.evaluation_privacy_runtime import NATIVE_WINDOW_MAX_EVENTS
from gridcrew_contracts.evaluation_privacy_sources import EvaluationPrivacyPlan
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import payload_checksum
from gridcrew_object_store import S3ObjectStore
from gridcrew_object_store.s3 import build_object_key
from gridcrew_observability.privacy_infrastructure_streams import (
    ContainerStreamEvidence,
    verify_infra_streams,
)

from gridcrew_worker_agent.evaluation_infrastructure_restore import (
    InfrastructureRestoreContext,
    InfrastructureRestoreOriginals,
    arm_after_business_closure,
    infrastructure_restore_source_binding,
    prepare_infrastructure_restore,
    require_infrastructure_restored,
    verify_infrastructure_restore,
)
from gridcrew_worker_agent.evaluation_privacy_guard import require_native_absence
from gridcrew_worker_agent.evaluation_privacy_parent import (
    OwnedParentOpening,
    OwnedProcessParent,
    verify_owned_opening,
)

SLOTS = frozenset({"api", "agent", "tool", "artifact", "dispatcher", "documents", "publication"})
TOOL_REPLICA_SLOTS = ("tool-2", "tool-3", "tool-4")
TELEMETRY_SLOTS = frozenset({"api", "agent", "tool", "artifact", "dispatcher", *TOOL_REPLICA_SLOTS})


def owned_source_slots(tool_workers: int = 1) -> frozenset[str]:
    """Every native process is a source, including up to four same-queue Tools.

    Replicas change local capacity, never the Temporal/Gateway execution path.
    Their independent PID, epoch, health, telemetry and final EOF remain required.
    """
    if type(tool_workers) is not int or not 1 <= tool_workers <= 4:
        raise InvalidMutation("One to four original Tool Worker processes required")
    return SLOTS | frozenset(TOOL_REPLICA_SLOTS[: tool_workers - 1])


def owned_source_role(slot: str) -> str:
    if slot in TOOL_REPLICA_SLOTS:
        return "tool"
    if slot not in SLOTS:
        raise InvalidMutation("Unknown owned application source slot")
    return "source" if slot in {"documents", "publication"} else slot


type NativeTuple = tuple[str, Mapping[str, Any], bytes]
type EncoderTuple = tuple[UUID, UUID, str, Mapping[str, Any], bytes]
type FrozenTuple = tuple[UUID, UUID, str, bytes, bytes]

# The actual 180-Task window produced a 665 MiB / 134399-record Tool journal.
# Bound the whole window separately from one record, without reading it twice
# into memory. These limits do not permit partial-prefix acceptance.
NATIVE_JOURNAL_MAX_BYTES = 2 * 1024 * 1024 * 1024
# Includes a full bounded receiver index (16 MiB) encoded as base64 in one record.
NATIVE_JOURNAL_RECORD_MAX_BYTES = 32 * 1024 * 1024
_LIVE_JOURNAL_LOCK_WAIT_SECONDS = 5.0


def _raw(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _owned_bytes(path: Path) -> bytes:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
        ):
            raise InvalidMutation("Server-selected owned private journal required")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            raw = stream.read(536870913)
        if len(raw) > 536870912:
            raise InvalidMutation("Complete source journal exceeded its fixed bound")
        return raw
    finally:
        os.close(descriptor)


def _pairs(values: list[tuple[str, Any]]) -> dict[str, Any]:
    result = {}
    for key, value in values:
        if key in result:
            raise InvalidMutation("Duplicate native journal metadata member")
        result[key] = value
    return result


def _lock_live_journal(descriptor: int) -> None:
    """Wait for the producer's current record, then hold the file through verified EOF."""
    deadline = time.monotonic() + _LIVE_JOURNAL_LOCK_WAIT_SECONDS
    while True:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                raise InvalidMutation("Live journal writer did not finish its record") from None
            time.sleep(0.01)


def iter_native_journal(path: Path, *, live: bool = False) -> Iterator[NativeTuple]:
    """Read every original from one fixed private descriptor, one bounded line at a time."""
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        if live:
            _lock_live_journal(descriptor)
        before = os.fstat(descriptor)
        if (
            not stat.S_ISREG(before.st_mode)
            or before.st_uid != os.getuid()
            or before.st_nlink != 1
            or stat.S_IMODE(before.st_mode) != 0o600
            or before.st_size > NATIVE_JOURNAL_MAX_BYTES
        ):
            raise InvalidMutation("Bounded server-selected owned private journal required")
        total = count = 0
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            while line := stream.readline(NATIVE_JOURNAL_RECORD_MAX_BYTES + 1):
                total += len(line)
                count += 1
                if (
                    len(line) > NATIVE_JOURNAL_RECORD_MAX_BYTES
                    or total > NATIVE_JOURNAL_MAX_BYTES
                    or count > NATIVE_WINDOW_MAX_EVENTS
                ):
                    raise InvalidMutation("Complete native journal exceeds its fixed bound")
                if not line.endswith(b"\n"):
                    raise InvalidMutation("Original native journal final record is incomplete")
                row = decode_json(
                    line,
                    max_bytes=NATIVE_JOURNAL_RECORD_MAX_BYTES,
                    max_depth=64,
                    max_nodes=2097152,
                )
                if not isinstance(row, dict):
                    raise InvalidMutation("Typed native journal original required")
                kind, payload, encoded = row.get("kind"), row.get("payload"), row.get("raw_base64")
                if (
                    not isinstance(kind, str)
                    or not isinstance(payload, dict)
                    or not isinstance(encoded, str)
                ):
                    raise InvalidMutation("Typed native journal original required")
                if (
                    row.get("family") == "otlp"
                    and not kind.startswith("otlp_")
                    and not kind.startswith("metric_reader_")
                ):
                    kind = "otlp_" + kind
                body = base64.b64decode(encoded, validate=True)
                yield kind, payload, body
        after = os.fstat(descriptor)
        if live and not os.path.samestat(after, path.stat(follow_symlinks=False)):
            raise InvalidMutation("Live journal path changed during complete read")
        if total != before.st_size or (
            before.st_dev,
            before.st_ino,
            before.st_size,
            before.st_mtime_ns,
            before.st_ctime_ns,
        ) != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise InvalidMutation("Original native journal changed during complete read")
    finally:
        os.close(descriptor)


def read_native_journal(path: Path) -> tuple[NativeTuple, ...]:
    return tuple(iter_native_journal(path))


@dataclass(frozen=True)
class OwnedProcessSource:
    slot: str
    parent: OwnedProcessParent
    producer_instance_id: UUID
    epoch_id: UUID
    directory: Path


@dataclass(frozen=True, slots=True)
class InfrastructureSourceOpening:
    """Protected host inputs frozen before dispatch; never a privacy capability."""

    run_id: UUID
    source_plan_checksum: str
    resource_proof_raw: bytes
    run_opened_at: str
    docker_binary: str
    docker_socket: str
    docker_binary_sha256: str
    follower_uid: int
    follower_parent_pid: int
    source_sha256: str
    schema_head: str
    namespace: str
    temporal_task_queues: tuple[str, ...] = ()
    semantic_configuration_files: tuple[tuple[str, bytes], ...] = ()


@dataclass(frozen=True, slots=True)
class CollectedBusinessSources:
    """Issued only after every online read and every declared application EOF."""

    binding_json: bytes
    originals: tuple[FrozenTuple, ...]
    checksum: str


@dataclass(frozen=True, slots=True)
class OfflineSealedSources:
    binding_json: bytes
    originals: tuple[FrozenTuple, ...]
    checksum: str
    infrastructure_unavailable: tuple[str, ...]

    @property
    def verification_status(self) -> str:
        return "not_verified"


def _frozen_rows(rows: tuple[EncoderTuple, ...]) -> tuple[FrozenTuple, ...]:
    return tuple((p, e, k, _raw(meta), raw) for p, e, k, meta, raw in rows)


def _rows_checksum(rows: tuple[FrozenTuple, ...]) -> str:
    return _sha(_raw([(str(p), str(e), k, _sha(meta), _sha(raw)) for p, e, k, meta, raw in rows]))


def _port_chain(archives: Any, index: Any) -> tuple[Any, ...]:
    """Fixed existing M1 graph only; identity comparison performs no I/O."""
    artifacts = archives._artifacts
    objects = artifacts._object_store
    store = artifacts._store
    return tuple(
        port
        for port in (
            archives,
            artifacts,
            objects,
            getattr(objects, "_client", None),
            store,
            getattr(store, "_sessions", None),
            artifacts._privacy_operations,
            index,
            index._sessions,
        )
        if port is not None
    )


def _fresh_archive_ports(
    build: Callable[[], tuple[Any, Any]], captured_ports: tuple[Any, ...]
) -> tuple[Any, Any]:
    """Local fixed-chain check, usable only after actual restoration verification."""
    archives, index = build()
    if any(new is old for new in _port_chain(archives, index) for old in captured_ports):
        raise InvalidMutation("Fresh restored M1 ports cannot reuse captured archive/store/SQL")
    return archives, index


class _NativeInventory:
    def __init__(self) -> None:
        self.records: list[NativeTuple] = []

    def emit(self, kind: str, payload: Mapping[str, Any], raw: bytes = b"") -> None:
        if not isinstance(raw, bytes):
            raise InvalidMutation("Complete physical source bytes required")
        self.records.append((kind, dict(payload), raw))


class OwnedSealedRunCollector:
    """Finite three-stage adapter, never an executor or a privacy acceptance gate.

    The host must call online collection before stopping infrastructure. After
    that call this collector cannot perform another native/physical inventory.
    Offline sealing accepts independently byte-verified infrastructure evidence.
    The same-Run restoration verifier and a fresh M1 factory are required for
    the final stage. The native producer retains responsibility for provenance.
    """

    def __init__(
        self,
        *,
        plan: EvaluationPrivacyPlan,
        opening: OwnedParentOpening,
        sources: tuple[OwnedProcessSource, ...],
        application: Any,
        settings: Any,
        captured_archives: Any,
        captured_index: Any,
        infrastructure_opening: InfrastructureSourceOpening,
        observe_infrastructure: Callable[[], Mapping[str, Any]],
    ) -> None:
        self.plan = EvaluationPrivacyPlan.model_validate(plan.model_dump())
        slots = frozenset(s.slot for s in sources)
        if (
            self.plan.window_id is None
            or self.plan.witness_verifier_checksum is None
            or len(sources) != len(slots)
            or slots != owned_source_slots(1 + len(slots - SLOTS))
            or len({id(s.parent) for s in sources}) != len(sources)
            or len({s.producer_instance_id for s in sources}) != len(sources)
            or len({s.epoch_id for s in sources}) != len(sources)
            or len({s.directory.absolute() for s in sources}) != len(sources)
        ):
            raise InvalidMutation(
                "Actual complete application and bounded Tool replica sources required"
            )
        if type(opening) is not OwnedParentOpening or any(
            type(s.parent) is not OwnedProcessParent for s in sources
        ):
            raise InvalidMutation("Actual nonserialized owned parent capabilities required")
        self.opening, self.sources = opening, sources
        if (
            type(infrastructure_opening) is not InfrastructureSourceOpening
            or infrastructure_opening.run_id != self.plan.run_id
            or infrastructure_opening.source_plan_checksum != self.plan.checksum
            or type(infrastructure_opening.resource_proof_raw) is not bytes
        ):
            raise InvalidMutation("Original same-Run infrastructure source opening required")
        self.infrastructure_opening = infrastructure_opening
        configuration_files = infrastructure_opening.semantic_configuration_files
        if (
            type(configuration_files) is not tuple
            or len(configuration_files) > 2
            or any(
                type(row) is not tuple
                or len(row) != 2
                or row[0] not in {"configuration-temporal.json", "configuration-seaweedfs.json"}
                or type(row[1]) is not bytes
                or len(row[1]) > 262144
                for row in configuration_files
            )
            or len({row[0] for row in configuration_files}) != len(configuration_files)
        ):
            raise InvalidMutation("Immutable bounded original configuration selection required")
        self._semantic_configuration_checksum = payload_checksum(
            [(name, _sha(raw)) for name, raw in sorted(configuration_files)]
        )
        self._observe_infrastructure: Any = observe_infrastructure
        self._restore_opening: Any = None
        self._restore_armed: Any = None
        self._restored: Any = None
        self._restoration_originals: InfrastructureRestoreOriginals | None = None
        self._infrastructure_originals: tuple[tuple[str, bytes], ...] = ()
        self.application, self.settings = application, settings
        self._captured_ports = _port_chain(captured_archives, captured_index)
        self.roster: tuple[dict[str, Any], ...] | None = None
        self._physical = _NativeInventory()
        self._store: Any = None
        self._before: dict[str, Any] | None = None
        self._prefix = build_object_key(
            "fixed-physical-window",
            environment=settings.env.value,
            tenant_id=str(self.plan.scope.tenant_id),
        ).removesuffix("fixed-physical-window")
        self._closed = False
        self._stage = "new"
        self._pending_starts: Any = None
        self._collected: CollectedBusinessSources | None = None
        self._sealed: OfflineSealedSources | None = None

    async def capture_before_dispatch(self, record: Any) -> None:
        import asyncio

        if self._before is not None or self._stage != "new":
            raise InvalidMutation("One actual source opening inventory required")
        roster, _routes = verify_owned_opening(self.opening, self.plan)
        expected = {(s.producer_instance_id, s.epoch_id) for s in self.sources}
        if {(UUID(r["producer_instance_id"]), UUID(r["epoch_id"])) for r in roster} != expected:
            raise InvalidMutation(
                "Original complete source capabilities differ from live parent roster"
            )
        for source in self.sources:
            row = next(
                r for r in roster if r["producer_instance_id"] == str(source.producer_instance_id)
            )
            expected_role = owned_source_role(source.slot)
            if row["role"] != expected_role:
                raise InvalidMutation("Actual source slot substituted another process role")
            directory = source.directory
            if (
                directory.is_symlink()
                or not directory.is_dir()
                or directory.stat().st_uid != os.getuid()
                or stat.S_IMODE(directory.stat().st_mode) != 0o700
            ):
                raise InvalidMutation("Original owned source journal directory required")
        o = self.infrastructure_opening
        if compile_run_privacy_plan(record.snapshot) != self.plan:
            raise InvalidMutation("Original frozen Run required before infrastructure opening")
        self._restore_opening = prepare_infrastructure_restore(
            record,
            self.opening,
            InfrastructureRestoreContext(
                resources_raw=o.resource_proof_raw,
                source_sha256=o.source_sha256,
                schema_head=o.schema_head,
                namespace=o.namespace,
                opened_at=o.run_opened_at,
                docker_binary=o.docker_binary,
                docker_binary_sha256=o.docker_binary_sha256,
                docker_socket=o.docker_socket,
                follower_uid=o.follower_uid,
                follower_parent_pid=o.follower_parent_pid,
                temporal_task_queues=o.temporal_task_queues,
                semantic_configuration_checksum=self._semantic_configuration_checksum,
            ),
        )
        self.roster = tuple(dict(r) for r in roster)
        # Existing observation validates original native seven resources, schema
        # and initialized identity. No caller supplies their success status.
        before = await asyncio.to_thread(self._observe_infrastructure)
        if (
            before.get("status") != "observed"
            or before.get("original_resources") != self.application.resources
        ):
            raise InvalidMutation("Actual original infrastructure observation unavailable")
        self._store = S3ObjectStore(self.settings)
        await asyncio.to_thread(
            physical_prefix_inventory,
            self._store._client,
            bucket=self._store.bucket,
            prefix=self._prefix,
            sink=self._physical,
            inventory_phase="opening",
        )
        self._before = before
        open_starts = getattr(self.application, "open_task_start_collector", None)
        if open_starts is not None:
            self._pending_starts = await open_starts(
                self.plan, self.settings.temporal_namespace, self.sources, self.roster
            )
        self._stage = "opened"

    async def collect_before_infrastructure_stop(
        self, record: Any, closure: NativeBusinessClosure, client: Any
    ) -> CollectedBusinessSources:
        import asyncio

        if (
            self._closed
            or self._stage != "opened"
            or self.roster is None
            or self._before is None
            or self._store is None
            or compile_run_privacy_plan(record.snapshot) != self.plan
        ):
            raise InvalidMutation("Actual same-Run opening/infrastructure must precede sealing")
        closure = validate_native_business_closure(record, closure)
        if (
            closure.run_id,
            closure.run_checksum,
            closure.source_plan_checksum,
            closure.namespace,
        ) != (
            self.plan.run_id,
            record.receipt.checksum,
            self.plan.checksum,
            self.settings.temporal_namespace,
        ):
            raise InvalidMutation("Native business closure belongs to a different Run or namespace")
        if client.namespace != self.settings.temporal_namespace:
            raise InvalidMutation("Original native namespace required")
        # A partial online attempt cannot be retried after the host stopped any
        # foundation service. Failure is retained instead of silently rereading.
        self._stage = "collecting"
        start_errors = {}
        if self._pending_starts is not None:
            await self._pending_starts.close()
            start_errors = dict(self._pending_starts.read_errors)
            self._pending_starts = None
        # Stronger first-seal boundary: no still-live evaluation command or
        # business Workflow is silently accepted as global zero.
        running = []
        async for execution in client.list_workflows(
            query='ExecutionStatus = "Running"', page_size=1
        ):
            running.append(execution.id)
        if running:
            raise InvalidMutation("Every native Workflow must be terminal before source sealing")
        originals: list[EncoderTuple] = []
        hashes: dict[str, list[str]] = {"sources": [], "telemetry_receiver": [], "dispatchers": []}
        for source in self.sources:
            process = read_native_journal(source.directory / "process.jsonl")
            native_seal = await asyncio.to_thread(source.parent.seal, process, timeout_seconds=30)
            # Reopen only after real waitpid + both final EOF; the pre-exit
            # journal prefix cannot masquerade as the final complete ledger.
            business = read_native_journal(source.directory / "business.jsonl")
            if any(kind == "runtime_native_task_start" for kind, _, _ in business):
                raise InvalidMutation("The pending database source must originate in its collector")
            business += source.parent.sealed_task_starts()
            if source.slot in TELEMETRY_SLOTS:
                if any(
                    sum(kind == expected for kind, _meta, _raw in business) != 1
                    for expected in ("otlp_opening", "otlp_closing", "metric_reader_closing")
                ):
                    raise InvalidMutation(
                        "Actual exporter opening, final close and reader drain required"
                    )
                receivers = [raw for kind, _meta, raw in business if kind == "otlp_receiver"]
                if len(receivers) != 1:
                    raise InvalidMutation(
                        "Actual exporter requires its independent closed receiver original"
                    )
                receiver = json.loads(receivers[0], object_pairs_hook=_pairs)
                if (
                    receiver.get("receiver_closed") is not True
                    or receiver.get("receiver_drained") is not True
                    or receiver.get("failed_requests") != 0
                    or receiver.get("rejected_requests") != 0
                ):
                    raise InvalidMutation("Actual independent receiver did not close successfully")
                hashes["telemetry_receiver"].append(_sha(receivers[0]))
            if source.slot in {"documents", "publication"}:
                opening = _owned_bytes(source.directory / "source-opening.json")
                index_raw = _owned_bytes(source.directory / "source-closing-index.json")
                index = json.loads(index_raw, object_pairs_hook=_pairs)
                if index.get("complete") is not True or not index.get("pages"):
                    raise InvalidMutation("Actual normal source journal closing pages required")
                documents = [
                    ("normal_source_journal_opening", {"slot": source.slot}, opening),
                    ("normal_source_journal_index", {"slot": source.slot}, index_raw),
                ]
                for page in index["pages"]:
                    path = Path(page["path"])
                    if path.parent != source.directory:
                        raise InvalidMutation(
                            "Normal closing page escaped its server-selected directory"
                        )
                    raw = _owned_bytes(path)
                    if _sha(raw) != page["sha256"]:
                        raise InvalidMutation("Original normal source journal page changed")
                    documents.append(
                        (
                            "normal_source_journal_page",
                            {"slot": source.slot, "path_name": path.name},
                            raw,
                        )
                    )
                business = (*business, *documents)
                hashes["sources"].extend(_sha(raw) for _kind, _meta, raw in documents)
            if source.slot == "dispatcher":
                identities = [
                    (kind, meta, raw)
                    for kind, meta, raw in business
                    if kind == "runtime_native_client"
                ]
                if not identities:
                    raise InvalidMutation("Actual dispatcher connection identity original required")
                hashes["dispatchers"].extend(
                    _sha(_raw([kind, meta, _sha(raw)])) for kind, meta, raw in identities
                )
            originals.extend(
                (source.producer_instance_id, source.epoch_id, kind, meta, raw)
                for kind, meta, raw in (*business, *native_seal)
            )
        if closure.unstarted_task_ids:
            # The original dispatchers are now drained and their pipes are at EOF.
            # An intervening start, even one that already finished, invalidates the seal.
            await require_native_absence(
                client, self.plan.scope.tenant_id, closure.unstarted_task_ids
            )
            async for _ in client.list_workflows(query='ExecutionStatus = "Running"', page_size=1):
                raise InvalidMutation("A native Workflow started during interrupted source sealing")
        records = tuple((kind, meta, raw) for _p, _e, kind, meta, raw in originals)
        await asyncio.to_thread(
            capture_physical_closing,
            self._store._client,
            bucket=self._store.bucket,
            prefix=self._prefix,
            sink=self._physical,
            native_records=records,
        )
        after = await asyncio.to_thread(self._observe_infrastructure)
        if (
            after.get("status") != "observed"
            or after.get("original_resources") != self._before["original_resources"]
        ):
            raise InvalidMutation(
                "Original native infrastructure changed during the business window"
            )
        api = next(s for s in self.sources if s.slot == "api")
        # Parent-owned normalization/inventory records share the original API
        # capture epoch, as the existing finite encoder contract requires. Their
        # payloads explicitly identify this native parent collection purpose.
        physical = [
            (kind, {**meta, "native_collector_pid": os.getpid()}, raw)
            for kind, meta, raw in self._physical.records
        ]
        if start_errors:
            originals.append(
                (
                    api.producer_instance_id,
                    api.epoch_id,
                    "runtime_task_start_collector_health",
                    {"read_errors": start_errors},
                    b"",
                )
            )
        originals.extend(
            (api.producer_instance_id, api.epoch_id, kind, meta, raw)
            for kind, meta, raw in physical
        )
        native_document = {
            **closure.source_identity(),
            "global_running_ids": running,
        }
        observations = (
            ("before", self._before),
            ("after", after),
            ("native_closed", native_document),
        )
        originals.extend(
            (
                api.producer_instance_id,
                api.epoch_id,
                "infrastructure_native_observation",
                {"phase": phase, "native_collector_pid": os.getpid()},
                _raw(doc),
            )
            for phase, doc in observations
        )
        observed_checksums = [_sha(_raw(self._before)), _sha(_raw(after))]
        physical_hashes = [_sha(_raw([kind, meta, _sha(raw)])) for kind, meta, raw in physical]
        inventory = {
            "temporal": {
                "disposition": "captured",
                "original_checksums": [_sha(_raw(native_document)), *observed_checksums],
            },
            "postgresql": {
                "disposition": "captured",
                "coverage": "native_resources_schema_identity_inventory_only",
                "original_checksums": observed_checksums,
            },
            "oidc": {
                "disposition": "captured",
                "coverage": "native_resources_schema_identity_inventory_only",
                "original_checksums": observed_checksums,
            },
            "s3": {"disposition": "captured", "original_checksums": physical_hashes},
            "sources": {"disposition": "captured", "original_checksums": hashes["sources"]},
            "telemetry_receiver": {
                "disposition": "captured",
                "original_checksums": hashes["telemetry_receiver"],
            },
            "dispatchers": {"disposition": "captured", "original_checksums": hashes["dispatchers"]},
        }
        if any(not item["original_checksums"] for item in inventory.values()):
            raise InvalidMutation("An original infrastructure source has no captured native basis")
        binding = runtime_binding(record).model_dump(mode="json")
        top_opening: EncoderTuple = (
            api.producer_instance_id,
            api.epoch_id,
            "sealed_runtime_opening",
            {
                "binding": binding,
                "processes": list(self.roster),
                "infrastructure_inventory": inventory,
            },
            b"",
        )
        top_closing: EncoderTuple = (
            api.producer_instance_id,
            api.epoch_id,
            "sealed_runtime_closing",
            {"roster_checksum": payload_checksum(list(self.roster))},
            b"",
        )
        self._closed = True
        rows = _frozen_rows((top_opening, *originals, top_closing))
        self._collected = CollectedBusinessSources(_raw(binding), rows, _rows_checksum(rows))
        self._restore_armed = arm_after_business_closure(record, self._restore_opening, closure)
        self._stage = "online_closed"
        # No captured live client can be reached by the offline stage.
        self._captured_ports += (self._store, self._store._client, client)
        self._store = None
        self.application = self.settings = self._observe_infrastructure = None
        return self._collected

    def seal_offline(
        self,
        *,
        record: Any,
        collected: CollectedBusinessSources,
        infrastructure: Mapping[str, Any],
    ) -> OfflineSealedSources:
        """Pure byte verification and encoding; no file/native/network operation.

        All original reports/files are retained together with the Run/plan/window
        binding. Byte validity does not classify output privacy or prove that a
        host-selected Run opening timestamp is an authentic business boundary.
        """

        if (
            self._stage != "online_closed"
            or collected is not self._collected
            or collected.binding_json != _raw(runtime_binding(record).model_dump(mode="json"))
            or collected.checksum != _rows_checksum(collected.originals)
        ):
            raise InvalidMutation("Same-Run immutable online collection required for offline seal")
        # Snapshot mutable wrappers before running the independent pure verifier.
        # No typed result or caller 'complete' flag can replace original bytes.
        if (
            not isinstance(infrastructure, Mapping)
            or not infrastructure
            or any(type(value) is not ContainerStreamEvidence for value in infrastructure.values())
        ):
            raise InvalidMutation("Independent typed infrastructure byte evidence required")
        evidence = {}
        for service, item in infrastructure.items():
            if not isinstance(service, str) or any(
                not isinstance(name, str) or type(raw) is not bytes
                for name, raw in item.files.items()
            ):
                raise InvalidMutation("Protected complete infrastructure file bytes required")
            if "result.json" in item.files:
                raise InvalidMutation("Original report bytes must be separate from stream files")
            evidence[service] = ContainerStreamEvidence(
                json.loads(_raw(dict(item.report)), object_pairs_hook=_pairs),
                dict(item.files),
                item.report_raw,
            )
        opening = self.infrastructure_opening
        if self._semantic_configuration_checksum != payload_checksum(
            [(name, _sha(raw)) for name, raw in sorted(opening.semantic_configuration_files)]
        ):
            raise InvalidMutation("Configuration source selection changed after original opening")
        verified = verify_infra_streams(
            opening.resource_proof_raw,
            opening.run_opened_at,
            evidence,
            expected_resource_proof_sha256=_sha(opening.resource_proof_raw),
            docker_binary=opening.docker_binary,
            docker_socket=opening.docker_socket,
            docker_binary_sha256=opening.docker_binary_sha256,
            follower_uid=opening.follower_uid,
            follower_parent_pid=opening.follower_parent_pid,
        )
        if verified.structural_unavailable:
            raise InvalidMutation("Infrastructure complete byte evidence is unavailable")
        if (
            verified.resource_proof_sha256 != _sha(opening.resource_proof_raw)
            or verified.run_opened_at != opening.run_opened_at
            or len(verified.suffixes) != 8
        ):
            raise InvalidMutation("Original infrastructure opening differs from byte verification")
        api = next(s for s in self.sources if s.slot == "api")
        rows: list[FrozenTuple] = list(collected.originals[:-1])

        def append(kind: str, meta: Mapping[str, Any], raw: bytes) -> None:
            rows.append((api.producer_instance_id, api.epoch_id, kind, _raw(meta), raw))

        append(
            "infrastructure_byte_verification_basis",
            {
                "binding": json.loads(collected.binding_json),
                "resource_proof_sha256": verified.resource_proof_sha256,
                "run_opened_at": verified.run_opened_at,
                "docker_binary": opening.docker_binary,
                "docker_socket": opening.docker_socket,
                "docker_binary_sha256": opening.docker_binary_sha256,
                "follower_uid": opening.follower_uid,
                "follower_parent_pid": opening.follower_parent_pid,
                "namespace": opening.namespace,
                "temporal_task_queues": opening.temporal_task_queues,
                "semantic_configuration_checksum": self._semantic_configuration_checksum,
                "record_checksums": verified.record_checksums,
                "initializer_nonparticipants": verified.initializer_nonparticipants,
                "unavailable": list(verified.unavailable_codes),
                "semantic_status": "unclassified",
                "verification_status": "not_verified",
            },
            opening.resource_proof_raw,
        )
        for service, item in sorted(evidence.items()):
            append(
                "infrastructure_stream_report",
                {"service": service},
                item.report_raw if item.report_raw is not None else _raw(item.report),
            )
            for name, raw in sorted(item.files.items()):
                append(
                    "infrastructure_stream_original",
                    {"service": service, "source_name": name, "sha256": _sha(raw)},
                    raw,
                )
        for suffix in verified.suffixes:
            append(
                "infrastructure_container_output",
                {
                    "service": suffix.service,
                    "container_id": suffix.container_id,
                    "image": suffix.image_id,
                    "started_at": suffix.container_started_at,
                    "stream": suffix.stream,
                    "cut_at_A": suffix.cut_at_A,
                    "attachment_B_bytes": suffix.attachment_B_bytes,
                    "raw_sha256": _sha(suffix.raw),
                    "semantic_status": "unclassified",
                    "verification_status": "not_verified",
                },
                suffix.raw,
            )
        if opening.semantic_configuration_files:
            from gridcrew_observability.privacy_infrastructure_configuration import (
                read_configuration_originals,
            )

            resources = json.loads(opening.resource_proof_raw, object_pairs_hook=_pairs)
            for name, raw in opening.semantic_configuration_files:
                service = name.removeprefix("configuration-").removesuffix(".json")
                read_configuration_originals(
                    raw,
                    resource=resources["containers"][service],
                    expected_epoch=evidence[service].report["native_observations"]["opening"],
                    docker_binary=opening.docker_binary,
                    docker_socket=opening.docker_socket,
                    docker_binary_sha256=opening.docker_binary_sha256,
                )
                append("infrastructure_restoration_original", {"source_name": name}, raw)
        rows.append(collected.originals[-1])
        originals = tuple(rows)
        self._sealed = OfflineSealedSources(
            collected.binding_json,
            originals,
            _rows_checksum(originals),
            verified.unavailable_codes,
        )
        self._infrastructure_originals = (
            *tuple(
                ("capture-" + service + "/" + name, raw)
                for service, item in sorted(evidence.items())
                for name, raw in (
                    (
                        "result.json",
                        item.report_raw if item.report_raw is not None else _raw(item.report),
                    ),
                    *sorted(item.files.items()),
                )
            ),
            *opening.semantic_configuration_files,
        )
        self._stage = "offline_sealed"
        return self._sealed

    def restoration_source_binding(self, record: Any) -> bytes:
        """Obtain the server-issued binding after online reads and all seven EOFs."""
        if self._stage not in {"online_closed", "offline_sealed"} or self._restore_armed is None:
            raise InvalidMutation("Closed original business sources required before restoration")
        return infrastructure_restore_source_binding(record, self._restore_armed)

    def verify_restoration(
        self,
        record: Any,
        native_business_closure: NativeBusinessClosure,
        originals: InfrastructureRestoreOriginals,
    ) -> object:
        """Validate the actual native stop/restore source; this performs no service actions."""
        if self._stage != "offline_sealed" or self._restored is not None:
            raise InvalidMutation("One restoration verification follows the original offline seal")
        if type(originals) is not InfrastructureRestoreOriginals:
            raise InvalidMutation("Protected immutable restoration originals required")
        files = dict(originals.files)
        if any(files.get(name) != raw for name, raw in self._infrastructure_originals):
            raise InvalidMutation("Restoration source substituted the sealed infrastructure bytes")
        cap = verify_infrastructure_restore(
            record, self._restore_armed, native_business_closure, originals
        )
        self._restoration_originals, self._restored = originals, cap
        return cap

    def _with_restoration_sources(
        self, originals: tuple[EncoderTuple, ...]
    ) -> tuple[EncoderTuple, ...]:
        """Record the verified source coverage without granting log privacy."""
        if self._restoration_originals is None:
            raise InvalidMutation("Original restoration sources unavailable")
        p, e, kind, payload, raw = originals[0]
        opening = json.loads(_raw(payload), object_pairs_hook=_pairs)
        binding = opening["binding"]
        proof_files = self._restoration_originals.files
        checksums = {name: _sha(body) for name, body in proof_files}
        descriptor = {
            "profile": "gridcrew.infrastructure-restoration.v1",
            "binding": binding,
            "original_checksums": checksums,
        }
        for face, service in (
            ("temporal", "temporal"),
            ("postgresql", "postgres"),
            ("oidc", "keycloak"),
            ("s3", "seaweedfs"),
        ):
            entry = opening["infrastructure_inventory"][face]
            entry["coverage"] = "native_closed_container_output_v1"
            entry["container_service"] = service
            entry["original_checksums"] = sorted(
                set(
                    [
                        *entry["original_checksums"],
                        checksums["capture-" + service + "/stdout.run-suffix.bin"],
                        checksums["capture-" + service + "/stderr.run-suffix.bin"],
                    ]
                )
            )
        native = dict(self._infrastructure_originals)
        added = tuple(
            (p, e, "infrastructure_restoration_original", {"source_name": name}, body)
            for name, body in proof_files
            if native.get(name) != body
        )
        proof: EncoderTuple = (
            p,
            e,
            "infrastructure_restoration_basis",
            descriptor,
            dict(proof_files)["source-binding.json"],
        )
        return ((p, e, kind, opening, raw), *originals[1:-1], *added, proof, originals[-1])

    async def archive_after_restore(
        self,
        *,
        subject: Any,
        record: Any,
        native_business_closure: NativeBusinessClosure,
        sealed: OfflineSealedSources,
        restoration_capability: object,
        build_fresh_ports: Callable[[], tuple[Any, Any]],
    ) -> Any:
        if (
            self._stage != "offline_sealed"
            or sealed is not self._sealed
            or sealed.binding_json != _raw(runtime_binding(record).model_dump(mode="json"))
            or sealed.checksum != _rows_checksum(sealed.originals)
        ):
            raise InvalidMutation("Same-Run immutable offline seal required before fresh archive")
        closure = validate_native_business_closure(record, native_business_closure)
        if restoration_capability is not self._restored or self._restoration_originals is None:
            raise InvalidMutation("Original same-Run restoration capability required")
        require_infrastructure_restored(
            restoration_capability, sealed.binding_json, run_checksum=record.receipt.checksum
        )
        archives, index = _fresh_archive_ports(build_fresh_ports, self._captured_ports)
        self._stage = "archive_attempted"
        originals: tuple[EncoderTuple, ...] = tuple(
            (p, e, k, json.loads(meta, object_pairs_hook=_pairs), raw)
            for p, e, k, meta, raw in sealed.originals
        )
        originals = self._with_restoration_sources(originals)
        registration = await archive_sealed_runtime(
            subject, record, originals, archives, native_business_closure=closure
        )
        # Caller supplies the existing SqlPrivacyWindowIndex composed with its
        # validate_sealed_registration verifier and normal authorization service.
        return await index.record(
            subject, registration, source_kind="evaluation_privacy_runtime_window_v1"
        )
