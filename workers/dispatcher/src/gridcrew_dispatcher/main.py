"""Independent authorized Temporal dispatch and close reconciliation process."""

from __future__ import annotations

import asyncio
import socket
from collections.abc import Awaitable, Callable
from datetime import timedelta
from importlib.resources import files
from uuid import uuid4

from gridcrew_application import (
    AuthorizationService,
    InvalidMutation,
    OpenWorkflowExecution,
    StartDispatch,
    TemporalCommandDispatchService,
    TemporalDispatchService,
    UpdateDeliveryResult,
    UpdateDispatch,
    WorkerBuildObservation,
    WorkflowCloseReceipt,
    WorkflowHistoryUnavailable,
    WorkflowStartReceipt,
)
from gridcrew_application.dispatch import EVALUATION_DISPATCH_POLICY, DispatchRunResult
from gridcrew_application.employee_publication_dispatch import EmployeePublicationDispatchService
from gridcrew_application.evaluation_privacy_operations import installed_m1_capture
from gridcrew_application.evaluation_workflow import EvaluationWorkflowDispatchService
from gridcrew_config import Settings, load_settings
from gridcrew_contracts import (
    ApprovalCommandMessage,
    CommandProcessingResult,
    CompensateTaskResult,
    CompleteTaskRecoveryCommandInput,
    InputCommandMessage,
    TaskLifecycleCommandMessage,
    TaskWorkflowInput,
)
from gridcrew_observability import configure_observability, get_logger
from gridcrew_observability.process import run_until_signal
from gridcrew_observability.runtime import ObservabilityRuntime
from gridcrew_observability.tracing import transport_span
from gridcrew_persistence import (
    SqlAuthorizationReader,
    SqlScheduleControlStore,
    SqlScheduleStore,
    SqlSecurityAuditWriter,
    SqlTaskCommandStore,
    SqlTaskLifecycleStore,
    SqlTaskStore,
    SqlTemporalDispatchStore,
    create_database_engine,
)
from gridcrew_persistence.employee_publication_dispatch import SqlPublicationWorkflowIntents
from gridcrew_persistence.evaluation_dispatch_scope import DispatchScope, EvaluationDispatchScope
from gridcrew_persistence.evaluation_workflow import SqlEvaluationWorkflowIntents
from gridcrew_persistence.formal_schedule_controls import compose_schedule_controls
from gridcrew_persistence.observation import SqlExecutionObservationReader
from gridcrew_persistence.sandbox_dispatch_scope import SandboxDispatchScope
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_COMPENSATE_ACTIVITY_NAME,
    TASK_RECOVERY_COMPLETE_ACTIVITY_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
)
from gridcrew_temporal_workflows.history import (
    ContinuationObservationPending,
    verify_continuation_histories,
    verify_worker_build_history,
)
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.task_agent import COMPENSATE as AGENT_COMPENSATE_ACTIVITY
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from opentelemetry import trace
from opentelemetry.trace import Tracer
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker
from temporalio.api.enums.v1 import EventType
from temporalio.client import Client, WorkflowUpdateRPCTimeoutOrCancelledError
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.exceptions import WorkflowAlreadyStartedError
from temporalio.service import RPCError, RPCStatusCode

from gridcrew_dispatcher.employee_publication import TemporalPublicationWorkflowClient
from gridcrew_dispatcher.evaluation import TemporalEvaluationWorkflowClient
from gridcrew_dispatcher.factory import (
    evaluation_workflow_authority,
    publication_composition,
    task_start_qualification,
)
from gridcrew_dispatcher.observation import ExecutionMetrics, ExecutionObserver, observe_execution
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_dispatcher.schedule_dispatch import (
    ScheduleCreateDispatchService,
    ScheduleStateDispatchService,
)

logger = get_logger(__name__)


class TemporalTaskClient:
    def __init__(self, client: Client, *, tracer: Tracer | None = None) -> None:
        self._client = client
        self._tracer = tracer or trace.get_tracer("gridcrew.dispatcher")

    async def observe_worker_builds(
        self, execution: OpenWorkflowExecution
    ) -> tuple[WorkerBuildObservation, ...]:
        if execution.namespace != self._client.namespace:
            raise ValueError("Worker build observation has another namespace")
        handle = self._client.get_workflow_handle(execution.workflow_id, run_id=execution.run_id)
        try:
            # Describe first: the locked time-skipping service returns INVALID_ARGUMENT
            # for another test server's missing history, but NOT_FOUND for Describe.
            description = await handle.describe(rpc_timeout=timedelta(seconds=10))
            memo = await description.memo()
            if (
                description.namespace != execution.namespace
                or description.id != execution.workflow_id
                or description.run_id != execution.run_id
                or description.workflow_type != TASK_WORKFLOW_NAME
                or description.task_queue != TASK_WORKFLOW_TASK_QUEUE
                or memo.get("gridcrew_tenant_id") != str(execution.tenant_id)
                or memo.get("gridcrew_task_id") != str(execution.task_id)
            ):
                raise ValueError("Worker build Describe does not belong to the scoped Task")
            history = await handle.fetch_history(rpc_timeout=timedelta(seconds=10))
        except RPCError as error:
            if error.status is RPCStatusCode.NOT_FOUND:
                raise WorkflowHistoryUnavailable from error
            raise
        observations = await verify_worker_build_history(
            history,
            workflow_id=execution.workflow_id,
            run_id=execution.run_id,
            tenant_id=execution.tenant_id,
            task_id=execution.task_id,
        )
        return tuple(
            WorkerBuildObservation(item.event_id, item.build_id, item.observed_at)
            for item in observations
        )

    async def start_or_find(self, dispatch: StartDispatch) -> WorkflowStartReceipt:
        with transport_span(
            self._tracer,
            kind="start",
            payload=dispatch.payload,
            tenant_id=dispatch.tenant_id,
            task_id=dispatch.task_id,
            command_id=dispatch.command_id,
            dispatch_id=dispatch.id,
        ) as span:
            receipt = await self._start_or_find(dispatch)
            span.set_attribute("temporalNamespace", receipt.namespace)
            span.set_attribute("temporalWorkflowID", receipt.workflow_id)
            span.set_attribute("temporalRunID", receipt.run_id)
            span.set_attribute("gridcrew.dispatch.outcome", "acknowledged")
            return receipt

    async def _start_or_find(self, dispatch: StartDispatch) -> WorkflowStartReceipt:
        payload = dispatch.payload
        workflow_id = str(payload["workflow_id"])
        request = TaskWorkflowInput(
            tenant_id=dispatch.tenant_id,
            task_id=dispatch.task_id,
            correlation_id=str(payload["correlation_id"]),
            trace_id=str(payload["trace_id"]),
        )
        try:
            handle = await asyncio.wait_for(
                self._client.start_workflow(
                    DigitalEmployeeTaskWorkflow.run,
                    request,
                    id=workflow_id,
                    task_queue=str(payload["task_queue"]),
                    # S3 approval/input waits use Workflow timers, not long-running Activities.
                    # A whole-execution timeout would incorrectly close a legitimate wait.
                    execution_timeout=None,
                    task_timeout=timedelta(seconds=10),
                    id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                    id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
                    memo={
                        "gridcrew_tenant_id": str(dispatch.tenant_id),
                        "gridcrew_task_id": str(dispatch.task_id),
                        "gridcrew_release_checksum": dispatch.release_checksum,
                        "gridcrew_input_digest": str(payload["input_digest"]),
                    },
                    request_eager_start=False,
                ),
                timeout=10,
            )
        except WorkflowAlreadyStartedError:
            handle = self._client.get_workflow_handle(workflow_id)
        description = await asyncio.wait_for(handle.describe(), timeout=10)
        memo = await description.memo()
        if (
            description.id != workflow_id
            or description.workflow_type != payload["workflow_type"]
            or description.task_queue != payload["task_queue"]
            or memo.get("gridcrew_tenant_id") != str(dispatch.tenant_id)
            or memo.get("gridcrew_task_id") != str(dispatch.task_id)
            or memo.get("gridcrew_release_checksum") != dispatch.release_checksum
            or memo.get("gridcrew_input_digest") != payload["input_digest"]
        ):
            raise ValueError("Temporal workflow identity does not match persisted start command")
        return WorkflowStartReceipt(
            namespace=description.namespace,
            workflow_id=description.id,
            run_id=description.run_id,
            workflow_type=description.workflow_type,
            task_queue=description.task_queue,
            worker_build_id=str(payload["workflow_build_id"]),
            started_at=description.start_time,
        )

    async def describe_close(self, execution: OpenWorkflowExecution) -> WorkflowCloseReceipt | None:
        handle = self._client.get_workflow_handle(
            execution.workflow_id,
            run_id=execution.run_id,
        )
        try:
            description = await asyncio.wait_for(handle.describe(), timeout=10)
        except RPCError as error:
            if error.status is RPCStatusCode.NOT_FOUND:
                raise WorkflowHistoryUnavailable from error
            raise
        if description.close_time is None or description.status is None:
            return None
        close_status = {
            "completed": "completed",
            "failed": "failed",
            "timed_out": "timed_out",
            "canceled": "cancelled",
            "terminated": "terminated",
            "continued_as_new": "continued_as_new",
        }.get(description.status.name.lower())
        if close_status is None:
            return None
        try:
            history = await asyncio.wait_for(handle.fetch_history(), timeout=10)
        except RPCError as error:
            if error.status is RPCStatusCode.NOT_FOUND:
                raise WorkflowHistoryUnavailable from error
            raise
        if not history.events:
            raise WorkflowHistoryUnavailable("Temporal returned an empty close history")
        if close_status == "continued_as_new":
            next_run_id = history.events[
                -1
            ].workflow_execution_continued_as_new_event_attributes.new_execution_run_id
            try:
                current = await self._client.get_workflow_handle(
                    execution.workflow_id, run_id=next_run_id
                ).fetch_history(rpc_timeout=timedelta(seconds=10))
                verified = await verify_continuation_histories(
                    history,
                    current,
                    workflow_id=execution.workflow_id,
                    parent_run_id=execution.run_id,
                    run_id=next_run_id,
                    tenant_id=execution.tenant_id,
                    task_id=execution.task_id,
                )
            except ContinuationObservationPending as error:
                raise WorkflowHistoryUnavailable from error
            except RPCError as error:
                if error.status is RPCStatusCode.NOT_FOUND:
                    raise WorkflowHistoryUnavailable from error
                raise
            return WorkflowCloseReceipt(
                close_status=close_status,
                closed_at=verified.parent_closed_at,
                close_event_id=verified.parent_close_event_id,
                continued_run=WorkflowStartReceipt(
                    namespace=execution.namespace,
                    workflow_id=execution.workflow_id,
                    run_id=next_run_id,
                    workflow_type=TASK_WORKFLOW_NAME,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    worker_build_id=verified.worker_build_id,
                    started_at=verified.started_at,
                ),
                continued_generation=verified.run_generation,
                first_run_id=verified.first_run_id,
            )
        return WorkflowCloseReceipt(
            close_status=close_status,
            closed_at=description.close_time,
            close_event_id=history.events[-1].event_id,
        )


class TemporalCommandClient:
    def __init__(
        self,
        client: Client,
        lifecycle: SqlTaskLifecycleStore | None = None,
        *,
        tracer: Tracer | None = None,
    ) -> None:
        self._client = client
        self._lifecycle = lifecycle
        self._tracer = tracer or trace.get_tracer("gridcrew.dispatcher")

    async def execute_update(self, dispatch: UpdateDispatch) -> UpdateDeliveryResult:
        with transport_span(
            self._tracer,
            kind="update",
            payload=dispatch.payload,
            tenant_id=dispatch.tenant_id,
            task_id=dispatch.task_id,
            command_id=dispatch.command_id,
            dispatch_id=dispatch.id,
        ) as span:
            result = await self._execute_update(dispatch)
            span.set_attribute("temporalNamespace", self._client.namespace)
            span.set_attribute("temporalWorkflowID", dispatch.workflow_id)
            span.set_attribute("gridcrew.dispatch.outcome", result.phase)
            return result

    async def _execute_update(self, dispatch: UpdateDispatch) -> UpdateDeliveryResult:
        if dispatch.command_type == "provide_input":
            message: InputCommandMessage | ApprovalCommandMessage | TaskLifecycleCommandMessage = (
                InputCommandMessage.model_validate(
                    {
                        "tenant_id": dispatch.tenant_id,
                        "task_id": dispatch.task_id,
                        "command_id": dispatch.command_id,
                        "round": dispatch.payload["round"],
                    }
                )
            )
            update_name = "provide_input"
        elif dispatch.command_type == "approval_decide":
            message = ApprovalCommandMessage.model_validate(
                {
                    "tenant_id": dispatch.tenant_id,
                    "task_id": dispatch.task_id,
                    "approval_id": dispatch.payload["approval_id"],
                    "command_id": dispatch.command_id,
                    "round": dispatch.payload["round"],
                }
            )
            update_name = "decide"
        elif dispatch.command_type in {"cancel", "resume_compensation"}:
            message = TaskLifecycleCommandMessage.model_validate(
                {
                    "tenant_id": dispatch.tenant_id,
                    "task_id": dispatch.task_id,
                    "command_id": dispatch.command_id,
                    "command_type": dispatch.command_type,
                }
            )
            update_name = (
                "request_cancel" if dispatch.command_type == "cancel" else "resume_compensation"
            )
            if dispatch.command_type == "cancel" and self._lifecycle is not None:
                run_id = dispatch.payload.get("run_id")
                if not isinstance(run_id, str) or not run_id:
                    raise ValueError("cancel command has no exact Run binding")
                history = await self._client.get_workflow_handle(
                    dispatch.workflow_id, run_id=run_id
                ).fetch_history(rpc_timeout=timedelta(seconds=10))
                for event in history.events:
                    if event.event_type == EventType.Value(
                        "EVENT_TYPE_WORKFLOW_EXECUTION_CANCEL_REQUESTED"
                    ) and (
                        event.workflow_execution_cancel_requested_event_attributes.identity
                        == f"gridcrew-command:{dispatch.command_id}"
                    ):
                        repaired = await self._lifecycle.finish_cancel(
                            message,
                            namespace=self._client.namespace,
                            workflow_id=dispatch.workflow_id,
                            run_id=run_id,
                            cancel_event_id=event.event_id,
                        )
                        return UpdateDeliveryResult(
                            phase=repaired.phase,
                            result_code=repaired.result_code,
                            result_summary=repaired.result_summary,
                        )
            elif self._lifecycle is not None:
                repaired_recovery = await self._repair_recovery(dispatch, message)
                if repaired_recovery is not None:
                    return UpdateDeliveryResult(
                        phase=repaired_recovery.phase,
                        result_code=repaired_recovery.result_code,
                        result_summary=repaired_recovery.result_summary,
                    )
        else:
            raise ValueError("unsupported persisted Temporal Update command")
        run_binding = (
            dispatch.payload.get("run_id")
            if dispatch.command_type in {"cancel", "resume_compensation"}
            else None
        )
        handle = self._client.get_workflow_handle(
            dispatch.workflow_id, run_id=run_binding if isinstance(run_binding, str) else None
        )
        try:
            result: CommandProcessingResult = await handle.execute_update(
                update_name,
                message,
                id=str(dispatch.command_id),
                result_type=CommandProcessingResult,
                rpc_timeout=timedelta(seconds=20),
            )
        except WorkflowUpdateRPCTimeoutOrCancelledError as error:
            raise TimeoutError("Temporal Update outcome is unknown") from error
        if result.command_id != dispatch.command_id:
            raise ValueError("Temporal Update returned another command identity")
        if result.phase not in {"completed", "rejected"}:
            raise ValueError("Temporal Update returned a nonterminal command receipt")
        return UpdateDeliveryResult(
            phase=result.phase,
            result_code=result.result_code,
            result_summary=result.result_summary,
        )

    async def _repair_recovery(
        self, dispatch: UpdateDispatch, message: TaskLifecycleCommandMessage
    ) -> CommandProcessingResult | None:
        """Repair facts chosen by the live Update, never release a pending wait."""
        if self._lifecycle is None:
            return None
        run_id = dispatch.payload.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise ValueError("recovery command has no exact Run binding")
        history = await self._client.get_workflow_handle(
            dispatch.workflow_id, run_id=run_id
        ).fetch_history(rpc_timeout=timedelta(seconds=10))
        accepted_id: int | None = None
        scheduled_compensation: set[int] = set()
        compensation_completed = False
        compensation_manual = False
        for event in history.events:
            if event.event_type == EventType.Value("EVENT_TYPE_WORKFLOW_EXECUTION_UPDATE_ACCEPTED"):
                accepted = event.workflow_execution_update_accepted_event_attributes
                if (
                    accepted.accepted_request.meta.update_id == str(message.command_id)
                    and accepted.accepted_request.input.name == "resume_compensation"
                ):
                    accepted_id = event.event_id
            if accepted_id is None or event.event_id <= accepted_id:
                continue
            if event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_SCHEDULED"):
                scheduled = event.activity_task_scheduled_event_attributes
                if scheduled.activity_type.name in {
                    TASK_COMPENSATE_ACTIVITY_NAME,
                    AGENT_COMPENSATE_ACTIVITY,
                }:
                    scheduled_compensation.add(event.event_id)
                elif scheduled.activity_type.name == TASK_RECOVERY_COMPLETE_ACTIVITY_NAME:
                    if len(scheduled.input.payloads) != 1:
                        raise ValueError("recovery History has an invalid completion request")
                    decoded = await self._client.data_converter.decode(
                        scheduled.input.payloads, [CompleteTaskRecoveryCommandInput]
                    )
                    request = decoded[0]
                    if not isinstance(request, CompleteTaskRecoveryCommandInput):
                        raise ValueError("recovery History has another request type")
                    if request.message != message:
                        continue
                    if request.outcome == "pending" and compensation_completed:
                        raise ValueError("Recovery History contradicts its completed cleanup")
                    if (
                        request.outcome in {"compensated", "manual_handled"}
                        and not compensation_completed
                    ):
                        raise ValueError("recovery History has no completed compensation Activity")
                    if (
                        request.outcome in {"compensated", "manual_handled"}
                        and (request.outcome == "manual_handled") != compensation_manual
                    ):
                        raise ValueError("Recovery History disagrees with actual manual handling")
                    return await self._lifecycle.finish_recovery(
                        request,
                        namespace=self._client.namespace,
                        workflow_id=dispatch.workflow_id,
                        run_id=run_id,
                    )
            elif event.event_type == EventType.Value("EVENT_TYPE_ACTIVITY_TASK_COMPLETED"):
                completed = event.activity_task_completed_event_attributes
                if completed.scheduled_event_id not in scheduled_compensation:
                    continue
                if len(completed.result.payloads) != 1:
                    raise ValueError("compensation History has no typed receipt")
                decoded_result = await self._client.data_converter.decode(
                    completed.result.payloads, [CompensateTaskResult]
                )
                result = decoded_result[0]
                if (
                    not isinstance(result, CompensateTaskResult)
                    or result.task_id != message.task_id
                ):
                    raise ValueError("compensation History targets another Task")
                compensation_completed = True
                compensation_manual = result.outcome == "manual_handled"
        return None


async def run_dispatcher(
    settings: Settings,
    *,
    stop: asyncio.Event | None = None,
    reference_inputs: bool = False,
    evaluation_scope: DispatchScope | None = None,
    before_claim: Callable[[str, str], Awaitable[None]] | None = None,
    defer_evaluation: bool = False,
) -> None:
    _require_evaluation_deferral(defer_evaluation, evaluation_scope, reference_inputs)
    if evaluation_scope is not None and (
        not isinstance(evaluation_scope, (EvaluationDispatchScope, SandboxDispatchScope))
        or not reference_inputs
    ):
        raise InvalidMutation("Scoped selection requires explicit local M3 reference dispatch")
    if type(reference_inputs) is not bool or (
        reference_inputs
        and (settings.runtime_profile != "m3" or settings.env.value not in {"development", "test"})
    ):
        raise InvalidMutation("Prepared reference dispatch requires explicit local M3 mode")
    observability = configure_observability(settings)
    engine = None
    try:
        engine = create_database_engine(settings)
        if defer_evaluation:
            await _run_dispatcher(
                settings,
                engine,
                observability,
                stop=stop,
                reference_inputs=reference_inputs,
                evaluation_scope=evaluation_scope,
                before_claim=before_claim,
                defer_evaluation=True,
            )
        elif before_claim is None:
            await _run_dispatcher(
                settings,
                engine,
                observability,
                stop=stop,
                reference_inputs=reference_inputs,
                evaluation_scope=evaluation_scope,
            )
        else:
            await _run_dispatcher(
                settings,
                engine,
                observability,
                stop=stop,
                reference_inputs=reference_inputs,
                evaluation_scope=evaluation_scope,
                before_claim=before_claim,
            )
    finally:
        try:
            if engine is not None:
                await engine.dispose()
        finally:
            observability.shutdown()


def _require_evaluation_deferral(
    deferred: bool, scope: DispatchScope | None, reference_inputs: bool
) -> None:
    if type(deferred) is not bool or (
        deferred and (not reference_inputs or not isinstance(scope, EvaluationDispatchScope))
    ):
        raise InvalidMutation("Evaluation deferral requires one explicit M3 Run source window")


async def _run_dispatcher(
    settings: Settings,
    engine: AsyncEngine,
    observability: ObservabilityRuntime,
    *,
    stop: asyncio.Event | None = None,
    reference_inputs: bool = False,
    evaluation_scope: DispatchScope | None = None,
    before_claim: Callable[[str, str], Awaitable[None]] | None = None,
    defer_evaluation: bool = False,
) -> None:
    _require_evaluation_deferral(defer_evaluation, evaluation_scope, reference_inputs)
    client = await Client.connect(
        settings.temporal_address,
        runtime=safe_temporal_runtime(),
        namespace=settings.temporal_namespace,
        api_key=settings.temporal_api_key.get_secret_value() if settings.temporal_api_key else None,
        tls=True if settings.temporal_api_key else False,
        data_converter=DATA_CONVERTER,
        interceptors=[GridCrewTracingInterceptor(observability.tracer)],
    )
    owned_capture = installed_m1_capture()
    if owned_capture is not None:
        owned_capture.runtime_client_identity(client.identity, client.namespace)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine),
        SqlSecurityAuditWriter.from_engine(engine),
    )
    service = TemporalDispatchService(
        authorization,
        SqlTemporalDispatchStore.from_engine(engine, evaluation_scope=evaluation_scope),
        TemporalTaskClient(client, tracer=observability.tracer),
        environment=settings.env.value,
        batch_size=min(settings.event_publisher_batch_size, 20),
        lease_duration=timedelta(seconds=settings.event_publisher_lease_seconds),
        assembly_qualification=task_start_qualification(
            settings, engine, authorization, usage_based=reference_inputs
        ),
    )
    command_service = TemporalCommandDispatchService(
        SqlTaskCommandStore.from_engine(engine, evaluation_scope=evaluation_scope),
        TemporalCommandClient(
            client, SqlTaskLifecycleStore.from_engine(engine), tracer=observability.tracer
        ),
        batch_size=min(settings.event_publisher_batch_size, 20),
        lease_duration=timedelta(seconds=settings.event_publisher_lease_seconds),
    )
    evaluation_service = EvaluationWorkflowDispatchService(
        SqlEvaluationWorkflowIntents.from_engine(engine, evaluation_scope=evaluation_scope),
        evaluation_workflow_authority(
            settings, engine, authorization, usage_based=reference_inputs
        ),
        TemporalEvaluationWorkflowClient(client),
    )
    publications = publication_composition(
        settings, engine, authorization, usage_based=reference_inputs
    )
    publication_service = EmployeePublicationDispatchService(
        SqlPublicationWorkflowIntents(
            async_sessionmaker(engine, expire_on_commit=False), publications.store
        ),
        publications.authority,
        TemporalPublicationWorkflowClient(client),
    )
    schedule_controls = compose_schedule_controls(
        engine,
        authorization,
        packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
        environment=settings.env.value,
    )
    schedule_service = ScheduleCreateDispatchService(
        AuthorizationService(
            SqlAuthorizationReader.from_engine(engine),
            SqlSecurityAuditWriter.from_engine(engine),
        ),
        SqlScheduleControlStore.from_engine(engine),
        TemporalScheduleClient(client),
        batch_size=min(settings.event_publisher_batch_size, 20),
        lease_duration=timedelta(seconds=settings.event_publisher_lease_seconds),
        formal=schedule_controls,
    )
    schedule_state_service = ScheduleStateDispatchService(
        AuthorizationService(
            SqlAuthorizationReader.from_engine(engine),
            SqlSecurityAuditWriter.from_engine(engine),
        ),
        SqlScheduleControlStore.from_engine(engine),
        SqlScheduleStore.from_engine(engine),
        SqlTaskStore.from_engine(engine),
        TemporalScheduleClient(client),
        environment=settings.env.value,
        batch_size=min(settings.event_publisher_batch_size, 20),
        lease_duration=timedelta(seconds=settings.event_publisher_lease_seconds),
        formal=schedule_controls,
    )
    if before_claim is not None:
        # Only the explicit private source composition supplies this callback.
        # Connect/identity/factories above remain real; no claim or background
        # observation starts until the finite parent's original opening is indexed.
        await before_claim(client.identity, client.namespace)
    worker_id = f"{settings.service_name}:{socket.gethostname()}:{uuid4().hex}"
    stop_event = stop or asyncio.Event()
    execution_metrics = ExecutionMetrics(
        observability.meter,
        freshness_seconds=min(240, settings.execution_observation_interval_seconds + 30),
    )
    observation_task = asyncio.create_task(
        observe_execution(
            ExecutionObserver(
                SqlExecutionObservationReader(engine, evaluation_scope=evaluation_scope),
                client,
                max_runs=settings.execution_observation_max_runs,
                max_schedules=settings.execution_observation_max_schedules,
            ),
            execution_metrics,
            stop_event,
            interval=settings.execution_observation_interval_seconds,
        )
    )
    logger.info(
        "temporal_dispatcher_started",
        extra={
            "evaluation_maximum_in_flight": EVALUATION_DISPATCH_POLICY.maximum_in_flight,
            "evaluation_run_id": str(evaluation_scope.run_id)
            if isinstance(evaluation_scope, EvaluationDispatchScope)
            else None,
            "sandbox_only": isinstance(evaluation_scope, SandboxDispatchScope),
            "sandbox_task_id": str(evaluation_scope.task_id)
            if isinstance(evaluation_scope, SandboxDispatchScope)
            and evaluation_scope.task_id is not None
            else None,
        },
    )
    try:
        while not stop_event.is_set():
            if observation_task.done():
                await observation_task
                raise RuntimeError("Owned observation loop ended before dispatcher stop")
            try:
                result = await service.run_once(worker_id)
                commands = await command_service.run_once(worker_id)
                # A source-owning M3 host must reach native global zero before
                # EOF/infra restoration. Leave its original evaluation intent
                # pending until the complete source has been sealed; never start
                # a coordinator that would itself prevent that closure. Normal
                # product dispatch keeps its existing default behavior.
                evaluations = (
                    DispatchRunResult(0, 0, 0, 0, 0)
                    if defer_evaluation
                    else await evaluation_service.run_once(worker_id)
                )
                # Selected evaluation/sandbox Tasks cannot claim unrelated work.
                published = schedules = schedule_states = None
                if evaluation_scope is None:
                    published = await publication_service.run_once(worker_id)
                    schedules = await schedule_service.run_once(worker_id)
                    schedule_states = await schedule_state_service.run_once(worker_id)
                closed = await service.reconcile_closed(limit=20)
                if (
                    result.claimed
                    or commands.claimed
                    or evaluations.claimed
                    or (published is not None and published.claimed)
                    or (schedules is not None and schedules.claimed)
                    or (schedule_states is not None and schedule_states.claimed)
                    or closed
                ):
                    logger.info(
                        "temporal_dispatch_batch_completed",
                        claimed=result.claimed,
                        acknowledged=result.acknowledged,
                        retried=result.retried,
                        outcome_unknown=result.outcome_unknown,
                        rejected=result.rejected,
                        closed=closed,
                        command_claimed=commands.claimed,
                        command_acknowledged=commands.acknowledged,
                        command_outcome_unknown=commands.outcome_unknown,
                        command_rejected=commands.rejected,
                        evaluation_claimed=evaluations.claimed,
                        evaluation_acknowledged=evaluations.acknowledged,
                        evaluation_outcome_unknown=evaluations.outcome_unknown,
                        evaluation_rejected=evaluations.rejected,
                        publication_claimed=published.claimed if published is not None else 0,
                        publication_acknowledged=published.acknowledged
                        if published is not None
                        else 0,
                        publication_outcome_unknown=published.outcome_unknown
                        if published is not None
                        else 0,
                        publication_rejected=published.rejected if published is not None else 0,
                        schedule_claimed=schedules.claimed if schedules is not None else 0,
                        schedule_acknowledged=schedules.acknowledged
                        if schedules is not None
                        else 0,
                        schedule_outcome_unknown=schedules.outcome_unknown
                        if schedules is not None
                        else 0,
                        schedule_rejected=schedules.rejected if schedules is not None else 0,
                        schedule_quarantined=schedules.quarantined if schedules is not None else 0,
                        schedule_state_claimed=schedule_states.claimed
                        if schedule_states is not None
                        else 0,
                        schedule_state_acknowledged=schedule_states.acknowledged
                        if schedule_states is not None
                        else 0,
                        schedule_state_outcome_unknown=schedule_states.outcome_unknown
                        if schedule_states is not None
                        else 0,
                        schedule_state_rejected=schedule_states.rejected
                        if schedule_states is not None
                        else 0,
                        schedule_state_quarantined=schedule_states.quarantined
                        if schedule_states is not None
                        else 0,
                    )
            except Exception:
                logger.exception("temporal_dispatch_batch_failed")
            try:
                await asyncio.wait_for(
                    stop_event.wait(),
                    timeout=settings.event_publisher_poll_interval_seconds,
                )
            except TimeoutError:
                pass
    finally:
        try:
            await _stop_observation(observation_task)
        finally:
            logger.info("temporal_dispatcher_stopped")


async def _stop_observation(task: asyncio.Task[None]) -> None:
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    if not task.cancelled() and (failure := task.exception()) is not None:
        # A fatal observation bug concurrent with a stop is still fatal;
        # expected unavailable dependency reads are snapshots, not errors.
        raise failure


def run() -> None:
    asyncio.run(_run_process(load_settings()))


async def _run_process(settings: Settings) -> None:
    await run_until_signal(lambda stop: run_dispatcher(settings, stop=stop))
