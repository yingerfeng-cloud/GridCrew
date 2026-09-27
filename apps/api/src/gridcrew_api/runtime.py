"""Infrastructure lifecycle behind the API boundary."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import timedelta
from typing import Protocol

from gridcrew_application import (
    AccessControlService,
    ArtifactService,
    AuditService,
    AuthorizationService,
    ExecutionFactService,
    IdentityService,
    PlatformService,
    ScheduleRecord,
    ScheduleService,
    TaskCommandService,
    TaskService,
    WorkforceService,
)
from gridcrew_config import Environment, Settings
from gridcrew_contracts import (
    DependencyName,
    DependencyStatus,
    ScheduleSyncView,
    ServiceStatus,
    SmokeRequest,
    SmokeWorkflowInput,
    SmokeWorkflowResult,
)
from gridcrew_object_store import ObjectStoreProbe, S3ObjectStore
from gridcrew_observability import (
    ObservabilityRuntime,
    PrometheusSample,
    configure_observability,
    get_logger,
    query_gridcrew_metrics,
)
from gridcrew_persistence import (
    AuthenticationStore,
    DatabaseProbe,
    SqlAccessControlStore,
    SqlArtifactStore,
    SqlAuditStore,
    SqlAuthorizationReader,
    SqlExecutionFactStore,
    SqlIdentityStore,
    SqlPlatformStore,
    SqlScheduleStore,
    SqlSecurityAuditWriter,
    SqlTaskCommandStore,
    SqlTaskStore,
    SqlWorkforceStore,
    create_database_engine,
)
from gridcrew_temporal_workflows import (
    AGENT_TASK_QUEUE,
    ARTIFACT_TASK_QUEUE,
    DATA_CONVERTER,
    TOOL_TASK_QUEUE,
    GridCrewPlatformSmokeWorkflow,
)
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import TaskQueue
from temporalio.api.workflowservice.v1 import DescribeTaskQueueRequest
from temporalio.client import Client, WorkflowFailureError
from temporalio.common import WorkflowIDConflictPolicy, WorkflowIDReusePolicy
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.exceptions import WorkflowAlreadyStartedError

from gridcrew_api.authentication import AuthenticationRuntime, AuthenticationService
from gridcrew_api.errors import GridCrewError
from gridcrew_api.schedule_inspector import inspect_schedule_sync

logger = get_logger(__name__)


class ApiRuntime(Protocol):
    access_control: AccessControlService
    audit: AuditService
    artifacts: ArtifactService
    observability: ObservabilityRuntime
    authentication: AuthenticationRuntime
    authorization: AuthorizationService
    execution: ExecutionFactService
    identity: IdentityService
    platform: PlatformService
    schedules: ScheduleService
    tasks: TaskService
    task_commands: TaskCommandService
    workforce: WorkforceService

    async def inspect_schedule(self, record: ScheduleRecord) -> ScheduleSyncView: ...

    async def dependencies(self) -> Sequence[DependencyStatus]: ...

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult: ...

    async def query_observability_metrics(self) -> tuple[PrometheusSample, ...]: ...

    async def close(self) -> None: ...


class InfrastructureRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.observability = configure_observability(settings)
        self.engine = create_database_engine(settings)
        self.authentication = AuthenticationService(
            settings, AuthenticationStore.from_engine(self.engine)
        )
        self.authorization = AuthorizationService(
            SqlAuthorizationReader.from_engine(self.engine),
            SqlSecurityAuditWriter.from_engine(self.engine),
        )
        self.platform = PlatformService(
            self.authorization,
            SqlPlatformStore.from_engine(self.engine),
        )
        self.identity = IdentityService(
            self.authorization,
            SqlIdentityStore.from_engine(self.engine),
        )
        self.access_control = AccessControlService(
            self.authorization,
            SqlAccessControlStore.from_engine(self.engine),
        )
        self.audit = AuditService(
            self.authorization,
            SqlAuditStore.from_engine(self.engine),
        )
        self.workforce = WorkforceService(
            self.authorization,
            SqlWorkforceStore.from_engine(self.engine),
        )
        self.execution = ExecutionFactService(
            self.authorization,
            SqlExecutionFactStore.from_engine(self.engine),
            environment=settings.env.value,
        )
        self.tasks = TaskService(
            self.authorization,
            SqlTaskStore.from_engine(self.engine),
            environment=settings.env.value,
        )
        self.schedules = ScheduleService(
            self.authorization,
            SqlScheduleStore.from_engine(self.engine),
            SqlTaskStore.from_engine(self.engine),
            environment=settings.env.value,
        )
        self.task_commands = TaskCommandService(
            self.authorization,
            SqlTaskStore.from_engine(self.engine),
            SqlTaskCommandStore.from_engine(self.engine),
        )
        self.database_probe = DatabaseProbe(self.engine)
        self.object_store = S3ObjectStore(settings)
        self.artifacts = ArtifactService(
            self.authorization,
            SqlArtifactStore.from_engine(self.engine),
            self.object_store,
            environment=settings.env.value,
            max_upload_bytes=settings.artifact_max_upload_bytes,
        )
        self.object_store_probe = ObjectStoreProbe(self.object_store)
        self.temporal_client: Client | None = None

    async def initialize(self) -> None:
        if self.settings.env is not Environment.PRODUCTION:
            try:
                await asyncio.to_thread(self.object_store.ensure_bucket)
            except Exception as error:
                logger.warning(
                    "object_store_bucket_initialization_failed",
                    error_type=type(error).__name__,
                )
        await self._connect_temporal()

    async def _connect_temporal(self) -> None:
        api_key = (
            self.settings.temporal_api_key.get_secret_value()
            if self.settings.temporal_api_key
            else None
        )
        try:
            self.temporal_client = await asyncio.wait_for(
                Client.connect(
                    self.settings.temporal_address,
                    namespace=self.settings.temporal_namespace,
                    api_key=api_key,
                    tls=True if api_key else False,
                    data_converter=DATA_CONVERTER,
                    interceptors=[TracingInterceptor(self.observability.tracer)],
                ),
                timeout=3,
            )
        except Exception:
            self.temporal_client = None

    async def inspect_schedule(self, record: ScheduleRecord) -> ScheduleSyncView:
        if self.temporal_client is None:
            await self._connect_temporal()
        return await inspect_schedule_sync(record, self.temporal_client)

    async def dependencies(self) -> Sequence[DependencyStatus]:
        database_result, object_store_result = await asyncio.gather(
            self.database_probe.check(),
            asyncio.to_thread(self.object_store_probe.check),
        )
        temporal = await self._temporal_status()
        workers = await self._worker_statuses()
        return [
            DependencyStatus(
                name=DependencyName.POSTGRESQL,
                status=ServiceStatus.OK if database_result.available else ServiceStatus.UNAVAILABLE,
                latency_ms=database_result.latency_ms,
                message=database_result.message,
            ),
            temporal,
            DependencyStatus(
                name=DependencyName.S3,
                status=(
                    ServiceStatus.OK if object_store_result.available else ServiceStatus.UNAVAILABLE
                ),
                latency_ms=object_store_result.latency_ms,
                message=object_store_result.message,
            ),
            DependencyStatus(
                name=DependencyName.OTEL,
                status=ServiceStatus.OK,
                message="OTLP exporter configured",
            ),
            *workers,
        ]

    async def _temporal_status(self) -> DependencyStatus:
        if self.temporal_client is None:
            await self._connect_temporal()
        if self.temporal_client is None:
            return DependencyStatus(
                name=DependencyName.TEMPORAL,
                status=ServiceStatus.UNAVAILABLE,
                message="connection failed",
            )
        try:
            await asyncio.wait_for(self.temporal_client.service_client.check_health(), timeout=3)
        except Exception:
            return DependencyStatus(
                name=DependencyName.TEMPORAL,
                status=ServiceStatus.UNAVAILABLE,
                message="health check failed",
            )
        return DependencyStatus(name=DependencyName.TEMPORAL, status=ServiceStatus.OK)

    async def _worker_statuses(self) -> list[DependencyStatus]:
        if self.temporal_client is None:
            return _unavailable_worker_statuses()
        queue_types = [
            (DependencyName.WORKER_AGENT, AGENT_TASK_QUEUE, "TASK_QUEUE_TYPE_WORKFLOW"),
            (DependencyName.WORKER_TOOL, TOOL_TASK_QUEUE, "TASK_QUEUE_TYPE_ACTIVITY"),
            (DependencyName.WORKER_ARTIFACT, ARTIFACT_TASK_QUEUE, "TASK_QUEUE_TYPE_ACTIVITY"),
        ]
        statuses: list[DependencyStatus] = []
        for dependency_name, task_queue, task_queue_type in queue_types:
            try:
                response = await asyncio.wait_for(
                    self.temporal_client.workflow_service.describe_task_queue(
                        DescribeTaskQueueRequest(
                            namespace=self.settings.temporal_namespace,
                            task_queue=TaskQueue(name=task_queue),
                            task_queue_type=TaskQueueType.Value(task_queue_type),
                        )
                    ),
                    timeout=3,
                )
                status = ServiceStatus.OK if response.pollers else ServiceStatus.UNAVAILABLE
                message = None if response.pollers else "no active poller"
            except Exception:
                status = ServiceStatus.UNAVAILABLE
                message = "task queue check failed"
            statuses.append(DependencyStatus(name=dependency_name, status=status, message=message))
        return statuses

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult:
        if self.temporal_client is None:
            await self._connect_temporal()
        if self.temporal_client is None:
            raise GridCrewError(
                "GC-TEMPORAL-UNAVAILABLE",
                "Temporal is unavailable",
                status_code=503,
            )
        workflow_id = f"gridcrew-smoke-{request.request_id}"
        workflow_input = SmokeWorkflowInput(
            request_id=str(request.request_id),
            correlation_id=correlation_id,
            trace_id=trace_id,
            environment=self.settings.env.value,
            fail_tool_attempts=request.fail_tool_attempts,
        )
        try:
            handle = await self.temporal_client.start_workflow(
                GridCrewPlatformSmokeWorkflow.run,
                workflow_input,
                id=workflow_id,
                task_queue=AGENT_TASK_QUEUE,
                execution_timeout=timedelta(minutes=2),
                task_timeout=timedelta(seconds=10),
                id_reuse_policy=WorkflowIDReusePolicy.REJECT_DUPLICATE,
                id_conflict_policy=WorkflowIDConflictPolicy.USE_EXISTING,
            )
        except WorkflowAlreadyStartedError:
            handle = self.temporal_client.get_workflow_handle_for(
                GridCrewPlatformSmokeWorkflow.run,
                workflow_id,
            )
        try:
            result = await asyncio.wait_for(handle.result(), timeout=90)
        except TimeoutError as error:
            raise GridCrewError(
                "GC-TEMPORAL-TIMEOUT",
                "Temporal smoke workflow did not finish in time",
                status_code=504,
                details={"workflow_id": workflow_id},
            ) from error
        except WorkflowFailureError as error:
            raise GridCrewError(
                "GC-TEMPORAL-WORKFLOW-FAILED",
                "Temporal smoke workflow failed",
                status_code=502,
                details={"workflow_id": workflow_id},
            ) from error
        return result

    async def query_observability_metrics(self) -> tuple[PrometheusSample, ...]:
        try:
            return await asyncio.to_thread(
                query_gridcrew_metrics,
                self.settings.otel_prometheus_metrics_url,
            )
        except Exception as error:
            raise GridCrewError(
                "GC-OBSERVABILITY-UNAVAILABLE",
                "The metrics query endpoint is unavailable",
                status_code=503,
            ) from error

    async def close(self) -> None:
        await self.authentication.close()
        await self.engine.dispose()
        self.observability.shutdown()


async def create_runtime(settings: Settings) -> InfrastructureRuntime:
    runtime = InfrastructureRuntime(settings)
    await runtime.initialize()
    return runtime


def _unavailable_worker_statuses() -> list[DependencyStatus]:
    return [
        DependencyStatus(
            name=name,
            status=ServiceStatus.UNAVAILABLE,
            message="Temporal unavailable",
        )
        for name in (
            DependencyName.WORKER_AGENT,
            DependencyName.WORKER_TOOL,
            DependencyName.WORKER_ARTIFACT,
        )
    ]
