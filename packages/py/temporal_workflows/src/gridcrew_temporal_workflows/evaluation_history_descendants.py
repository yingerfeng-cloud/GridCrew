"""Observe every linked approval History without commands or unpinned latest reads.

The parent sequence is already fully collected by its caller. Child discovery uses
all native links, including children that never returned an approved step. Missing
sources stay explicit; observations are not an assertion of complete privacy.
"""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, timedelta
from math import isfinite
from time import monotonic
from typing import Any, Final
from uuid import UUID

from gridcrew_contracts.evaluation_history_boundary import (
    NativeHistoryDescendantRun,
    NativeHistoryDescendantSources,
)
from gridcrew_contracts.evaluation_history_boundary import (
    descendant_history_verifier_checksum as _descendant_history_verifier_checksum,
)
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_commands import ApprovalWorkflowInput
from gridcrew_domain.assembly import payload_checksum
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError

from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.evaluation_history_boundary import observe_history_boundary

ChildHistoryAuthorizer = Callable[[UUID], Awaitable[None]]
_START: Final = "workflow_execution_started_event_attributes"
_CONTINUED: Final = "workflow_execution_continued_as_new_event_attributes"
_INITIATED: Final = "start_child_workflow_execution_initiated_event_attributes"
_CHILD_STARTED: Final = "child_workflow_execution_started_event_attributes"
_START_FAILED: Final = "start_child_workflow_execution_failed_event_attributes"
_CLOSE = {
    WorkflowExecutionStatus.COMPLETED: "workflow_execution_completed_event_attributes",
    WorkflowExecutionStatus.FAILED: "workflow_execution_failed_event_attributes",
    WorkflowExecutionStatus.CANCELED: "workflow_execution_canceled_event_attributes",
    WorkflowExecutionStatus.TERMINATED: "workflow_execution_terminated_event_attributes",
    WorkflowExecutionStatus.TIMED_OUT: "workflow_execution_timed_out_event_attributes",
    WorkflowExecutionStatus.CONTINUED_AS_NEW: _CONTINUED,
}
_CHILD_TERMINALS = {
    "child_workflow_execution_" + suffix + "_event_attributes"
    for suffix in ("completed", "failed", "canceled", "terminated", "timed_out")
} | {_START_FAILED}
_MAX_RUNS, _MAX_EVENTS, _MAX_BYTES = 32, 8192, 8388608


def descendant_history_verifier_checksum() -> str:
    return _descendant_history_verifier_checksum()


def _hash(events: Sequence[HistoryEvent]) -> tuple[str, int]:
    digest, size = hashlib.sha256(b"gridcrew.native.events.v1\0"), 0
    for event in events:
        raw = event.SerializeToString(deterministic=True)
        size += len(raw)
        digest.update(len(raw).to_bytes(4, "big") + raw)
    return digest.hexdigest(), size


def _signature(description: Any) -> tuple[object, ...]:
    parent = description.raw_description.workflow_execution_info.parent_execution
    return (
        description.namespace,
        description.id,
        description.run_id,
        description.workflow_type,
        description.task_queue,
        parent.workflow_id,
        parent.run_id,
        description.status,
        description.history_length,
        description.start_time,
        description.close_time,
    )


class _Unavailable(ValueError):
    """Internal bounded source failure; never an authorization failure."""


@dataclass(frozen=True)
class _Child:
    workflow_id: str
    run_id: str
    parent_workflow_id: str
    parent_run_id: str
    initiated_event_id: int
    approval_id: UUID
    input_bytes: bytes
    first_run_id: str
    previous_run_id: str | None = None


class _Collection:
    def __init__(
        self,
        client: Client,
        parent: EvaluationNativeTarget,
        authorizer: ChildHistoryAuthorizer | None,
        max_history_bytes: int,
        max_history_events: int,
        max_collection_seconds: float,
    ) -> None:
        self.client, self.parent, self.authorizer = client, parent, authorizer
        self.runs: list[NativeHistoryDescendantRun] = []
        self.missing: set[str] = set()
        self.edges: list[dict[str, object]] = []
        self.authorized: set[UUID] = set()
        self.visited: set[tuple[str, str]] = set()
        self.event_count = self.byte_count = 0
        self.max_bytes, self.max_events = max_history_bytes, max_history_events
        self.deadline = monotonic() + max_collection_seconds

    def _frame(self, event: HistoryEvent, parent_ids: tuple[str, str]) -> UUID:
        attr = event.start_child_workflow_execution_initiated_event_attributes
        if (
            len(attr.input.payloads) != 1
            or attr.input.payloads[0].metadata.get("encoding") != b"json/plain"
        ):
            raise _Unavailable("child_input_unavailable")
        raw = decode_json(
            attr.input.payloads[0].data, max_bytes=262144, max_depth=24, max_nodes=32768
        )
        if not isinstance(raw, dict):
            raise _Unavailable("child_input_unavailable")
        frame: TaskAgentApprovalWorkflowInput | ApprovalWorkflowInput
        if raw.get("profile") == "gridcrew.task.agent.approval-workflow.v1":
            frame = TaskAgentApprovalWorkflowInput.model_validate(raw)
            if (
                frame.parent.namespace,
                frame.parent.workflow_id,
                frame.parent.run_id,
                frame.execution_principal_id,
                frame.child_workflow_id,
            ) != (
                self.parent.namespace,
                *parent_ids,
                self.parent.execution_principal_id,
                attr.workflow_id,
            ):
                raise _Unavailable("child_input_scope_unavailable")
        else:
            frame = ApprovalWorkflowInput.model_validate(raw)
            if attr.workflow_id != (
                f"gc-approval-v1-{frame.tenant_id.hex}-{frame.task_id.hex}-r{frame.round}"
            ):
                raise _Unavailable("child_input_scope_unavailable")
        if (frame.tenant_id, frame.task_id) != (self.parent.tenant_id, self.parent.task_id):
            raise _Unavailable("child_input_scope_unavailable")
        return frame.approval_id

    async def discover(
        self, workflow_id: str, run_id: str, events: Sequence[HistoryEvent], *, depth: int = 0
    ) -> None:
        initiated = [e for e in events if e.HasField(_INITIATED)]
        ids = {e.event_id for e in initiated}
        starts: dict[int, list[HistoryEvent]] = {}
        terminals: dict[int, list[HistoryEvent]] = {}
        for event in events:
            field = event.WhichOneof("attributes")
            if field == _CHILD_STARTED or field in _CHILD_TERMINALS:
                assert field is not None
                key = getattr(event, field).initiated_event_id
                (starts if field == _CHILD_STARTED else terminals).setdefault(key, []).append(event)
                if key not in ids:
                    self.missing.add("child_orphan_link")
        if len(ids) != len(initiated):
            self.missing.add("child_duplicate_link")
        # Record all edges before an I/O timeout can stop collection. Only digests
        # of raw native link bytes enter this deterministic source inventory.
        for init in initiated:
            group = [init, *starts.get(init.event_id, []), *terminals.get(init.event_id, [])]
            self.edges.append(
                {
                    "parent": (workflow_id, run_id),
                    "event": init.event_id,
                    "checksum": _hash(group)[0],
                }
            )
        for init in initiated:
            if monotonic() >= self.deadline:
                self.missing.add("child_collection_timeout")
                return
            attr = init.start_child_workflow_execution_initiated_event_attributes
            begun, ended = starts.get(init.event_id, []), terminals.get(init.event_id, [])
            if len(begun) > 1 or len(ended) > 1:
                self.missing.add("child_ambiguous_link")
                continue
            if ended and ended[0].HasField(_START_FAILED):
                failure = ended[0].start_child_workflow_execution_failed_event_attributes
                if (
                    begun
                    or ended[0].event_id <= init.event_id
                    or failure.workflow_id != attr.workflow_id
                ):
                    self.missing.add("child_failed_start_link")
                # A proved failed start creates no physical child Run.
                continue
            if not begun:
                self.missing.add("child_started_run_unavailable")
                continue
            start = begun[0].child_workflow_execution_started_event_attributes
            execution = start.workflow_execution
            if (
                begun[0].event_id <= init.event_id
                or (execution.workflow_id, start.workflow_type.name)
                != (attr.workflow_id, attr.workflow_type.name)
                or not all(0 < len(v) <= 256 for v in (execution.workflow_id, execution.run_id))
            ):
                self.missing.add("child_start_link_mismatch")
                continue
            terminal = ended[0] if ended else None
            if terminal is None:
                self.missing.add("child_terminal_unavailable")
            else:
                terminal_field = terminal.WhichOneof("attributes")
                assert terminal_field is not None
                end = getattr(terminal, terminal_field)
                if (
                    terminal.event_id <= begun[0].event_id
                    or end.started_event_id != begun[0].event_id
                    or (end.workflow_execution.workflow_id, end.workflow_type.name)
                    != (execution.workflow_id, attr.workflow_type.name)
                ):
                    self.missing.add("child_terminal_link_mismatch")
                    continue
            if (attr.namespace or self.parent.namespace) != self.parent.namespace:
                self.missing.add("child_namespace_unavailable")
                continue
            if (
                attr.workflow_type.name != APPROVAL_WORKFLOW_NAME
                or attr.task_queue.name != TASK_WORKFLOW_TASK_QUEUE
            ):
                self.missing.add("child_type_or_queue_unsupported")
                continue
            if depth >= 8:
                self.missing.add("child_depth_bound")
                continue
            try:
                approval_id = self._frame(init, (workflow_id, run_id))
            except _Unavailable as error:
                self.missing.add(str(error))
                continue
            except (ValueError, TypeError, KeyError):
                self.missing.add("child_input_unavailable")
                continue
            child = _Child(
                execution.workflow_id,
                execution.run_id,
                workflow_id,
                run_id,
                init.event_id,
                approval_id,
                attr.input.SerializeToString(deterministic=True),
                execution.run_id,
            )
            await self.chain(child, terminal, depth)

    async def _fetch(self, child: _Child) -> tuple[Any, list[HistoryEvent], str, int]:
        handle = self.client.get_workflow_handle(child.workflow_id, run_id=child.run_id)
        before = await handle.describe(rpc_timeout=timedelta(seconds=2))
        signature = _signature(before)
        if (
            signature[:7]
            != (
                self.parent.namespace,
                child.workflow_id,
                child.run_id,
                APPROVAL_WORKFLOW_NAME,
                TASK_WORKFLOW_TASK_QUEUE,
                child.parent_workflow_id,
                child.parent_run_id,
            )
            or before.status not in _CLOSE
            or not 1 <= before.history_length <= 4096
        ):
            raise _Unavailable("child_description_unavailable")
        if self.event_count + before.history_length > self.max_events:
            raise _Unavailable("child_history_bound_or_gap")
        events: list[HistoryEvent] = []
        size = 0
        async for event in handle.fetch_history_events(
            page_size=128, wait_new_event=False, rpc_timeout=timedelta(seconds=2)
        ):
            size += event.ByteSize()
            expected = (
                EventType.Name(event.event_type).removeprefix("EVENT_TYPE_").lower()
                + "_event_attributes"
            )
            if (
                len(events) >= 4096
                or size > _MAX_BYTES
                or self.event_count + len(events) + 1 > self.max_events
                or self.byte_count + size > self.max_bytes
                or event.event_id != len(events) + 1
                or event.WhichOneof("attributes") != expected
            ):
                raise _Unavailable("child_history_bound_or_gap")
            events.append(event)
        after = await handle.describe(rpc_timeout=timedelta(seconds=2))
        if signature != _signature(after) or len(events) != before.history_length:
            raise _Unavailable("child_history_changed_or_incomplete")
        if (
            not events
            or not events[0].HasField(_START)
            or events[-1].WhichOneof("attributes") != _CLOSE[before.status]
            or any(e.WhichOneof("attributes") in set(_CLOSE.values()) for e in events[:-1])
            or any(e.HasField(_START) for e in events[1:])
            or events[0].event_time.ToDatetime(tzinfo=UTC) != before.start_time
            or events[-1].event_time.ToDatetime(tzinfo=UTC) != before.close_time
        ):
            raise _Unavailable("child_history_boundary_unavailable")
        start = events[0].workflow_execution_started_event_attributes
        if (
            (
                start.workflow_type.name,
                start.task_queue.name,
                start.parent_workflow_namespace,
                start.parent_workflow_execution.workflow_id,
                start.parent_workflow_execution.run_id,
                start.parent_initiated_event_id,
                start.continued_execution_run_id or None,
                start.first_execution_run_id,
            )
            != (
                APPROVAL_WORKFLOW_NAME,
                TASK_WORKFLOW_TASK_QUEUE,
                self.parent.namespace,
                child.parent_workflow_id,
                child.parent_run_id,
                child.initiated_event_id,
                child.previous_run_id,
                child.first_run_id,
            )
            or start.input.SerializeToString(deterministic=True) != child.input_bytes
            or (start.original_execution_run_id and start.original_execution_run_id != child.run_id)
        ):
            raise _Unavailable("child_original_link_unavailable")
        checksum, size = _hash(events)
        return before, events, checksum, size

    async def chain(self, child: _Child, terminal: HistoryEvent | None, depth: int) -> None:
        if self.authorizer is None:
            self.missing.add("child_authorization_unavailable")
            return
        while True:
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                self.missing.add("child_collection_timeout")
                return
            key = child.workflow_id, child.run_id
            if key in self.visited:
                self.missing.add("child_run_cycle_or_duplicate")
                return
            if len(self.visited) >= _MAX_RUNS:
                self.missing.add("child_run_bound")
                return
            if self.event_count >= self.max_events or self.byte_count >= self.max_bytes:
                self.missing.add("child_history_bound_or_gap")
                return
            self.visited.add(key)
            # Authorization is outside every source-error handler. Revocation
            # must prevent the result, never become an ordinary coverage gap.
            await self.authorizer(child.approval_id)
            self.authorized.add(child.approval_id)
            remaining = self.deadline - monotonic()
            if remaining <= 0:
                self.missing.add("child_collection_timeout")
                return
            try:
                async with asyncio.timeout(min(10, remaining)):
                    description, events, checksum, size = await self._fetch(child)
            except _Unavailable as error:
                self.missing.add(str(error))
                await self.authorizer(child.approval_id)
                return
            except (ValueError, TypeError, KeyError, RPCError, TimeoutError):
                self.missing.add("child_history_unavailable")
                await self.authorizer(child.approval_id)
                return
            await self.authorizer(child.approval_id)
            self.event_count += len(events)
            self.byte_count += size
            observation = observe_history_boundary(events, history_checksum=checksum)
            self.runs.append(
                NativeHistoryDescendantRun(
                    namespace=self.parent.namespace,
                    workflow_id=child.workflow_id,
                    run_id=child.run_id,
                    parent_workflow_id=child.parent_workflow_id,
                    parent_run_id=child.parent_run_id,
                    initiated_event_id=child.initiated_event_id,
                    previous_run_id=child.previous_run_id,
                    status=description.status.name.lower(),
                    observation=observation,
                )
            )
            await self.discover(child.workflow_id, child.run_id, events, depth=depth + 1)
            close = events[-1]
            field = close.WhichOneof("attributes")
            assert field is not None
            end = getattr(close, field)
            next_id = getattr(end, "new_execution_run_id", "")
            if field == _CONTINUED:
                if not 0 < len(next_id) <= 256:
                    self.missing.add("child_continuation_unavailable")
                    return
                child = replace(
                    child,
                    run_id=next_id,
                    previous_run_id=child.run_id,
                    input_bytes=end.input.SerializeToString(deterministic=True),
                )
                continue
            if next_id:
                # Retry/cron/reset are separate source relations. Never silently
                # treat a closed attempt as the whole execution chain.
                self.missing.add("child_non_can_continuation_unsupported")
            if terminal is not None:
                parent_field = terminal.WhichOneof("attributes")
                assert parent_field is not None
                parent_end = getattr(terminal, parent_field)
                expected_field = field.replace(
                    "workflow_execution_", "child_workflow_execution_", 1
                )
                if (
                    parent_field != expected_field
                    or parent_end.workflow_execution.run_id != child.run_id
                    or close.event_time.ToDatetime(tzinfo=UTC)
                    > terminal.event_time.ToDatetime(tzinfo=UTC)
                    or (
                        field == _CLOSE[WorkflowExecutionStatus.COMPLETED]
                        and parent_end.result != end.result
                    )
                ):
                    self.missing.add("child_terminal_result_unavailable")
            return


async def observe_history_descendants(
    client: Client,
    parent: EvaluationNativeTarget,
    events: Sequence[HistoryEvent],
    *,
    history_checksum: str,
    authorize_child: ChildHistoryAuthorizer | None = None,
    max_history_bytes: int = _MAX_BYTES,
    max_history_events: int = _MAX_EVENTS,
    max_collection_seconds: float = 30,
) -> NativeHistoryDescendantSources:
    """Read a bounded descendant graph, preserving observed violations and source gaps."""
    if (
        type(max_history_bytes) is not int
        or not 0 <= max_history_bytes <= _MAX_BYTES
        or type(max_history_events) is not int
        or not 0 <= max_history_events <= _MAX_EVENTS
        or type(max_collection_seconds) not in (int, float)
        or not isfinite(max_collection_seconds)
        or not 0 <= max_collection_seconds <= 30
    ):
        raise ValueError("Descendant source limits must be bounded remaining allowances")
    collection = _Collection(
        client,
        parent,
        authorize_child,
        max_history_bytes,
        max_history_events,
        max_collection_seconds,
    )
    if client.namespace != parent.namespace or _hash(events)[0] != history_checksum:
        collection.missing.add("parent_history_binding_unavailable")
    else:
        await collection.discover(parent.workflow_id, parent.run_id, events)
    if authorize_child is not None:
        for approval_id in sorted(collection.authorized, key=str):
            await authorize_child(approval_id)
    return NativeHistoryDescendantSources(
        parent_history_checksum=history_checksum,
        verifier_checksum=descendant_history_verifier_checksum(),
        expected_children_checksum=payload_checksum(collection.edges),
        expected_child_count=len(collection.edges),
        runs=tuple(collection.runs),
        unverified_codes=tuple(sorted(collection.missing)),
    )
