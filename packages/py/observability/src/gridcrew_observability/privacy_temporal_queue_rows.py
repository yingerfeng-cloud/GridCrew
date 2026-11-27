"""Verify exact sticky queue registrations used to identify Temporal's own GC records."""

import base64
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
from google.protobuf.message import DecodeError

# The four identifying fields of persistence/v1/TaskQueueInfo in the locked server.
_schema = descriptor_pb2.FileDescriptorProto(name="gridcrew_queue_row.proto", syntax="proto3")
_message = _schema.message_type.add(name="TaskQueueInfo")
for _number, _name, _kind in (
    (1, "namespace_id", 9),
    (2, "name", 9),
    (3, "task_type", 5),
    (4, "kind", 5),
):
    _message.field.add(number=_number, name=_name, type=_kind, label=1)
_pool = descriptor_pool.DescriptorPool()
_pool.Add(_schema)
QueueInfo: Any = message_factory.GetMessageClass(_pool.FindMessageTypeByName("TaskQueueInfo"))
_UUID4 = r"[0-9a-f]{12}4[0-9a-f]{3}[89ab][0-9a-f]{15}"
_OWNER = re.compile(rf"(?:gridcrew-m3-agent-usage-v2:{_UUID4}|gridcrew\.m3\.evaluation-only\.v1)")
DIRECTORY_FILE = "temporal-preexisting-workflow-queues.json"


def registered_name(namespace_id: UUID, key: bytes, data: bytes) -> str:
    if not 0 < len(data) <= 8192 or not 17 < len(key) <= 256:
        raise ValueError("Native queue record exceeds its metadata bounds")
    try:
        info = QueueInfo.FromString(data)
    except DecodeError as error:
        raise ValueError("Invalid native queue record") from error
    name = str(info.name)
    owner, _, suffix = name.rpartition("-")
    if (
        (info.namespace_id, info.task_type, info.kind) != (str(namespace_id), 1, 2)
        or _OWNER.fullmatch(owner) is None
        or re.fullmatch(_UUID4, suffix) is None
        or key != namespace_id.bytes + name.encode("ascii") + b"\x01"
    ):
        raise ValueError("Native sticky Workflow queue key and record differ")
    return name


@dataclass(frozen=True, slots=True)
class OpeningQueueDirectory:
    namespace_id: str
    observed_at: datetime
    names: frozenset[str]

    def precedes_deletion(self, namespace: object, queue: object, stamp: object) -> bool:
        if namespace != self.namespace_id or not isinstance(queue, str) or queue not in self.names:
            return False
        if not isinstance(stamp, str):
            return False
        try:
            when = datetime.fromisoformat(stamp)
            return when.tzinfo is not None and self.observed_at <= when
        except ValueError:
            return False


def opening_directory(
    document: Mapping[str, Any],
    *,
    namespace_id: str,
    run_id: str,
    postgres_id: str,
    temporal_id: str,
    opened_at: str,
) -> OpeningQueueDirectory:
    """Both the live check and the sealed replay verify the same original bytes."""
    if set(document) != {
        "profile",
        "run_id",
        "postgres_id",
        "temporal_id",
        "namespace_id",
        "captured_at",
        "rows",
    } or (
        document["profile"],
        document["run_id"],
        document["postgres_id"],
        document["temporal_id"],
        document["namespace_id"],
    ) != ("gridcrew.temporal.opening-queues.v1", run_id, postgres_id, temporal_id, namespace_id):
        raise ValueError("Queue directory belongs to another run or deployment")
    observed = datetime.fromisoformat(document["captured_at"])
    opening = datetime.fromisoformat(opened_at)
    if observed.tzinfo is None or opening.tzinfo is None or observed < opening:
        raise ValueError("Unexpected opening queue observation time")
    rows = document["rows"]
    if not isinstance(rows, list) or len(rows) > 256:
        raise ValueError("Invalid queue directory size")
    namespace = UUID(namespace_id)
    seen: set[tuple[int, str]] = set()
    for row in rows:
        if (
            not isinstance(row, dict)
            or set(row) != {"store", "key", "data"}
            or type(row["store"]) is not int
            or row["store"] not in (1, 2)
            or not isinstance(row["key"], str)
            or len(row["key"]) > 344
            or not isinstance(row["data"], str)
            or len(row["data"]) > 10924
        ):
            raise ValueError("Unknown native queue store")
        name = registered_name(
            namespace,
            base64.b64decode(row["key"], validate=True),
            base64.b64decode(row["data"], validate=True),
        )
        identity = (row["store"], name)
        if identity in seen:
            raise ValueError("Duplicate native queue row")
        seen.add(identity)
    return OpeningQueueDirectory(namespace_id, observed, frozenset(name for _, name in seen))
