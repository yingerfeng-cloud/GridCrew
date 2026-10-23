"""Bounded read-only History collection. No Query, command, model/tool call or scoring."""

import asyncio
import hashlib
import re
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from math import isfinite
from typing import TypeVar, cast
from uuid import UUID

from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeActivity,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
    NativeActivityFact,
    NativeActivityState,
    NativeCheckpointFact,
    NativeCognitionFact,
    NativeCompensationFact,
    NativeCompensationPendingFact,
    NativeDeliveryFact,
    NativeDeliveryReference,
    NativePlanFact,
    NativePreparationFact,
    NativePublicationPreviewFact,
    NativeRecordResultFact,
    NativeRestoreFact,
    NativeResumeFact,
    NativeRunRegistrationFact,
    NativeRunStatus,
    NativeStepFact,
    NativeWorkerBuildObservation,
)
from gridcrew_contracts.execution import (
    CompensateTaskResult,
    InspectTaskArtifactResult,
    MarkTaskCompensationPendingInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
    TaskWorkflowResult,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalPreviewReference
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_contracts.task_publication_previews import TaskPublicationPreviewRequest
from temporalio.api.common.v1 import Payloads
from temporalio.api.enums.v1 import EventType
from temporalio.api.failure.v1 import Failure
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import (
    Client,
    WorkflowExecutionDescription,
    WorkflowExecutionStatus,
    WorkflowHistory,
)
from temporalio.service import RPCError

from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_COMPENSATE_ACTIVITY_NAME,
    TASK_COMPENSATION_PENDING_ACTIVITY_NAME,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_REGISTER_RUN_ACTIVITY_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.evaluation_history_boundary import observe_history_boundary
from gridcrew_temporal_workflows.evaluation_history_descendants import observe_history_descendants
from gridcrew_temporal_workflows.evaluation_history_members import observe_history_members
from gridcrew_temporal_workflows.evaluation_revisions import EvaluationInputHistory
from gridcrew_temporal_workflows.evaluation_timings import extract_native_timings
from gridcrew_temporal_workflows.history import verify_worker_build_history
from gridcrew_temporal_workflows.model_execution import COGNITIVE_ACTIVITY_NAME
from gridcrew_temporal_workflows.task_agent import (
    CHECKPOINT,
    COMPENSATE,
    COMPENSATION_PENDING,
    DELIVER,
    EXECUTE_STEP,
    LOAD_PLAN,
    PUBLICATION_PREVIEW,
    RECORD_RESULT,
    RESTORE,
    RESUME_INPUT,
)

T = TypeVar("T")
_CLOSE: dict[WorkflowExecutionStatus, tuple[NativeRunStatus, str | None]] = {
    WorkflowExecutionStatus.COMPLETED: (
        "completed",
        "workflow_execution_completed_event_attributes",
    ),
    WorkflowExecutionStatus.FAILED: ("failed", "workflow_execution_failed_event_attributes"),
    WorkflowExecutionStatus.CANCELED: ("canceled", "workflow_execution_canceled_event_attributes"),
    WorkflowExecutionStatus.TERMINATED: (
        "terminated",
        "workflow_execution_terminated_event_attributes",
    ),
    WorkflowExecutionStatus.TIMED_OUT: (
        "timed_out",
        "workflow_execution_timed_out_event_attributes",
    ),
    WorkflowExecutionStatus.CONTINUED_AS_NEW: (
        "continued_as_new",
        "workflow_execution_continued_as_new_event_attributes",
    ),
}


def _hash(payloads: Payloads) -> str:
    return hashlib.sha256(payloads.SerializeToString(deterministic=True)).hexdigest()


def _control_owner(request: TaskWorkflowInput, target: EvaluationNativeTarget) -> None:
    if (request.tenant_id, request.task_id, request.run_generation, request.parent_run_id) != (
        target.tenant_id,
        target.task_id,
        target.run_generation,
        target.parent_run_id,
    ):
        raise EvaluationNativeUnavailable("evaluation.native.control_request_mismatch")


def _null_return(payloads: Payloads) -> bool:
    """Recognize only empty/strict null returns; never expose an unexpected value."""
    if not payloads.payloads:
        return True
    if len(payloads.payloads) != 1:
        return False
    payload = payloads.payloads[0]
    if set(payload.metadata) != {"encoding"}:
        return False
    if payload.metadata["encoding"] == b"binary/null":
        return payload.data == b""
    if payload.metadata["encoding"] != b"json/plain":
        return False
    try:
        return decode_json(payload.data, max_bytes=262144, max_depth=24, max_nodes=32768) is None
    except (ValueError, RecursionError):
        return False


def _failure(failure: Failure) -> str:
    # Never expose failure messages, stack traces, details, causes or unknown type text.
    for _ in range(8):
        name = failure.application_failure_info.type
        if re.fullmatch(r"GridCrew[A-Za-z0-9]{1,96}", name):
            return "native." + name.lower()
        if not failure.HasField("cause"):
            break
        failure = failure.cause
    return "native.failure"


def _delivery(result: InspectTaskArtifactResult | TaskWorkflowResult) -> NativeDeliveryReference:
    return NativeDeliveryReference(
        source_checksum=result.source_checksum,
        output_artifact_id=result.output_artifact_id,
        output_artifact_version=result.output_artifact_version,
        output_checksum=result.output_checksum,
        evidence_id=result.evidence_id,
        byte_count=result.byte_count,
    )


def _description(
    value: WorkflowExecutionDescription, target: EvaluationNativeTarget
) -> tuple[object, ...]:
    if (value.namespace, value.id, value.run_id, value.workflow_type, value.task_queue) != (
        target.namespace,
        target.workflow_id,
        target.run_id,
        TASK_WORKFLOW_NAME,
        TASK_WORKFLOW_TASK_QUEUE,
    ) or not 1 <= value.history_length <= 4096:
        raise EvaluationNativeUnavailable("evaluation.native.execution_mismatch")
    return (
        value.status,
        value.history_length,
        value.start_time,
        value.close_time,
        value.raw_description.workflow_execution_info.most_recent_worker_version_stamp.build_id,
    )


class TemporalEvaluationHistoryReader:
    def __init__(self, client: Client) -> None:
        self._client = client

    async def _decode(self, payloads: Payloads, cls: type[T]) -> T:
        if len(payloads.payloads) != 1:
            raise EvaluationNativeUnavailable("evaluation.native.payload_count")
        payload = payloads.payloads[0]
        if payload.metadata.get("encoding") != b"json/plain":
            raise EvaluationNativeUnavailable("evaluation.native.payload_encoding")
        decode_json(payload.data, max_bytes=262144, max_depth=24, max_nodes=32768)
        values = await self._client.data_converter.decode(payloads.payloads, [cls])
        return cast(T, values[0])

    async def read_members(
        self,
        target: EvaluationNativeTarget,
        *,
        expected_history_checksum: str,
        workflow_type: str = TASK_WORKFLOW_NAME,
    ) -> NativeHistoryMemberInventory:
        """Read the complete original again for field-level source claims.

        The caller owns current Task/approval read fences and compares this
        result to the already collected case. This reader never writes an
        archive or embeds its large private inventory into a public view.
        """
        target = EvaluationNativeTarget.model_validate(target.model_dump())
        if (
            self._client.namespace != target.namespace
            or workflow_type not in {TASK_WORKFLOW_NAME, APPROVAL_WORKFLOW_NAME}
            or re.fullmatch(r"[0-9a-f]{64}", expected_history_checksum) is None
        ):
            raise EvaluationNativeUnavailable("evaluation.native.member_target_mismatch")

        def signature(value: WorkflowExecutionDescription) -> tuple[object, ...]:
            if (
                (value.namespace, value.id, value.run_id, value.workflow_type, value.task_queue)
                != (
                    target.namespace,
                    target.workflow_id,
                    target.run_id,
                    workflow_type,
                    TASK_WORKFLOW_TASK_QUEUE,
                )
                or not 1 <= value.history_length <= 4096
                or value.status not in _CLOSE
                or value.start_time is None
                or value.start_time.tzinfo is None
                or value.close_time is None
                or value.close_time.tzinfo is None
                or value.close_time < value.start_time
            ):
                raise EvaluationNativeUnavailable("evaluation.native.member_execution_mismatch")
            return (value.status, value.history_length, value.start_time, value.close_time)

        try:
            async with asyncio.timeout(10):
                handle = self._client.get_workflow_handle(target.workflow_id, run_id=target.run_id)
                description = await handle.describe(rpc_timeout=timedelta(seconds=2))
                before = signature(description)
                events: list[HistoryEvent] = []
                digest, size = hashlib.sha256(b"gridcrew.native.events.v1\0"), 0
                async for event in handle.fetch_history_events(
                    page_size=128, wait_new_event=False, rpc_timeout=timedelta(seconds=2)
                ):
                    raw = event.SerializeToString(deterministic=True)
                    size += len(raw)
                    if len(events) >= 4096 or size > 8388608 or event.event_id != len(events) + 1:
                        raise EvaluationNativeUnavailable("evaluation.native.member_history_bound")
                    digest.update(len(raw).to_bytes(4, "big") + raw)
                    events.append(event)
                after = signature(await handle.describe(rpc_timeout=timedelta(seconds=2)))
                if (
                    before != after
                    or len(events) != before[1]
                    or digest.hexdigest() != expected_history_checksum
                ):
                    raise EvaluationNativeUnavailable("evaluation.native.member_history_changed")
                assert description.status is not None  # Validated by signature before I/O.
                close_field = _CLOSE[description.status][1]
                closes = {field for _, field in _CLOSE.values()}
                if (
                    not events[0].HasField("workflow_execution_started_event_attributes")
                    or events[-1].WhichOneof("attributes") != close_field
                    or any(e.WhichOneof("attributes") in closes for e in events[:-1])
                    or any(
                        e.HasField("workflow_execution_started_event_attributes")
                        for e in events[1:]
                    )
                    or events[0].event_time.ToDatetime(tzinfo=UTC) != description.start_time
                    or events[-1].event_time.ToDatetime(tzinfo=UTC) != description.close_time
                ):
                    raise EvaluationNativeUnavailable("evaluation.native.member_execution_boundary")
                return observe_history_members(
                    events, target=target, history_checksum=expected_history_checksum
                )
        except EvaluationNativeUnavailable:
            raise
        except (ValueError, TypeError, RPCError, TimeoutError):
            raise EvaluationNativeUnavailable(
                "evaluation.native.member_source_unavailable"
            ) from None

    async def read_run(
        self,
        target: EvaluationNativeTarget,
        *,
        authorize_child: Callable[[UUID], Awaitable[None]] | None = None,
        max_history_bytes: int = 8388608,
        max_history_events: int = 8192,
        max_descendant_seconds: float = 30,
    ) -> EvaluationNativeRun:
        target = EvaluationNativeTarget.model_validate(target.model_dump())
        if (
            type(max_history_bytes) is not int
            or not 0 <= max_history_bytes <= 8388608
            or type(max_history_events) is not int
            or not 0 <= max_history_events <= 8192
            or type(max_descendant_seconds) not in (int, float)
            or not isfinite(max_descendant_seconds)
            or not 0 <= max_descendant_seconds <= 30
        ):
            raise EvaluationNativeUnavailable("evaluation.native.case_history_bound")
        if self._client.namespace != target.namespace:
            raise EvaluationNativeUnavailable("evaluation.native.namespace_mismatch")
        try:
            async with asyncio.timeout(10):
                handle = self._client.get_workflow_handle(target.workflow_id, run_id=target.run_id)
                before = await handle.describe(rpc_timeout=timedelta(seconds=2))
                signature = _description(before, target)
                events: list[HistoryEvent] = []
                digest, size = hashlib.sha256(b"gridcrew.native.events.v1\0"), 0
                async for event in handle.fetch_history_events(
                    page_size=128, wait_new_event=False, rpc_timeout=timedelta(seconds=2)
                ):
                    raw = event.SerializeToString(deterministic=True)
                    size += len(raw)
                    if (
                        len(events) >= min(4096, max_history_events)
                        or size > max_history_bytes
                        or event.event_id != len(events) + 1
                    ):
                        raise EvaluationNativeUnavailable("evaluation.native.history_bound_or_gap")
                    expected_field = (
                        EventType.Name(event.event_type).removeprefix("EVENT_TYPE_").lower()
                        + "_event_attributes"
                    )
                    if event.WhichOneof("attributes") != expected_field:
                        raise EvaluationNativeUnavailable("evaluation.native.event_type_mismatch")
                    digest.update(len(raw).to_bytes(4, "big") + raw)
                    events.append(event)
                after = await handle.describe(rpc_timeout=timedelta(seconds=2))
                if signature != _description(after, target) or len(events) != after.history_length:
                    raise EvaluationNativeUnavailable(
                        "evaluation.native.history_changed_or_incomplete"
                    )
                checksum = digest.hexdigest()
                # Observe raw protobuf before projecting away failure/details or
                # open summary dictionaries. Neither observation grants a score.
                boundary = observe_history_boundary(events, history_checksum=checksum)
                result = await self._extract(target, after, events, size, checksum)

        except EvaluationNativeUnavailable:
            raise
        except (ValueError, TypeError, RPCError, TimeoutError):
            raise EvaluationNativeUnavailable() from None
        # Authorization callbacks stay outside source-error handling. A denied
        # or unavailable current permission must prevent returning child data.
        descendants = await observe_history_descendants(
            self._client,
            target,
            events,
            history_checksum=checksum,
            authorize_child=authorize_child,
            max_history_bytes=max_history_bytes - size,
            max_history_events=max_history_events - len(events),
            max_collection_seconds=max_descendant_seconds,
        )
        if descendants.expected_child_count:
            try:
                final = await handle.describe(rpc_timeout=timedelta(seconds=2))
                if signature != _description(final, target):
                    raise EvaluationNativeUnavailable(
                        "evaluation.native.parent_changed_during_child_reads"
                    )
            except (RPCError, TimeoutError):
                raise EvaluationNativeUnavailable() from None
        return EvaluationNativeRun.model_validate(
            {
                **result.model_dump(),
                "history_boundary": boundary,
                "descendant_histories": descendants,
            }
        )

    def _inputs(self, target: EvaluationNativeTarget, inputs: ModelCallInputs) -> None:
        c = inputs.context
        if (
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            c.actor_principal_id,
            c.owner_id,
            c.owner_type,
            c.run_generation,
            c.input_digest,
            c.input_revision,
            c.release.checksum,
        ) != (
            target.tenant_id,
            target.organization_id,
            target.workspace_id,
            target.execution_principal_id,
            target.task_id,
            "task",
            target.run_generation,
            target.input_digest,
            target.input_revision,
            target.release_checksum,
        ):
            raise EvaluationNativeUnavailable("evaluation.native.model_input_mismatch")

    async def _fact(
        self, name: str, inputs: Payloads, result: Payloads | None, target: EvaluationNativeTarget
    ) -> NativeActivityFact | None:
        if name in {COMPENSATE, TASK_COMPENSATE_ACTIVITY_NAME}:
            cleanup = await self._decode(inputs, TaskWorkflowInput)
            _control_owner(cleanup, target)
            completion = (
                await self._decode(result, CompensateTaskResult) if result is not None else None
            )
            if completion is not None and completion.task_id != target.task_id:
                raise EvaluationNativeUnavailable("evaluation.native.control_result_mismatch")
            return NativeCompensationFact(request=cleanup, result=completion)
        if name in {COMPENSATION_PENDING, TASK_COMPENSATION_PENDING_ACTIVITY_NAME}:
            pending = await self._decode(inputs, MarkTaskCompensationPendingInput)
            _control_owner(pending.request, target)
            return NativeCompensationPendingFact(
                request=pending, result_is_none=_null_return(result) if result is not None else None
            )
        if name == TASK_REGISTER_RUN_ACTIVITY_NAME:
            registration = await self._decode(inputs, TaskWorkflowInput)
            if (
                registration.tenant_id,
                registration.task_id,
                registration.run_generation,
                registration.parent_run_id,
            ) != (target.tenant_id, target.task_id, target.run_generation, target.parent_run_id):
                raise EvaluationNativeUnavailable("evaluation.native.run_registration_mismatch")
            return NativeRunRegistrationFact(
                request=registration,
                result_is_none=_null_return(result) if result is not None else None,
            )
        if name in {TASK_PREPARE_ACTIVITY_NAME, RESTORE, RECORD_RESULT}:
            value = (
                await self._decode(result, PrepareTaskActivityResult)
                if result is not None
                else None
            )
            if value is not None:
                if (value.task_id, value.input_digest, value.employee_release_checksum) != (
                    target.task_id,
                    target.input_digest,
                    target.release_checksum,
                ):
                    raise EvaluationNativeUnavailable("evaluation.native.preparation_mismatch")
                if value.agent is not None:
                    self._inputs(target, value.agent.inputs)
            if name == RECORD_RESULT:
                recorded = await self._decode(inputs, RecordTaskResultInput)
                if (
                    recorded.request.tenant_id,
                    recorded.request.task_id,
                    recorded.request.run_generation,
                    recorded.result.task_id,
                ) != (
                    target.tenant_id,
                    target.task_id,
                    target.run_generation,
                    target.task_id,
                ):
                    raise EvaluationNativeUnavailable("evaluation.native.record_result_mismatch")
                return NativeRecordResultFact(request=recorded, result=value)
            if name == RESTORE:
                return NativeRestoreFact(
                    request=await self._decode(inputs, TaskWorkflowInput), result=value
                )
            prepared = await self._decode(inputs, TaskWorkflowInput)
            if (
                prepared.tenant_id,
                prepared.task_id,
                prepared.run_generation,
                prepared.parent_run_id,
            ) != (
                target.tenant_id,
                target.task_id,
                target.run_generation,
                target.parent_run_id,
            ):
                raise EvaluationNativeUnavailable("evaluation.native.preparation_input_mismatch")
            return NativePreparationFact(request=prepared, result=value)
        if name == RESUME_INPUT:
            frame = await self._decode(inputs, TaskAgentResumeRequest)
            self._inputs(target, frame.previous.inputs)
            return NativeResumeFact(
                request=frame,
                result=await self._decode(result, TaskAgentBootstrap)
                if result is not None
                else None,
            )
        if name == CHECKPOINT:
            checkpoint = await self._decode(inputs, TaskAgentCheckpointRequest)
            self._inputs(target, checkpoint.bootstrap.inputs)
            return NativeCheckpointFact(
                request=checkpoint,
                result=await self._decode(result, TaskAgentContinuation)
                if result is not None
                else None,
            )
        if name == COGNITIVE_ACTIVITY_NAME:
            raw = await self._decode(inputs, dict)
            cognitive_request = (
                ModelCallRequest.model_validate(raw)
                if {"call_key", "request_hash", "budget_reservation_id"}.intersection(raw)
                else ModelCallInputs.model_validate(raw)
            )
            model = ModelCallInputs.model_validate(
                cognitive_request.model_dump(
                    exclude={"call_key", "request_hash", "budget_reservation_id"}
                )
            )
            self._inputs(target, model)
            return NativeCognitionFact(
                inputs=model,
                request=cognitive_request,
                result=await self._decode(result, CognitiveStepResult)
                if result is not None
                else None,
            )
        if name == PUBLICATION_PREVIEW:
            preview = await self._decode(inputs, TaskPublicationPreviewRequest)
            original = preview.opening.decision
            self._inputs(target, original.inputs)
            if (original.tenant_id, original.task_id) != (target.tenant_id, target.task_id):
                raise EvaluationNativeUnavailable("evaluation.native.preview_mismatch")
            return NativePublicationPreviewFact(
                request=preview,
                result=await self._decode(result, TaskAgentApprovalPreviewReference)
                if result is not None
                else None,
            )
        if name in {LOAD_PLAN, EXECUTE_STEP, DELIVER}:
            request: TaskAgentDecisionRequest | TaskAgentStepRequest | TaskAgentDeliveryRequest
            if name == LOAD_PLAN:
                request = await self._decode(inputs, TaskAgentDecisionRequest)
            elif name == EXECUTE_STEP:
                request = await self._decode(inputs, TaskAgentStepRequest)
            else:
                request = await self._decode(inputs, TaskAgentDeliveryRequest)
            original = (
                request if isinstance(request, TaskAgentDecisionRequest) else request.decision
            )
            self._inputs(target, original.inputs)
            if (original.tenant_id, original.task_id) != (target.tenant_id, target.task_id):
                raise EvaluationNativeUnavailable("evaluation.native.decision_mismatch")
            if isinstance(request, TaskAgentDecisionRequest):
                return NativePlanFact(
                    request=request,
                    result=await self._decode(result, TaskAgentPlan)
                    if result is not None
                    else None,
                )
            if isinstance(request, TaskAgentStepRequest):
                return NativeStepFact(
                    request=request,
                    result=await self._decode(result, TaskAgentReceipt)
                    if result is not None
                    else None,
                )
            delivered = (
                await self._decode(result, InspectTaskArtifactResult)
                if result is not None
                else None
            )
            if delivered is not None and delivered.task_id != target.task_id:
                raise EvaluationNativeUnavailable("evaluation.native.delivery_mismatch")
            return NativeDeliveryFact(
                request=request,
                result=_delivery(delivered) if delivered is not None else None,
                original_result=delivered,
            )
        return None

    async def _extract(
        self,
        target: EvaluationNativeTarget,
        description: WorkflowExecutionDescription,
        events: list[HistoryEvent],
        size: int,
        checksum: str,
    ) -> EvaluationNativeRun:
        if not events or not events[0].HasField("workflow_execution_started_event_attributes"):
            raise EvaluationNativeUnavailable("evaluation.native.start_missing")
        start = events[0].workflow_execution_started_event_attributes
        request = await self._decode(start.input, TaskWorkflowInput)
        continuation = request.continuation or request.agent_continuation
        if (
            (
                request.tenant_id,
                request.task_id,
                start.workflow_type.name,
                start.task_queue.name,
                start.continued_execution_run_id or None,
            )
            != (
                target.tenant_id,
                target.task_id,
                TASK_WORKFLOW_NAME,
                TASK_WORKFLOW_TASK_QUEUE,
                target.parent_run_id,
            )
            or (continuation is None) != (target.run_generation == 1)
            or (
                continuation is not None
                and (
                    continuation.run_generation,
                    continuation.parent_run_id,
                    continuation.input_digest,
                )
                != (target.run_generation, target.parent_run_id, target.input_digest)
            )
            or (
                request.agent_continuation is not None
                and request.agent_continuation.input_revision != target.input_revision
            )
        ):
            raise EvaluationNativeUnavailable("evaluation.native.original_input_mismatch")
        if description.status is None:
            raise EvaluationNativeUnavailable("evaluation.native.status_unknown")
        status, close_field = _CLOSE.get(description.status, ("running", None))
        if description.status != WorkflowExecutionStatus.RUNNING and close_field is None:
            raise EvaluationNativeUnavailable("evaluation.native.status_unknown")
        if close_field is not None and events[-1].WhichOneof("attributes") != close_field:
            raise EvaluationNativeUnavailable("evaluation.native.close_missing")
        closes = {field for _, field in _CLOSE.values()}
        if (
            any(event.WhichOneof("attributes") in closes for event in events[:-1])
            or (close_field is None and events[-1].WhichOneof("attributes") in closes)
            or any(
                event.HasField("workflow_execution_started_event_attributes")
                for event in events[1:]
            )
        ):
            raise EvaluationNativeUnavailable("evaluation.native.history_execution_boundary")
        if events[0].event_time.ToDatetime(tzinfo=UTC) != description.start_time or (
            close_field is not None
            and events[-1].event_time.ToDatetime(tzinfo=UTC) != description.close_time
        ):
            raise EvaluationNativeUnavailable("evaluation.native.time_mismatch")
        scheduled: dict[int, HistoryEvent] = {}
        finished: dict[int, tuple[NativeActivityState, Payloads | None, str | None]] = {}
        attempts: dict[int, int] = {}
        starts: dict[int, int] = {}
        terminal_starts: dict[int, int] = {}
        completed_events: dict[int, int] = {}
        build_observations = await verify_worker_build_history(
            WorkflowHistory(target.workflow_id, events),
            workflow_id=target.workflow_id,
            run_id=target.run_id,
            tenant_id=target.tenant_id,
            task_id=target.task_id,
        )
        cancel_requested = False
        for event in events:
            if event.HasField("workflow_execution_cancel_requested_event_attributes"):
                cancel_requested = True
            if event.HasField("activity_task_scheduled_event_attributes"):
                if len(scheduled) >= 256:
                    raise EvaluationNativeUnavailable("evaluation.native.activity_limit")
                scheduled[event.event_id] = event
            if event.HasField("activity_task_started_event_attributes"):
                started = event.activity_task_started_event_attributes
                if (
                    started.scheduled_event_id not in scheduled
                    or started.scheduled_event_id in attempts
                    or started.attempt < 1
                ):
                    raise EvaluationNativeUnavailable("evaluation.native.start_link_mismatch")
                attempts[started.scheduled_event_id] = started.attempt
                starts[started.scheduled_event_id] = event.event_id
            terminals: tuple[tuple[str, NativeActivityState], ...] = (
                ("activity_task_completed_event_attributes", "completed"),
                ("activity_task_failed_event_attributes", "failed"),
                ("activity_task_canceled_event_attributes", "canceled"),
                ("activity_task_timed_out_event_attributes", "timed_out"),
            )
            for field, state in terminals:
                if event.WhichOneof("attributes") == field:
                    attr = getattr(event, field)
                    key = attr.scheduled_event_id
                    if (
                        key not in scheduled
                        or key in finished
                        or (
                            attr.started_event_id != starts.get(key, 0)
                            and not (
                                state in {"canceled", "timed_out"}
                                and attr.started_event_id in {0, -1}
                            )
                        )
                        or (state == "completed" and key not in starts)
                    ):
                        raise EvaluationNativeUnavailable(
                            "evaluation.native.terminal_link_mismatch"
                        )
                    finished[key] = (
                        state,
                        attr.result if state == "completed" else None,
                        _failure(attr.failure) if state in {"failed", "timed_out"} else None,
                    )
                    terminal_starts[key] = attr.started_event_id
                    if state == "completed":
                        completed_events[key] = event.event_id
        activities = []
        inputs_history = EvaluationInputHistory(target, request)
        for key, event in scheduled.items():
            attr = event.activity_task_scheduled_event_attributes
            state, result, failure_code = finished.get(key, ("pending", None, None))
            fact = await self._fact(
                attr.activity_type.name, attr.input, result, inputs_history.target
            )
            inputs_history.check(fact, key, completed_events.get(key))
            activities.append(
                EvaluationNativeActivity(
                    scheduled_event_id=key,
                    activity_id=attr.activity_id,
                    activity_type=attr.activity_type.name,
                    task_queue=attr.task_queue.name,
                    input_checksum=_hash(attr.input),
                    result_checksum=_hash(result) if result is not None else None,
                    last_started_attempt=attempts.get(key),
                    terminal_started_event_id=terminal_starts.get(key),
                    state=state,
                    failure_code=failure_code,
                    fact=fact,
                )
            )
        carried = (
            await self._decode(
                events[-1].workflow_execution_continued_as_new_event_attributes.input,
                TaskWorkflowInput,
            )
            if status == "continued_as_new"
            else None
        )
        if carried is not None and (
            carried.agent_continuation != inputs_history.checkpoint
            or (
                carried.agent_continuation is not None
                and carried.model_copy(
                    update={"projection_sequence": None, "agent_continuation": None}
                )
                != request.model_copy(
                    update={"projection_sequence": None, "agent_continuation": None}
                )
            )
        ):
            raise EvaluationNativeUnavailable("evaluation.native.carried_checkpoint_mismatch")
        completed = (
            events[-1].workflow_execution_completed_event_attributes
            if status == "completed"
            else None
        )
        result_ref = None
        workflow_result = None
        if completed is not None:
            workflow_result = await self._decode(completed.result, TaskWorkflowResult)
            if (
                workflow_result.tenant_id,
                workflow_result.task_id,
                workflow_result.workflow_id,
                workflow_result.run_id,
            ) != (
                target.tenant_id,
                target.task_id,
                target.workflow_id,
                target.run_id,
            ):
                raise EvaluationNativeUnavailable("evaluation.native.result_mismatch")
            result_ref = _delivery(workflow_result)
        return EvaluationNativeRun(
            target=target,
            status=status,
            started_at=description.start_time,
            closed_at=description.close_time,
            observed_at=datetime.now(UTC),
            next_run_id=events[
                -1
            ].workflow_execution_continued_as_new_event_attributes.new_execution_run_id
            if status == "continued_as_new"
            else None,
            first_run_id=start.first_execution_run_id or None,
            started_input_checksum=_hash(start.input),
            original_start_input=request,
            original_continued_input=carried,
            started_agent_continuation=request.agent_continuation,
            continued_agent_continuation=carried.agent_continuation
            if carried is not None
            else None,
            continued_input_checksum=_hash(
                events[-1].workflow_execution_continued_as_new_event_attributes.input
            )
            if status == "continued_as_new"
            else None,
            memo_checksum=hashlib.sha256(
                start.memo.SerializeToString(deterministic=True)
            ).hexdigest(),
            event_count=len(events),
            history_bytes=size,
            history_checksum=checksum,
            timing=await extract_native_timings(
                target,
                events,
                tuple(activities),
                checksum,
                closed=close_field is not None,
                decode=self._decode,
            ),
            worker_build_ids=tuple(sorted({b.build_id for b in build_observations})),
            worker_build_observations=tuple(
                NativeWorkerBuildObservation(
                    event_id=b.event_id,
                    build_id=b.build_id,
                    observed_at=b.observed_at,
                )
                for b in build_observations
            ),
            cancel_requested=cancel_requested,
            activities=tuple(activities),
            result=result_ref,
            original_result=workflow_result,
            failure_code=_failure(events[-1].workflow_execution_failed_event_attributes.failure)
            if status == "failed"
            else None,
        )
