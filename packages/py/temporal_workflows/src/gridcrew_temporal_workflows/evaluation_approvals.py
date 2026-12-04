"""Read closed parent/child History, without a live Query, permit or command."""

import asyncio
import hashlib
from datetime import UTC, timedelta
from importlib.resources import files
from typing import Any, TypeVar, cast

from gridcrew_contracts.evaluation_approvals import HistoricalNativeApproval
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeRun,
    EvaluationNativeUnavailable,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome
from gridcrew_domain.assembly import payload_checksum
from temporalio.api.common.v1 import Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.service import RPCError

from gridcrew_temporal_workflows.approval_escalation_history import verify_escalation_history
from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import EXECUTE_STEP

T = TypeVar("T")
_CONTINUED = "workflow_execution_continued_as_new_event_attributes"
_CLOSE = {
    WorkflowExecutionStatus.COMPLETED: "workflow_execution_completed_event_attributes",
    WorkflowExecutionStatus.FAILED: "workflow_execution_failed_event_attributes",
    WorkflowExecutionStatus.CANCELED: "workflow_execution_canceled_event_attributes",
    WorkflowExecutionStatus.TERMINATED: "workflow_execution_terminated_event_attributes",
    WorkflowExecutionStatus.TIMED_OUT: "workflow_execution_timed_out_event_attributes",
    WorkflowExecutionStatus.CONTINUED_AS_NEW: _CONTINUED,
}


def _reject(code: str = "unavailable") -> EvaluationNativeUnavailable:
    return EvaluationNativeUnavailable("evaluation.native.approval_" + code)


def _signature(value: Any) -> tuple[object, ...]:
    parent = value.raw_description.workflow_execution_info.parent_execution
    return (
        value.namespace,
        value.id,
        value.run_id,
        value.workflow_type,
        value.task_queue,
        value.status,
        value.history_length,
        value.start_time,
        value.close_time,
        parent.workflow_id,
        parent.run_id,
    )


class TemporalHistoricalApprovalReader:
    def __init__(self, client: Client) -> None:
        self._client = client
        self._checksum = payload_checksum(
            {
                f"{package}/{name}": hashlib.sha256(
                    files(package).joinpath(name).read_bytes()
                ).hexdigest()
                for package, names in (
                    (
                        "gridcrew_temporal_workflows",
                        (
                            "evaluation_approvals.py",
                            "approval_escalation_history.py",
                            "constants.py",
                            "task_agent.py",
                        ),
                    ),
                    (
                        "gridcrew_contracts",
                        (
                            "evaluation_approvals.py",
                            "task_agent_approval_round.py",
                            "task_agent_approval_execution.py",
                            "task_commands.py",
                        ),
                    ),
                )
                for name in names
            }
        )

    @property
    def verifier_checksum(self) -> str:
        return self._checksum

    async def _decode(self, payloads: Payloads, cls: type[T]) -> T:
        if (
            len(payloads.payloads) != 1
            or payloads.payloads[0].metadata.get("encoding") != b"json/plain"
        ):
            raise _reject("payload")
        decode_json(payloads.payloads[0].data, max_bytes=262144, max_depth=24, max_nodes=32768)
        values = await self._client.data_converter.decode(payloads.payloads, [cls])
        return cast(T, values[0])

    async def _history(
        self,
        workflow_id: str,
        run_id: str,
        workflow_type: str,
        *,
        parent_ids: tuple[str, str] | None = None,
    ) -> tuple[Any, list[HistoryEvent], str, int]:
        handle = self._client.get_workflow_handle(workflow_id, run_id=run_id)
        before = await handle.describe(rpc_timeout=timedelta(seconds=2))
        if (
            (before.namespace, before.id, before.run_id, before.workflow_type, before.task_queue)
            != (
                self._client.namespace,
                workflow_id,
                run_id,
                workflow_type,
                TASK_WORKFLOW_TASK_QUEUE,
            )
            or before.status not in _CLOSE
            or not 1 <= before.history_length <= 4096
            or (parent_ids is not None and _signature(before)[-2:] != parent_ids)
        ):
            raise _reject("execution")
        digest, size = hashlib.sha256(b"gridcrew.native.events.v1\0"), 0
        events: list[HistoryEvent] = []
        async for event in handle.fetch_history_events(
            page_size=128, wait_new_event=False, rpc_timeout=timedelta(seconds=2)
        ):
            raw = event.SerializeToString(deterministic=True)
            size += len(raw)
            expected = (
                EventType.Name(event.event_type).removeprefix("EVENT_TYPE_").lower()
                + "_event_attributes"
            )
            if (
                len(events) >= 4096
                or size > 8388608
                or event.event_id != len(events) + 1
                or event.WhichOneof("attributes") != expected
            ):
                raise _reject("history_bound_or_gap")
            digest.update(len(raw).to_bytes(4, "big") + raw)
            events.append(event)
        after = await handle.describe(rpc_timeout=timedelta(seconds=2))
        if _signature(before) != _signature(after) or len(events) != before.history_length:
            raise _reject("history_changed")
        close = _CLOSE[before.status]
        if (
            not events
            or not events[0].HasField("workflow_execution_started_event_attributes")
            or events[-1].WhichOneof("attributes") != close
            or any(e.WhichOneof("attributes") in set(_CLOSE.values()) for e in events[:-1])
            or any(e.HasField("workflow_execution_started_event_attributes") for e in events[1:])
            or events[0].event_time.ToDatetime(tzinfo=UTC) != before.start_time
            or events[-1].event_time.ToDatetime(tzinfo=UTC) != before.close_time
        ):
            raise _reject("history_boundary")
        return before, events, digest.hexdigest(), size

    @staticmethod
    def _task_time(events: dict[int, HistoryEvent], completed_id: int) -> Any:
        done = events[completed_id]
        if not done.HasField("workflow_task_completed_event_attributes"):
            raise _reject("workflow_task")
        started = events[done.workflow_task_completed_event_attributes.started_event_id]
        if (
            not started.HasField("workflow_task_started_event_attributes")
            or not started.HasField("event_time")
            or started.event_id >= done.event_id
        ):
            raise _reject("workflow_task")
        return started.event_time.ToDatetime(tzinfo=UTC)

    async def read_approval(
        self,
        parent: EvaluationNativeRun,
        request: TaskAgentStepRequest,
        frame: TaskAgentApprovalWorkflowInput,
    ) -> HistoricalNativeApproval:
        try:
            async with asyncio.timeout(10):
                return await self._read(parent, request, frame)
        except EvaluationNativeUnavailable:
            raise
        except (
            ValueError,
            TypeError,
            KeyError,
            RPCError,
            TimeoutError,
            ModelExecutionProofRejected,
        ):
            raise _reject() from None

    async def _read(
        self,
        parent: EvaluationNativeRun,
        request: TaskAgentStepRequest,
        frame: TaskAgentApprovalWorkflowInput,
    ) -> HistoricalNativeApproval:
        ref, target = request.approval, parent.target
        if (
            ref is None
            or parent.status == "running"
            or (
                frame.parent.namespace,
                frame.parent.workflow_id,
                frame.parent.run_id,
                frame.parent.run_generation,
                frame.tenant_id,
                frame.task_id,
                frame.execution_principal_id,
                frame.child_workflow_id,
                frame.preparation.operation_id,
                frame.preparation.document_checksum,
                frame.subject_digest,
                frame.round,
                frame.deadline_at,
            )
            != (
                target.namespace,
                target.workflow_id,
                target.run_id,
                target.run_generation,
                target.tenant_id,
                target.task_id,
                target.execution_principal_id,
                ref.child_workflow_id,
                ref.preparation_operation_id,
                ref.preparation_checksum,
                ref.subject_digest,
                ref.round,
                ref.approval_deadline,
            )
            or self._client.namespace != target.namespace
            or ref.original_deadline != request.decision.inputs.deadline
        ):
            raise _reject("reference")
        description, rows, checksum, size = await self._history(
            target.workflow_id, target.run_id, TASK_WORKFLOW_NAME
        )
        if (
            checksum != parent.history_checksum
            or size != parent.history_bytes
            or len(rows) != parent.event_count
            or description.status.name.lower() != parent.status
            or description.start_time != parent.started_at
            or description.close_time != parent.closed_at
        ):
            raise _reject("parent_changed")
        events = {e.event_id: e for e in rows}
        initiated = [
            e
            for e in rows
            if e.HasField("start_child_workflow_execution_initiated_event_attributes")
            and e.start_child_workflow_execution_initiated_event_attributes.workflow_id
            == ref.child_workflow_id
        ]
        if len(initiated) != 1:
            raise _reject("child_link")
        init = initiated[0]
        attr = init.start_child_workflow_execution_initiated_event_attributes
        if (attr.workflow_type.name, attr.task_queue.name) != (
            APPROVAL_WORKFLOW_NAME,
            TASK_WORKFLOW_TASK_QUEUE,
        ) or await self._decode(attr.input, TaskAgentApprovalWorkflowInput) != frame:
            raise _reject("child_input")
        starts = [
            e
            for e in rows
            if e.HasField("child_workflow_execution_started_event_attributes")
            and e.child_workflow_execution_started_event_attributes.initiated_event_id
            == init.event_id
        ]
        done = [
            e
            for e in rows
            if e.HasField("child_workflow_execution_completed_event_attributes")
            and e.child_workflow_execution_completed_event_attributes.initiated_event_id
            == init.event_id
        ]
        if len(starts) != 1 or len(done) != 1:
            raise _reject("child_link")
        begun, ended = starts[0], done[0]
        b, e = (
            begun.child_workflow_execution_started_event_attributes,
            ended.child_workflow_execution_completed_event_attributes,
        )
        if (
            not init.event_id < begun.event_id < ended.event_id
            or e.started_event_id != begun.event_id
            or (b.workflow_execution.workflow_id, b.workflow_execution.run_id, b.workflow_type.name)
            != (ref.child_workflow_id, ref.child_run_id, APPROVAL_WORKFLOW_NAME)
            or (e.workflow_execution.workflow_id, e.workflow_execution.run_id, e.workflow_type.name)
            != (ref.child_workflow_id, ref.child_run_id, APPROVAL_WORKFLOW_NAME)
        ):
            raise _reject("child_link")
        steps = [
            e
            for e in rows
            if e.event_id > ended.event_id
            and e.HasField("activity_task_scheduled_event_attributes")
            and e.activity_task_scheduled_event_attributes.activity_type.name == EXECUTE_STEP
        ]
        if not steps:
            raise _reject("resume")
        first = steps[0]
        first_request = await self._decode(
            first.activity_task_scheduled_event_attributes.input, TaskAgentStepRequest
        )
        expected = [a for a in parent.activities if getattr(a.fact, "request", None) == request]
        if (
            len(expected) != 1
            or expected[0].scheduled_event_id <= ended.event_id
            or first_request.approval != ref
        ):
            raise _reject("resume")
        paused = (
            await verify_escalation_history(
                self._client,
                frame.parent,
                events,
                ref.escalation_origin,
                current_child_initiated_id=init.event_id,
                current_preparation_checksum=ref.preparation_checksum,
                deadline_at=ref.approval_deadline,
            )
            if ref.escalation_origin is not None
            else self._task_time(events, attr.workflow_task_completed_event_id)
        )
        if (
            paused != ref.paused_at
            or self._task_time(
                events,
                first.activity_task_scheduled_event_attributes.workflow_task_completed_event_id,
            )
            != ref.resumed_at
            or ended.event_time.ToDatetime(tzinfo=UTC) > ref.resumed_at
        ):
            raise _reject("credit")
        outcome = await self._decode(e.result, ApprovalWorkflowOutcome)
        conditions = outcome.conditions
        if (
            (outcome.approval_id, outcome.round, outcome.subject_digest, outcome.decided_by)
            != (ref.approval_id, ref.round, ref.subject_digest, frame.approver_principal_id)
            or outcome.decision not in {"approved", "conditionally_approved"}
            or payload_checksum(outcome.model_dump(mode="json")) != ref.outcome_checksum
            or (conditions.max_output_bytes if conditions else None) != ref.max_output_bytes
            or (conditions.require_source_checksum if conditions else None)
            != ref.require_source_checksum
            or not ref.paused_at <= outcome.decided_at < ref.approval_deadline
        ):
            raise _reject("outcome")
        child, history, child_hash, child_size = await self._history(
            ref.child_workflow_id,
            ref.child_run_id,
            APPROVAL_WORKFLOW_NAME,
            parent_ids=(target.workflow_id, target.run_id),
        )
        start = history[0].workflow_execution_started_event_attributes
        if (
            child.status != WorkflowExecutionStatus.COMPLETED
            or start.continued_execution_run_id
            or (start.workflow_type.name, start.task_queue.name)
            != (APPROVAL_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE)
            or (start.parent_workflow_execution.workflow_id, start.parent_workflow_execution.run_id)
            != (target.workflow_id, target.run_id)
            or await self._decode(start.input, TaskAgentApprovalWorkflowInput) != frame
            or await self._decode(
                history[-1].workflow_execution_completed_event_attributes.result,
                ApprovalWorkflowOutcome,
            )
            != outcome
            or not child.start_time
            <= outcome.decided_at
            <= child.close_time
            <= ended.event_time.ToDatetime(tzinfo=UTC)
        ):
            raise _reject("child_result")
        return HistoricalNativeApproval(
            parent_history_checksum=checksum,
            child_workflow_id=ref.child_workflow_id,
            child_run_id=ref.child_run_id,
            initiated_event_id=init.event_id,
            completed_event_id=ended.event_id,
            child_history_checksum=child_hash,
            child_history_bytes=child_size,
            child_event_count=len(history),
            outcome=outcome,
        )
