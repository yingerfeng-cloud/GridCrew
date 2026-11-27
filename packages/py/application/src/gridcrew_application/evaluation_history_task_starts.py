"""Compare a pending Temporal persistence row to its subsequently recorded start event."""

import base64
import hashlib
import json
from collections.abc import Mapping
from functools import cache
from typing import Any, Literal
from uuid import UUID

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory
from google.protobuf.message import DecodeError
from gridcrew_contracts.evaluation_history_member_claims import HistoryTaskStart
from temporalio.api.common.v1 import WorkflowExecution
from temporalio.api.history.v1 import HistoryEvent

from gridcrew_application import InvalidMutation

# Temporal 1.31.2 uses this request ID only for a workflow task returned on completion.
_INLINE_WORKFLOW_REQUEST_ID = "request-from-RespondWorkflowTaskCompleted"

# Field numbers from the PostgreSQL persistence messages in Temporal server v1.31.2.
# All other fields stay in the protected original, including fields added by the server.
_FIELDS = {
    "workflow": {
        "namespace_id": (1, 9),
        "workflow_id": (2, 9),
        "scheduled": (23, 3),
        "started": (24, 3),
        "attempt": (26, 5),
        "request": (31, 9),
    },
    "activity": {
        "started": (5, 3),
        "activity_id": (8, 9),
        "request": (9, 9),
        "attempt": (17, 5),
        "worker": (19, 9),
        "scheduled": (30, 3),
    },
    "child": {
        "workflow_id": (5, 9),
        "run_id": (6, 9),
        "namespace": (9, 9),
        "namespace_id": (14, 9),
    },
    # Temporal server v1.31.2, adminservice.DescribeMutableState and
    # persistence.WorkflowMutableState / WorkflowExecutionState.
    "describe": {"namespace": (1, 9), "execution": (2, 12), "skip_force_reload": (3, 8)},
    "response": {"cached_state": (3, 12)},
    "mutable": {"execution_info": (7, 12), "execution_state": (8, 12)},
    "execution": {"run_id": (2, 9)},
}

type _Projection = Literal[
    "workflow", "activity", "child", "describe", "response", "mutable", "execution"
]


@cache
def _state_type(kind: _Projection) -> Any:
    schema = descriptor_pb2.FileDescriptorProto(
        name=f"gridcrew_pending_{kind}.proto", syntax="proto3"
    )
    message = schema.message_type.add(name="PendingStart")
    for name, (number, field_type) in _FIELDS[kind].items():
        message.field.add(name=name, number=number, type=field_type, label=1)
    pool = descriptor_pool.DescriptorPool()
    pool.Add(schema)
    return message_factory.GetMessageClass(pool.FindMessageTypeByName("PendingStart"))


def pending_child(
    raw: bytes, namespace: str, namespace_id: UUID, workflow_id: str, run_id: str
) -> bool:
    if not 0 < len(raw) <= 1024 * 1024:
        return False
    child = _state_type("child").FromString(raw)
    return bool(
        (child.workflow_id, child.run_id) == (workflow_id, run_id)
        and (
            child.namespace_id == str(namespace_id)
            or (not child.namespace_id and child.namespace == namespace)
        )
        and child.namespace in {"", namespace}
    )


def describe_pending_workflow(namespace: str, workflow_id: str, run_id: str) -> bytes:
    execution = WorkflowExecution(workflow_id=workflow_id, run_id=run_id)
    return bytes(
        _state_type("describe")(
            namespace=namespace, execution=execution.SerializeToString(), skip_force_reload=True
        ).SerializeToString()
    )


def cached_workflow_record(
    response: bytes, namespace: str, namespace_id: UUID, workflow_id: str, run_id: UUID
) -> bytes:
    """Archive only the two original submessages needed to verify the exact execution."""
    if not 0 < len(response) <= 1024 * 1024:
        raise InvalidMutation("Pending workflow observation exceeds its source bound")
    cache = _state_type("response").FromString(response).cached_state
    state = _state_type("mutable").FromString(cache)
    if not state.execution_info or not state.execution_state:
        raise InvalidMutation("Native pending workflow is unavailable in server memory")
    # Drop the other mutable-state maps and keep the two native byte strings intact.
    projection = _state_type("mutable")(
        execution_info=state.execution_info, execution_state=state.execution_state
    ).SerializeToString()
    return json.dumps(
        [
            namespace,
            namespace_id.hex,
            workflow_id,
            run_id.hex,
            "workflow",
            None,
            "TemporalServerCache.v1",
            base64.b64encode(projection).decode("ascii"),
        ],
        separators=(",", ":"),
    ).encode()


def persisted_task_start(meta: Mapping[str, Any], raw: bytes) -> HistoryTaskStart:
    """Bind a pending SQL row or server-memory observation to the independent SDK start."""
    try:
        if not 0 < len(raw) <= 1024 * 1024:
            raise ValueError
        namespace, ns_hex, workflow_id, run_hex, kind, schedule_key, encoding, body = json.loads(
            raw
        )
        if (
            kind not in ("workflow", "activity")
            or (namespace, workflow_id, str(UUID(hex=run_hex)), kind)
            != (meta["namespace"], meta["workflow_id"], meta["native_run_id"], meta["kind"])
            or encoding not in {"Proto3", "TemporalServerCache.v1"}
            or len(ns_hex) != 32
            or len(run_hex) != 32
            or not isinstance(body, str)
        ):
            raise ValueError
        namespace_id = UUID(hex=ns_hex)
        body_bytes = base64.b64decode(body.replace("\n", ""), validate=True)
        if encoding == "TemporalServerCache.v1":
            retained = _state_type("mutable").FromString(body_bytes)
            execution = _state_type("execution").FromString(retained.execution_state)
            if kind != "workflow" or execution.run_id != meta["native_run_id"]:
                raise ValueError
            body_bytes = retained.execution_info
        state = _state_type(kind).FromString(body_bytes)
        if state.scheduled <= 0:
            raise ValueError
        if kind != "workflow" or state.request != _INLINE_WORKFLOW_REQUEST_ID:
            request_id = UUID(state.request)
            if request_id.version != 4 or str(request_id) != state.request:
                raise ValueError
        worker, attempt, activity_id = meta["worker"], state.attempt, None
        if kind == "workflow":
            if (
                (state.namespace_id, state.workflow_id) != (str(namespace_id), workflow_id)
                or schedule_key is not None
                or type(meta["sdk_started_event_id"]) is not int
                or state.started != meta["sdk_started_event_id"]
                or state.started <= state.scheduled
            ):
                raise ValueError
        else:
            activity_id = state.activity_id
            # -124 is the pinned server's transient ID for an executing retryable activity.
            if (
                type(schedule_key) is not int
                or type(meta["attempt"]) is not int
                or schedule_key != state.scheduled
                or (state.worker, activity_id, attempt)
                != (worker, meta["activity_id"], meta["attempt"])
                or (state.started != -124 and state.started <= state.scheduled)
            ):
                raise ValueError
        return HistoryTaskStart(
            kind=kind,
            origin="server_cache" if encoding == "TemporalServerCache.v1" else "database",
            scheduled_event_id=state.scheduled,
            started_event_id=state.started,
            attempt=attempt,
            activity_id=activity_id,
            worker=worker,
            request_sha256=hashlib.sha256(state.request.encode("ascii")).hexdigest(),
            source_checksum=hashlib.sha256(raw).hexdigest(),
        )
    except (AttributeError, DecodeError, KeyError, TypeError, UnicodeError, ValueError) as error:
        raise InvalidMutation("Pending task record differs from its native SDK start") from error


def matched_task_start(
    event: HistoryEvent,
    text: str,
    starts: tuple[HistoryTaskStart, ...],
    scheduled: HistoryEvent,
) -> str | None:
    """Only the same physical start, worker and actual request bytes can supply a claim."""
    field = event.WhichOneof("attributes")
    scheduled_field = scheduled.WhichOneof("attributes")
    binding: tuple[str, int, str, str | None, int]
    if (
        field == "workflow_task_started_event_attributes"
        and scheduled_field == "workflow_task_scheduled_event_attributes"
    ):
        attrs = event.workflow_task_started_event_attributes
        binding = (
            "workflow",
            attrs.scheduled_event_id,
            attrs.identity,
            None,
            scheduled.workflow_task_scheduled_event_attributes.attempt,
        )
        identity = attrs.request_id
    elif (
        field == "activity_task_started_event_attributes"
        and scheduled_field == "activity_task_scheduled_event_attributes"
    ):
        activity = event.activity_task_started_event_attributes
        binding = (
            "activity",
            activity.scheduled_event_id,
            activity.identity,
            scheduled.activity_task_scheduled_event_attributes.activity_id,
            activity.attempt,
        )
        identity = activity.request_id
    else:
        return None
    if text != identity or not 0 < scheduled.event_id == binding[1] < event.event_id:
        return None
    matching = [
        source
        for source in starts
        if (
            source.kind,
            source.scheduled_event_id,
            source.worker,
            source.activity_id,
            source.attempt,
        )
        == binding
        and (
            source.started_event_id == event.event_id
            or (source.kind == "activity" and source.started_event_id == -124)
        )
    ]
    if (
        len(matching) == 1
        and matching[0].request_sha256 == hashlib.sha256(text.encode()).hexdigest()
    ):
        return matching[0].source_checksum
    return None
