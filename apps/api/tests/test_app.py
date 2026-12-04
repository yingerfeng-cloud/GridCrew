from __future__ import annotations

import hashlib
from collections.abc import Sequence
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from gridcrew_api import create_app
from gridcrew_api.authentication import AuthenticationRuntime
from gridcrew_api.document_sources import DocumentSourceService
from gridcrew_api.errors import GridCrewError
from gridcrew_api.execution_inspector import WorkflowQueryObservation
from gridcrew_application import (
    AccessControlService,
    ActorContext,
    ArtifactDownload,
    ArtifactRecord,
    ArtifactService,
    ArtifactUploadRecord,
    ArtifactVersionRecord,
    AuditService,
    AuthorizationDecision,
    AuthorizationService,
    AuthorizationSnapshot,
    EvidenceRecord,
    ExecutionFactService,
    IdentityService,
    OrganizationRecord,
    Page,
    PlatformService,
    PolicyGrant,
    ResourceNotFound,
    ScheduleControlReceiptRecord,
    ScheduleOccurrenceRecord,
    ScheduleRecord,
    ScheduleService,
    ScopeType,
    ServiceIdentityRecord,
    TaskCommandService,
    TaskService,
    VersionConflict,
    WorkflowExecutionRecord,
    WorkflowExecutionRunRecord,
    WorkforceService,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_candidate_plans import CandidateEvaluationPlanService
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_queries import (
    EvaluationQueryService,
    EvaluationSourceReadUnavailable,
)
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_application.evaluation_runs import EvaluationCaseInputRegistrar
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.knowledge import KnowledgeService
from gridcrew_application.model_budget_enrollment import ModelBudgetEnrollmentService
from gridcrew_application.model_call_queries import TaskModelCallService
from gridcrew_application.position_blueprints import PlatformPositionService
from gridcrew_application.prior_fault_observations import PriorFaultObservationService
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.source_intents import SourceIntentService
from gridcrew_application.source_registrations import SourceRegistrationService
from gridcrew_config import Environment, Settings
from gridcrew_contracts import (
    DependencyName,
    DependencyStatus,
    ErrorEnvelope,
    HealthResponse,
    ScheduleControlReceiptView,
    ScheduleOccurrenceList,
    ScheduleSyncView,
    ServiceStatus,
    SmokeRequest,
    SmokeWorkflowResult,
)
from gridcrew_observability import (
    ObservabilityRuntime,
    PrometheusSample,
    create_noop_observability,
)
from gridcrew_tool_gateway.document_connector import ReadOnlyDocumentGateway
from pydantic import SecretStr

AUTH_TENANT_ID = uuid4()
AUTH_HEADERS = {
    "Authorization": "Bearer unit-test-token",
    "X-GridCrew-Tenant-ID": str(AUTH_TENANT_ID),
}


class FakeAuthentication:
    async def authenticate_service(self, **_: object) -> object:
        return SimpleNamespace(
            principal_id=uuid4(),
            actor_type="service",
            selected_tenant_id=AUTH_TENANT_ID,
        )


class FakeAuthorization:
    def __init__(self, *, allowed: bool = True) -> None:
        self.allowed = allowed

    async def authorize(self, **_: object) -> tuple[object, AuthorizationDecision]:
        return object(), AuthorizationDecision(
            self.allowed,
            ("test:1",),
            "policy_allow" if self.allowed else "no_matching_policy",
        )

    async def load_trusted_snapshot(self, **values: Any) -> AuthorizationSnapshot:
        context = ActorContext(
            principal_id=cast(Any, values["principal_id"]),
            actor_type=cast(Any, values["actor_type"]),
            authentication_method=cast(Any, values["authentication_method"]),
            tenant_id=cast(Any, values["tenant_id"]),
            membership_id=uuid4(),
            policy_versions=("test:1",),
            correlation_id=cast(str, values["correlation_id"]),
            trace_id=cast(str, values["trace_id"]),
        )
        return AuthorizationSnapshot(
            context=context,
            grants=(
                PolicyGrant(
                    policy_id=uuid4(),
                    version=1,
                    effect="allow",
                    actions=("system:diagnose", "artifact:read"),
                    conditions={},
                    schema_version=1,
                    checksum="a" * 64,
                    scope_type=ScopeType.TENANT,
                ),
            ),
        )


class FakePlatform:
    def __init__(self) -> None:
        self.created: OrganizationRecord | None = None

    async def create_organization(self, subject: object, **values: object) -> OrganizationRecord:
        del subject
        self.created = OrganizationRecord(
            id=uuid4(),
            tenant_id=AUTH_TENANT_ID,
            business_key=cast(str, values["business_key"]),
            name=cast(str, values["name"]),
            parent_id=cast(Any, values["parent_id"]),
            status="active",
            version=1,
        )
        return self.created


class FakeIdentity:
    def __init__(self) -> None:
        self.create_values: dict[str, object] | None = None

    async def create_service_identity(
        self, subject: object, **values: object
    ) -> ServiceIdentityRecord:
        del subject
        self.create_values = values
        return ServiceIdentityRecord(
            id=uuid4(),
            tenant_id=AUTH_TENANT_ID,
            principal_id=uuid4(),
            business_key=cast(str, values["business_key"]),
            display_name=cast(str, values["display_name"]),
            purpose=cast(str, values["purpose"]),
            status="active",
            version=1,
        )


class FakeArtifacts:
    def __init__(self) -> None:
        self.payload = b'{"report":"api"}'
        self.artifact_id = uuid4()
        self.evidence_id = uuid4()

    async def upload_version(self, subject: object, artifact_id: object, **values: Any) -> object:
        del subject
        assert artifact_id == self.artifact_id
        chunks = values["chunks"]
        content = b"".join([chunk async for chunk in chunks])
        assert content == self.payload
        checksum = hashlib.sha256(content).hexdigest()
        artifact = self._artifact()
        version = self._version(checksum)
        return ArtifactUploadRecord(
            upload_id=uuid4(),
            operation_id=uuid4(),
            actor_id=uuid4(),
            artifact=artifact,
            artifact_version=version,
            evidence=self._evidence(checksum),
            state="committed",
            staging_key="test/hidden/staging",
            filename="report.json",
            request_digest="f" * 64,
        )

    async def download(self, subject: object, artifact_id: object, version: int) -> object:
        del subject
        assert artifact_id == self.artifact_id
        assert version == 1
        return ArtifactDownload(
            filename=f"artifact-{self.artifact_id}-v1.json",
            media_type="application/json",
            checksum=hashlib.sha256(self.payload).hexdigest(),
            size_bytes=len(self.payload),
            content=self.payload,
        )

    def _artifact(self) -> ArtifactRecord:
        return ArtifactRecord(
            id=self.artifact_id,
            tenant_id=AUTH_TENANT_ID,
            organization_id=uuid4(),
            workspace_id=uuid4(),
            business_key="api-report",
            title="API report",
            status="active",
            current_version=1,
            version=1,
        )

    def _version(self, checksum: str) -> ArtifactVersionRecord:
        return ArtifactVersionRecord(
            artifact_id=self.artifact_id,
            version=1,
            object_key="test/hidden/final",
            checksum=checksum,
            size_bytes=len(self.payload),
            media_type="application/json",
            storage_status="available",
            scan_status="not_scanned",
            created_by=uuid4(),
        )

    def _evidence(self, checksum: str) -> EvidenceRecord:
        return EvidenceRecord(
            id=self.evidence_id,
            tenant_id=AUTH_TENANT_ID,
            organization_id=uuid4(),
            workspace_id=uuid4(),
            source_kind="user_upload",
            source="report.json",
            request_id="api-upload",
            service_or_model_version="gridcrew-api:0.0.0",
            data_time=None,
            checksum=checksum,
            verification_status="verified",
            verification_details={"system_verification": {"malware_scan": "not_scanned"}},
            schema_version=1,
            actor_id=uuid4(),
            correlation_id="api-artifact",
            trace_id="a" * 32,
            created_at=datetime.now(UTC),
        )


class FakeRuntime:
    async def evaluation_read_queries(self) -> EvaluationQueryService:
        raise EvaluationSourceReadUnavailable(
            "Explicit API test runtime has no original evaluation sources"
        )

    def __init__(self, *, available: bool = True, authorized: bool = True) -> None:
        self.observability = cast(ObservabilityRuntime, create_noop_observability())
        self.authentication = cast(AuthenticationRuntime, FakeAuthentication())
        self.authorization = cast(AuthorizationService, FakeAuthorization(allowed=authorized))
        self.access_control = cast(AccessControlService, object())
        self.audit = cast(AuditService, object())
        self.artifacts = cast(ArtifactService, FakeArtifacts())
        self.identity = cast(IdentityService, FakeIdentity())
        self.execution = cast(ExecutionFactService, object())
        self.tasks = cast(TaskService, object())
        self.schedules = cast(ScheduleService, object())
        self.task_commands = cast(TaskCommandService, object())
        self.platform = cast(PlatformService, FakePlatform())
        self.workforce = cast(WorkforceService, object())
        self.registry = cast(RegistryService, object())
        self.assembly_drafts = cast(AssemblyDraftService, object())
        self.knowledge = cast(KnowledgeService, object())
        self.connector_environments = cast(ConnectorEnvironmentService, object())
        self.document_source_gateway = cast(ReadOnlyDocumentGateway, object())
        self.document_sources = cast("DocumentSourceService", object())
        self.prior_fault_observations = cast(PriorFaultObservationService, object())
        self.source_registrations = cast(SourceRegistrationService, object())
        self.source_intents = cast(SourceIntentService, object())
        self.evaluation_datasets = cast(EvaluationDatasetService, object())
        self.evaluation_case_inputs = cast(EvaluationCaseInputRegistrar, object())
        self.evaluation_run_queries = cast(EvaluationRunQueryService, object())
        self.model_budget_enrollment = cast(ModelBudgetEnrollmentService, object())
        self.evaluation_suites = cast(EvaluationSuiteService, object())
        self.evaluation_candidate_plans = cast(CandidateEvaluationPlanService, object())
        self.model_calls = cast(TaskModelCallService, object())
        self.runtime_policies = cast(RuntimePolicyService, object())
        self.position_blueprints = cast(PlatformPositionService, object())
        self.available = available
        self.dependencies_called = 0

    async def dependencies(self) -> Sequence[DependencyStatus]:
        self.dependencies_called += 1
        status = ServiceStatus.OK if self.available else ServiceStatus.UNAVAILABLE
        return [
            DependencyStatus(name=DependencyName.POSTGRESQL, status=status),
            DependencyStatus(name=DependencyName.TEMPORAL, status=status),
            DependencyStatus(name=DependencyName.S3, status=status),
            DependencyStatus(name=DependencyName.OTEL, status=ServiceStatus.OK),
        ]

    async def inspect_schedule(self, record: ScheduleRecord) -> ScheduleSyncView:
        del record
        raise AssertionError("not used")

    async def inspect_execution(self, record: WorkflowExecutionRecord) -> WorkflowQueryObservation:
        del record
        raise AssertionError("not used")

    async def query_observability_metrics(self) -> tuple[PrometheusSample, ...]:
        return (
            PrometheusSample(
                name="gridcrew_http_server_requests_total",
                labels={"result": "success"},
                value=2,
            ),
        )

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult:
        del request, correlation_id, trace_id
        raise GridCrewError("GC-TEMPORAL-NOT-READY", "Temporal unavailable", status_code=503)

    async def close(self) -> None:
        pass


def settings(*, production: bool = False) -> Settings:
    overrides: dict[str, Any] = {}
    if production:
        base_url = "https://gridcrew.example"
        overrides = {
            "oidc_issuer": f"{base_url}/realms/gridcrew",
            "oidc_authorization_endpoint": f"{base_url}/oidc/auth",
            "oidc_token_endpoint": f"{base_url}/oidc/token",
            "oidc_jwks_uri": f"{base_url}/oidc/certs",
            "oidc_end_session_endpoint": f"{base_url}/oidc/logout",
            "oidc_client_secret": SecretStr("test-client-secret"),
            "api_public_base_url": base_url,
            "web_base_url": base_url,
            "cors_origins": base_url,
        }
    return Settings(
        env=Environment.PRODUCTION if production else Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://gridcrew:password@localhost/gridcrew"),
        s3_access_key=SecretStr("access"),
        s3_secret_key=SecretStr("secret"),
        **overrides,
    )


@pytest.mark.parametrize(
    ("method", "suffix", "operation"),
    [
        ("POST", "/enable", "enable"),
        ("POST", "/pause", "pause"),
        ("POST", "/resume", "resume"),
        ("DELETE", "", "delete"),
    ],
)
def test_schedule_state_routes_return_queryable_pending_receipts(
    method: str, suffix: str, operation: str
) -> None:
    schedule_id = uuid4()
    command_id = uuid4()
    calls: list[tuple[str, int, str]] = []

    class FakeSchedules:
        async def request_state_control(
            self, _subject: object, _id: object, **values: Any
        ) -> ScheduleControlReceiptRecord:
            assert _id == schedule_id
            calls.append(
                (
                    str(values["operation"]),
                    int(values["expected_version"]),
                    str(values["idempotency_key"]),
                )
            )
            return ScheduleControlReceiptRecord(
                schedule_id=schedule_id,
                command_id=command_id,
                operation=operation,
                status="pending",
                requested_version=3,
                temporal_request_id=str(command_id),
                error_code=None,
            )

        async def get_control_receipt(
            self, _subject: object, _schedule_id: object, _command_id: object
        ) -> ScheduleControlReceiptRecord:
            assert (_schedule_id, _command_id) == (schedule_id, command_id)
            return ScheduleControlReceiptRecord(
                schedule_id=schedule_id,
                command_id=command_id,
                operation=operation,
                status="acknowledged",
                requested_version=3,
                temporal_request_id=str(command_id),
                error_code=None,
            )

    runtime = FakeRuntime()
    runtime.schedules = cast(ScheduleService, FakeSchedules())
    path = f"/api/v1/schedules/{schedule_id}"
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.request(
            method,
            f"{path}{suffix}",
            headers={"Idempotency-Key": "s4-state-control"},
            json={"expected_version": 3, "reason": "Verify persisted command receipt"},
        )
        receipt = client.get(f"{path}/control-receipts/{command_id}")
        missing_key = client.request(
            method,
            f"{path}{suffix}",
            json={"expected_version": 3, "reason": "Missing key"},
        )

    assert response.status_code == 202
    assert ScheduleControlReceiptView.model_validate(response.json()).status == "pending"
    assert receipt.status_code == 200
    assert ScheduleControlReceiptView.model_validate(receipt.json()).status == "acknowledged"
    assert missing_key.status_code == 422
    assert calls == [(operation, 3, "s4-state-control")]


def test_schedule_revision_route_requires_version_and_returns_receipt() -> None:
    schedule_id = uuid4()
    command_id = uuid4()
    artifact_id = uuid4()
    calls: list[tuple[int, str]] = []

    class FakeSchedules:
        async def request_revision(
            self, _subject: object, _id: object, **values: Any
        ) -> ScheduleControlReceiptRecord:
            assert _id == schedule_id
            calls.append((int(values["expected_version"]), str(values["idempotency_key"])))
            assert values["spec"].time_zone == "Asia/Shanghai"
            assert values["task_template"].artifact_id == artifact_id
            return ScheduleControlReceiptRecord(
                schedule_id=schedule_id,
                command_id=command_id,
                operation="revise",
                status="pending",
                requested_version=2,
                temporal_request_id=str(command_id),
                error_code=None,
            )

    runtime = FakeRuntime()
    runtime.schedules = cast(ScheduleService, FakeSchedules())
    payload = {
        "expected_version": 2,
        "spec": {
            "timing": {"kind": "daily", "hour": 10, "minute": 15},
            "time_zone": "Asia/Shanghai",
        },
        "task_template": {
            "goal": "Verify a fixed artifact version",
            "risk_level": "low",
            "artifact_id": str(artifact_id),
            "artifact_version": 1,
            "expected_checksum": "a" * 64,
        },
        "reason": "Change future occurrences only",
    }
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        path = f"/api/v1/schedules/{schedule_id}/revisions"
        response = client.post(path, json=payload, headers={"Idempotency-Key": "s4-revision"})
        invalid = client.post(
            path,
            json={**payload, "expected_version": 0},
            headers={"Idempotency-Key": "s4-invalid-revision"},
        )
    assert response.status_code == 202
    assert ScheduleControlReceiptView.model_validate(response.json()).operation == "revise"
    assert invalid.status_code == 422
    assert calls == [(2, "s4-revision")]


def test_schedule_runs_route_returns_persisted_task_links() -> None:
    schedule_id = uuid4()
    task_id = uuid4()
    now = datetime.now(UTC)

    class FakeSchedules:
        async def list_runs(
            self, _subject: object, _id: object, **values: Any
        ) -> Page[ScheduleOccurrenceRecord]:
            assert _id == schedule_id
            assert values == {"limit": 1, "cursor": None}
            return Page(
                items=(
                    ScheduleOccurrenceRecord(
                        id=uuid4(),
                        schedule_id=schedule_id,
                        occurrence_key="scheduled:2026-09-24T12:00:00+00:00",
                        scheduled_at=now,
                        trigger_kind="scheduled",
                        task_id=task_id,
                        workflow_id="test-workflow",
                        run_id="test-run",
                        result="completed",
                        created_at=now,
                    ),
                ),
                total=1,
                next_cursor=None,
            )

    runtime = FakeRuntime()
    runtime.schedules = cast(ScheduleService, FakeSchedules())
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get(f"/api/v1/schedules/{schedule_id}/runs?limit=1")
    assert response.status_code == 200
    runs = ScheduleOccurrenceList.model_validate(response.json())
    assert runs.total == 1
    assert runs.items[0].task_id == task_id


def test_schedule_sync_route_checks_read_scope_before_live_inspection() -> None:
    schedule_id = uuid4()
    observed_at = datetime.now(UTC)
    calls: list[str] = []

    class FakeSchedules:
        async def get_schedule(self, _subject: object, _id: object) -> ScheduleRecord:
            assert _id == schedule_id
            calls.append("authorized")
            return cast(ScheduleRecord, SimpleNamespace(id=schedule_id))

    class SyncRuntime(FakeRuntime):
        async def inspect_schedule(self, record: ScheduleRecord) -> ScheduleSyncView:
            assert record.id == schedule_id
            calls.append("inspected")
            return ScheduleSyncView(
                schedule_id=schedule_id,
                status="drifted",
                binding_status="paused",
                temporal_status="enabled",
                binding_revision=2,
                temporal_revision=2,
                observed_at=observed_at,
                differences=["state"],
            )

    runtime = SyncRuntime()
    runtime.schedules = cast(ScheduleService, FakeSchedules())
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get(f"/api/v1/schedules/{schedule_id}/sync")
    assert response.status_code == 200
    assert ScheduleSyncView.model_validate(response.json()).differences == ["state"]
    assert calls == ["authorized", "inspected"]


@pytest.mark.parametrize("visible", [True, False])
def test_execution_route_authorizes_before_query_and_retains_the_durable_reference(
    visible: bool,
) -> None:
    task_id = uuid4()
    run_id = str(uuid4())
    observed_at = datetime.now(UTC)
    calls: list[str] = []
    record = WorkflowExecutionRecord(
        task_id=task_id,
        namespace="unit-execution",
        workflow_id="unit-workflow",
        workflow_type="DigitalEmployeeTaskWorkflow",
        task_queue="gridcrew.execution.workflow.v1",
        first_run_id=run_id,
        current_run_id=run_id,
        current_generation=1,
        worker_build_id="legacy",
        runs=(WorkflowExecutionRunRecord(1, run_id, None, "legacy", observed_at, None, None),),
    )

    class Tasks:
        async def get_execution(
            self, _subject: object, requested_id: object
        ) -> WorkflowExecutionRecord:
            assert requested_id == task_id
            calls.append("scope_checked")
            if not visible:
                raise ResourceNotFound("task not found")
            return record

    class QueryRuntime(FakeRuntime):
        async def inspect_execution(
            self, requested: WorkflowExecutionRecord
        ) -> WorkflowQueryObservation:
            assert requested == record
            calls.append("queried")
            return WorkflowQueryObservation("available", "waiting_approval", observed_at)

    runtime = QueryRuntime()
    runtime.tasks = cast(TaskService, Tasks())
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get(f"/api/v1/tasks/{task_id}/execution")
    assert response.status_code == (200 if visible else 404)
    assert calls == (["scope_checked", "queried"] if visible else ["scope_checked"])
    if visible:
        body = response.json()
        assert body["current_run_id"] == run_id
        assert body["query_status"] == "available"
        assert body["live_phase"] == "waiting_approval"
        assert body["query_observed_at"] is not None
        assert "projection_sequence" not in body


def test_schedule_manual_trigger_route_returns_persisted_receipt() -> None:
    schedule_id = uuid4()
    command_id = uuid4()
    calls: list[tuple[int, str]] = []

    class FakeSchedules:
        async def request_trigger(
            self, _subject: object, _id: object, **values: Any
        ) -> ScheduleControlReceiptRecord:
            assert _id == schedule_id
            calls.append((int(values["expected_version"]), str(values["idempotency_key"])))
            return ScheduleControlReceiptRecord(
                schedule_id=schedule_id,
                command_id=command_id,
                operation="trigger",
                status="pending",
                requested_version=3,
                temporal_request_id=str(command_id),
                error_code=None,
            )

    runtime = FakeRuntime()
    runtime.schedules = cast(ScheduleService, FakeSchedules())
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        path = f"/api/v1/schedules/{schedule_id}/trigger"
        response = client.post(
            path,
            json={"expected_version": 3, "reason": "Run a distinct manual occurrence"},
            headers={"Idempotency-Key": "manual-trigger"},
        )
        missing_key = client.post(
            path, json={"expected_version": 3, "reason": "Missing command identity"}
        )
    assert response.status_code == 202
    assert ScheduleControlReceiptView.model_validate(response.json()).operation == "trigger"
    assert missing_key.status_code == 422
    assert calls == [(3, "manual-trigger")]


def test_schedule_backfill_route_requires_bounded_window_and_identity() -> None:
    schedule_id = uuid4()
    command_id = uuid4()
    calls: list[tuple[int, str]] = []

    class FakeSchedules:
        async def request_backfill(
            self, _subject: object, _id: object, **values: Any
        ) -> ScheduleControlReceiptRecord:
            assert _id == schedule_id
            assert values["end_at"] > values["start_at"]
            calls.append((int(values["expected_version"]), str(values["idempotency_key"])))
            return ScheduleControlReceiptRecord(
                schedule_id=schedule_id,
                command_id=command_id,
                operation="backfill",
                status="pending",
                requested_version=4,
                temporal_request_id=str(command_id),
                error_code=None,
            )

    runtime = FakeRuntime()
    runtime.schedules = cast(ScheduleService, FakeSchedules())
    path = f"/api/v1/schedules/{schedule_id}/backfills"
    payload = {
        "expected_version": 4,
        "reason": "Recover one bounded window",
        "start_at": "2026-09-20T08:00:00Z",
        "end_at": "2026-09-20T08:01:00Z",
    }
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(path, json=payload, headers={"Idempotency-Key": "backfill-1"})
        missing_key = client.post(path, json=payload)
        unbounded = client.post(
            path,
            json={**payload, "end_at": "2026-09-20T07:59:00Z"},
            headers={"Idempotency-Key": "backfill-2"},
        )
    assert response.status_code == 202
    assert ScheduleControlReceiptView.model_validate(response.json()).operation == "backfill"
    assert missing_key.status_code == 422
    assert unbounded.status_code == 422
    assert calls == [(4, "backfill-1")]


def test_liveness_does_not_check_external_dependencies() -> None:
    runtime = FakeRuntime()
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get(
            "/health/live",
            headers={"X-Correlation-ID": "client-correlation", "X-Request-ID": "client-request"},
        )

    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["correlation_id"] == "client-correlation"
    assert response.headers["X-Request-ID"] == "client-request"
    assert runtime.dependencies_called == 0


def test_readiness_returns_503_when_required_dependency_is_down() -> None:
    runtime = FakeRuntime(available=False)
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get("/health/ready")
        document = client.get("/openapi.json").json()

    assert response.status_code == 503
    assert response.json()["status"] == "unavailable"
    assert runtime.dependencies_called == 1
    HealthResponse.model_validate(response.json())
    assert (
        document["paths"]["/health/ready"]["get"]["responses"]["503"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/HealthResponse"
    )


@pytest.mark.parametrize(
    ("method", "path", "status"),
    [("GET", "/api/v1/unknown", 404), ("POST", "/health/live", 405)],
)
def test_router_errors_use_uniform_envelope(method: str, path: str, status: int) -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.request(method, path, headers={"X-Correlation-ID": "router-error"})

    assert response.status_code == status
    error = ErrorEnvelope.model_validate(response.json()).error
    assert error.code == "GC-API-HTTP"
    assert error.correlation_id == "router-error"
    assert error.trace_id == response.headers["X-Trace-ID"]
    if status == 405:
        assert "GET" in response.headers["Allow"]


@pytest.mark.parametrize("status", [502, 503, 504])
def test_smoke_dependency_errors_match_documented_contract(status: int) -> None:
    class UnavailableRuntime(FakeRuntime):
        async def execute_smoke(
            self, request: SmokeRequest, *, correlation_id: str, trace_id: str
        ) -> SmokeWorkflowResult:
            raise GridCrewError("GC-TEMPORAL-TEST", "Dependency failed", status_code=status)

    with TestClient(
        create_app(settings(), runtime_override=UnavailableRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post("/api/v1/system/smoke/temporal", json={})
        document = client.get("/openapi.json").json()

    assert response.status_code == status
    ErrorEnvelope.model_validate(response.json())
    assert (
        document["paths"]["/api/v1/system/smoke/temporal"]["post"]["responses"][str(status)][
            "content"
        ]["application/json"]["schema"]["$ref"]
        == "#/components/schemas/ErrorEnvelope"
    )


def test_smoke_failure_uses_uniform_error_envelope() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/system/smoke/temporal",
            json={"fail_tool_attempts": 0},
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "GC-TEMPORAL-NOT-READY"
    assert response.json()["error"]["correlation_id"] != "unknown"


def test_validation_failure_uses_uniform_error_envelope() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/system/smoke/temporal",
            json={"fail_tool_attempts": 99},
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"
    assert "input" not in response.json()["error"]["details"]["validation"][0]


def test_production_disables_smoke_endpoint_by_default() -> None:
    with TestClient(
        create_app(settings(production=True), runtime_override=FakeRuntime()),
        headers=AUTH_HEADERS,
    ) as client:
        response = client.post("/api/v1/system/smoke/temporal", json={})

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "GC-API-SMOKE-DISABLED"


def test_system_routes_require_authentication() -> None:
    with TestClient(create_app(settings(), runtime_override=FakeRuntime())) as client:
        response = client.get("/api/v1/system/info")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "GC-AUTH-REQUIRED"
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_system_routes_require_system_diagnose_permission() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime(authorized=False)),
        headers=AUTH_HEADERS,
    ) as client:
        response = client.get("/api/v1/system/info")

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "GC-AUTHZ-DENIED"


def test_current_scope_and_observability_return_only_bounded_operational_data() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        scope = client.get("/api/v1/me/authorization-scope")
        metrics = client.get("/api/v1/system/observability/metrics")

    assert scope.status_code == 200
    assert scope.headers["Cache-Control"] == "no-store"
    assert scope.json()["action_candidates"] == ["artifact:read", "system:diagnose"]
    assert metrics.status_code == 200
    assert metrics.json()["samples"] == [
        {
            "name": "gridcrew_http_server_requests_total",
            "labels": {"result": "success"},
            "value": 2.0,
        }
    ]


def test_platform_create_organization_uses_authenticated_tenant() -> None:
    runtime = FakeRuntime()
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/organizations",
            headers={"Idempotency-Key": "create-operations"},
            json={"business_key": "operations", "name": "Operations"},
        )

    assert response.status_code == 201
    assert response.json()["tenant_id"] == str(AUTH_TENANT_ID)
    assert response.json()["business_key"] == "operations"


def test_platform_write_requires_idempotency_key() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/organizations",
            json={"business_key": "operations", "name": "Operations"},
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"


def test_platform_errors_use_the_uniform_error_envelope() -> None:
    class ConflictingPlatform(FakePlatform):
        async def create_organization(
            self, subject: object, **values: object
        ) -> OrganizationRecord:
            del subject, values
            raise VersionConflict("organization version does not match")

    runtime = FakeRuntime()
    runtime.platform = cast(PlatformService, ConflictingPlatform())
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/organizations",
            headers={"Idempotency-Key": "conflict"},
            json={"business_key": "operations", "name": "Operations"},
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "GC-CONFLICT-VERSION"


def test_artifact_upload_contract_hides_storage_keys_and_marks_scan_state() -> None:
    runtime = FakeRuntime()
    artifacts = cast(FakeArtifacts, runtime.artifacts)
    checksum = hashlib.sha256(artifacts.payload).hexdigest()
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            f"/api/v1/artifacts/{artifacts.artifact_id}/versions",
            headers={"Idempotency-Key": "api-upload"},
            files={"file": ("report.json", artifacts.payload, "application/json")},
            data={"expected_checksum": checksum},
        )

    assert response.status_code == 201
    body = response.json()
    assert body["state"] == "committed"
    assert body["artifact_version"]["scan_status"] == "not_scanned"
    assert body["evidence"]["verification_details"]["system_verification"] == {
        "malware_scan": "not_scanned"
    }
    assert "object_key" not in body["artifact_version"]
    assert "staging_key" not in body


def test_artifact_download_is_a_non_cacheable_nosniff_attachment() -> None:
    runtime = FakeRuntime()
    artifacts = cast(FakeArtifacts, runtime.artifacts)
    with TestClient(
        create_app(settings(), runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.get(f"/api/v1/artifacts/{artifacts.artifact_id}/versions/1/content")

    assert response.status_code == 200
    assert response.content == artifacts.payload
    assert response.headers["Cache-Control"] == "no-store, private"
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Content-Disposition"].startswith("attachment;")
    assert response.headers["X-Checksum-SHA256"] == hashlib.sha256(artifacts.payload).hexdigest()


def test_service_identity_create_uses_configured_issuer_and_hides_credential() -> None:
    runtime = FakeRuntime()
    identity = cast(FakeIdentity, runtime.identity)
    configured_settings = settings()
    with TestClient(
        create_app(configured_settings, runtime_override=runtime), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/service-identities",
            headers={"Idempotency-Key": "create-dispatcher"},
            json={
                "external_subject": "dispatcher@gridcrew.test",
                "business_key": "dispatcher",
                "display_name": "Dispatcher",
                "credential_ref": "vault://gridcrew/dispatcher",
                "purpose": "Dispatch approved work",
            },
        )

    assert response.status_code == 201
    assert "credential_ref" not in response.json()
    assert identity.create_values is not None
    assert identity.create_values["issuer"] == configured_settings.oidc_issuer
    assert identity.create_values["credential_ref"] == "vault://gridcrew/dispatcher"


def test_service_identity_create_rejects_client_controlled_identity_scope() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/service-identities",
            headers={"Idempotency-Key": "spoofed-service"},
            json={
                "external_subject": "spoofed",
                "business_key": "spoofed",
                "display_name": "Spoofed",
                "credential_ref": "vault://spoofed",
                "purpose": "Spoof tenant scope",
                "issuer": "https://attacker.example/issuer",
                "tenant_id": str(uuid4()),
            },
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"


def test_role_assignment_rejects_client_controlled_tenant_scope() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        response = client.post(
            "/api/v1/role-assignments",
            headers={"Idempotency-Key": "spoofed-role-assignment"},
            json={
                "principal_id": str(uuid4()),
                "role_id": str(uuid4()),
                "scope_type": "tenant",
                "tenant_id": str(uuid4()),
                "reason": "Attempt to choose an authority tenant",
            },
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "GC-API-VALIDATION"


def test_s3_command_contract_rejects_client_authority_and_unbounded_conditions() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        input_response = client.post(
            f"/api/v1/tasks/{uuid4()}/input-requests/1/revisions",
            json={
                "command_id": str(uuid4()),
                "values": {"review_context": "Reviewed", "tenant_id": str(uuid4())},
                "reason": "Supplement",
            },
        )
        approval_response = client.post(
            f"/api/v1/approvals/{uuid4()}/rounds/1/decisions",
            json={
                "command_id": str(uuid4()),
                "decision": "conditionally_approved",
                "conditions": {"expression": "true"},
                "reason": "Unbounded condition",
            },
        )
    assert input_response.status_code == 422
    assert approval_response.status_code == 422


async def test_typed_task_input_http_persists_command_then_reads_real_appended_revision() -> None:
    from gridcrew_api.app import _platform_subject
    from gridcrew_contracts import InputCommandMessage

    from tests.fixtures.m3_task_input_values import InputValueFixture

    f = await InputValueFixture().initialize("expected_size_bytes")
    runtime = FakeRuntime()
    runtime.task_commands = f.service
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: f.subject
    identity = uuid4()
    path = f"/api/v1/tasks/{f.task.id}/input-requests"
    with TestClient(app) as client:
        result = client.post(
            path + "/1/revisions",
            json={
                "command_id": str(identity),
                "values": f.values(expected_size_bytes=7).model_dump(mode="json"),
                "reason": "Synthetic typed input",
            },
        )
        assert result.status_code == 202 and result.json()["phase"] == "persisted"
        assert result.headers["cache-control"] == "no-store"
        assert client.get(path).json()["items"][0]["revisions"] == []
        outcome = await f.acceptance.accept(
            InputCommandMessage(
                tenant_id=f.task.tenant_id, task_id=f.task.id, command_id=identity, round=1
            ),
            workflow_id="same-task-workflow",
            run_id="physical-run-1",
        )
        assert outcome.phase == "completed" and outcome.input_revision is not None
        detail = client.get(path)
        assert detail.status_code == 200
        assert detail.headers["cache-control"] == "no-store"
        revision = detail.json()["items"][0]["revisions"][0]
        assert revision["values"] == f.values(expected_size_bytes=7).model_dump(mode="json")
        assert revision["input_digest"] == outcome.input_revision.input_digest


@pytest.mark.parametrize(
    "change", ["authority", "invalid_json", "wrong_field", "strict_value", "denied", "other_task"]
)
async def test_typed_task_input_http_refusals_do_not_persist_commands(change: str) -> None:
    from gridcrew_api.app import _platform_subject
    from gridcrew_persistence.models import TaskCommand

    from tests.fixtures.m3_task_input_values import InputValueFixture

    f = await InputValueFixture().initialize("expected_size_bytes")
    runtime = FakeRuntime()
    runtime.task_commands = f.service
    app = create_app(settings(), runtime_override=runtime)
    app.dependency_overrides[_platform_subject] = lambda: f.subject
    payload: dict[str, Any] = {
        "command_id": str(uuid4()),
        "values": f.values(expected_size_bytes=7).model_dump(mode="json"),
        "reason": "Synthetic typed input",
    }
    if change == "authority":
        payload["values"]["approved"] = True
    elif change == "invalid_json":
        payload["values"]["fields"][0]["value_json"] = "synthetic-private-invalid-json"
    elif change == "wrong_field":
        payload["values"]["fields"][0]["parameter"] = "unrequested"
    elif change == "strict_value":
        payload["values"]["fields"][0]["value_json"] = '"7"'
    elif change == "denied":
        f.denied = True
    identity = uuid4() if change == "other_task" else f.task.id
    with TestClient(app) as client:
        result = client.post(f"/api/v1/tasks/{identity}/input-requests/1/revisions", json=payload)
    assert result.status_code == (
        403 if change == "denied" else 404 if change == "other_task" else 422
    )
    assert "synthetic-private-invalid-json" not in result.text
    assert not f.rows.get(TaskCommand)


def test_openapi_contains_m0_m1_and_m2_s2_endpoints() -> None:
    with TestClient(
        create_app(settings(), runtime_override=FakeRuntime()), headers=AUTH_HEADERS
    ) as client:
        document = client.get("/openapi.json").json()

    assert {
        "/health/live",
        "/health/ready",
        "/auth/login",
        "/auth/callback",
        "/auth/logout",
        "/api/v1/me",
        "/api/v1/me/authorization-scope",
        "/api/v1/me/tenants",
        "/api/v1/me/selected-tenant",
        "/api/v1/tenants/{tenant_id}",
        "/api/v1/organizations",
        "/api/v1/organizations/{organization_id}",
        "/api/v1/workspaces",
        "/api/v1/workspaces/{workspace_id}",
        "/api/v1/principals",
        "/api/v1/principals/{principal_id}",
        "/api/v1/users",
        "/api/v1/users/{principal_id}",
        "/api/v1/organizations/{organization_id}/members",
        "/api/v1/organizations/{organization_id}/members/{principal_id}",
        "/api/v1/workspaces/{workspace_id}/members",
        "/api/v1/workspaces/{workspace_id}/members/{principal_id}",
        "/api/v1/service-identities",
        "/api/v1/service-identities/{service_identity_id}",
        "/api/v1/access-roles",
        "/api/v1/access-roles/{role_id}",
        "/api/v1/permission-policies",
        "/api/v1/permission-policies/{policy_id}",
        "/api/v1/permission-policies/{policy_id}/versions",
        "/api/v1/role-assignments",
        "/api/v1/role-assignments/{assignment_id}",
        "/api/v1/position-templates",
        "/api/v1/position-templates/{template_id}",
        "/api/v1/position-templates/{template_id}/versions",
        "/api/v1/positions",
        "/api/v1/positions/{position_id}",
        "/api/v1/digital-employees",
        "/api/v1/digital-employees/{employee_id}",
        "/api/v1/employee-releases",
        "/api/v1/employee-releases/acceptance-imports",
        "/api/v1/employee-releases/{release_id}",
        "/api/v1/tasks",
        "/api/v1/tasks/{task_id}",
        "/api/v1/tasks/{task_id}/execution",
        "/api/v1/tasks/{task_id}/model-calls",
        "/api/v1/tasks/{task_id}/model-calls/{call_id}/receipts",
        "/api/v1/tasks/{task_id}/input-requests",
        "/api/v1/tasks/{task_id}/input-requests/{round}/revisions",
        "/api/v1/tasks/{task_id}/commands/{command_id}/receipt",
        "/api/v1/approvals",
        "/api/v1/approvals/{approval_id}",
        "/api/v1/approvals/{approval_id}/rounds/{round}/decisions",
        "/api/v1/artifacts",
        "/api/v1/artifacts/{artifact_id}",
        "/api/v1/artifacts/{artifact_id}/versions",
        "/api/v1/artifacts/{artifact_id}/versions/{version}/content",
        "/api/v1/evidence",
        "/api/v1/evidence/{evidence_id}",
        "/api/v1/artifact-evidence-links",
        "/api/v1/artifact-evidence-links/{link_id}",
        "/api/v1/audit-events",
        "/api/v1/audit-events/{audit_event_id}",
        "/api/v1/system/info",
        "/api/v1/system/observability/metrics",
        "/api/v1/system/dependencies",
        "/api/v1/system/smoke/temporal",
    }.issubset(document["paths"])
    schemas = document["components"]["schemas"]
    assert {
        "CommandReceiptView",
        "SubmitInputRevisionRequest",
        "SubmitApprovalDecisionRequest",
    } <= set(schemas)
    assert {
        "CurrentPrincipal",
        "CurrentAuthorizationScope",
        "EmployeeReleaseList",
        "EmployeeReleaseView",
        "ErrorEnvelope",
        "EventEnvelope",
        "HealthResponse",
        "ImportAcceptanceEmployeeReleaseRequest",
        "LogoutResult",
        "MetricSampleView",
        "ObservabilitySnapshot",
        "PrincipalView",
        "AccessRoleView",
        "PermissionPolicyView",
        "PolicyVersionView",
        "PositionTemplateView",
        "PositionTemplateVersionView",
        "PositionView",
        "DigitalEmployeeView",
        "AuditEventView",
        "ArtifactEvidenceLinkView",
        "ArtifactUploadView",
        "ArtifactVersionView",
        "ArtifactView",
        "EvidenceView",
        "RoleAssignmentView",
        "ScopedMembershipView",
        "ServiceIdentityView",
        "SmokeWorkflowResult",
        "TenantAccess",
    }.issubset(schemas)
    assert set(document["paths"]["/api/v1/audit-events"]) == {"get"}
    assert set(document["paths"]["/api/v1/audit-events/{audit_event_id}"]) == {"get"}
    assert (
        document["paths"]["/api/v1/system/smoke/temporal"]["post"]["responses"]["422"]["content"][
            "application/json"
        ]["schema"]["$ref"]
        == "#/components/schemas/ErrorEnvelope"
    )
