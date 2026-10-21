"""Create formal Tasks through current scoped authority and atomic source selection."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import AssetScopeContract, PayloadReference
from gridcrew_contracts.employee_activations import EmployeeWorkspaceActivationView
from gridcrew_contracts.employee_assembly import AssemblyCandidateHistoryView
from gridcrew_contracts.formal_schedules import FormalScheduleRevisionDocument
from gridcrew_contracts.formal_tasks import (
    CreateFormalTaskRequest,
    FormalTaskBindingDocument,
    FormalTaskTarget,
    FormalTaskTargetList,
    formal_task_identity,
)
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.release_use import ReleasePurpose

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    PlatformService,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
    TaskRecord,
    TaskService,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.model_input_exports import classify_model_input
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_application.policy import Action, AuthorizationSnapshot, evaluate
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_application.workforce import DigitalEmployeeRecord

CREATION_SECONDS = 90


class FormalTaskUnavailable(PlatformApplicationError):
    code = "GC-FORMAL-TASK-UNAVAILABLE"
    status_code = 503


@dataclass(frozen=True, slots=True)
class FormalTaskInput:
    reference: PayloadReference
    created_by: UUID
    size_bytes: int
    media_type: str


@dataclass(frozen=True, slots=True)
class FormalTaskSource:
    employee: DigitalEmployeeRecord
    candidate: AssemblyCandidateHistoryView
    activation: EmployeeWorkspaceActivationView
    inputs: tuple[FormalTaskInput, ...]


@dataclass(frozen=True, slots=True)
class FormalTaskAuthorization:
    context: ActorContext
    model_policy: ModelPolicyDefinition


@dataclass(frozen=True, slots=True)
class FormalTaskTargetHeader:
    employee: DigitalEmployeeRecord
    activation: EmployeeWorkspaceActivationView
    release_version: int
    release_checksum: str


class FormalTaskStore(Protocol):
    async def target_headers(
        self, tenant: UUID, workspace: UUID, *, limit: int, after: UUID | None
    ) -> tuple[FormalTaskTargetHeader, ...]: ...
    async def verify_target(self, header: FormalTaskTargetHeader) -> None: ...
    async def target(
        self, tenant: UUID, employee: UUID, workspace: UUID
    ) -> DigitalEmployeeRecord | None: ...
    async def source(self, tenant: UUID, request: CreateFormalTaskRequest) -> FormalTaskSource: ...
    async def existing(
        self, tenant: UUID, task: UUID
    ) -> tuple[TaskRecord, FormalTaskBindingDocument] | None: ...
    async def create(
        self,
        subject: AuthorizationSubject,
        task_id: UUID,
        request: CreateFormalTaskRequest,
        source: FormalTaskSource,
        authority: FormalTaskAuthorization,
        key: str,
        verify_current: Callable[[], Awaitable[FormalTaskAuthorization]],
    ) -> TaskRecord: ...


class FormalTaskService:
    def __init__(
        self,
        authorization: AuthorizationService,
        tasks: TaskService,
        execution: ExecutionFactService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
        humans: TaskHumanAssignmentValidator,
        platform: PlatformService,
        store: FormalTaskStore,
    ) -> None:
        self.authorization, self.tasks, self.execution = authorization, tasks, execution
        self.policies, self.artifacts, self.humans, self.store = policies, artifacts, humans, store
        self.platform = platform

    async def permissions(self, subject: AuthorizationSubject) -> AuthorizationSnapshot:
        value = await self.authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if value is None or (
            value.context.tenant_id,
            value.context.principal_id,
            value.context.actor_type,
            value.context.authentication_method,
        ) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Formal Task requires the current original requester")
        return value

    @staticmethod
    def require(
        permissions: AuthorizationSnapshot,
        action: Action,
        kind: str,
        identity: UUID | None,
        scope: ResourceScope,
        owner: UUID | None,
        status: str | None = "active",
    ) -> None:
        if not evaluate(
            permissions,
            AuthorizationRequest(action.value, kind, identity, scope),
            ResourceAttributes(owner, status),
        ).allowed:
            raise AuthorizationDenied("Formal Task requires every current scoped source permission")

    async def targets(
        self,
        subject: AuthorizationSubject,
        workspace_id: UUID,
        *,
        limit: int = 25,
        cursor: UUID | None = None,
        selection_action: Action = Action.TASK_CREATE,
    ) -> FormalTaskTargetList:
        if subject.actor_type not in {ActorType.HUMAN, ActorType.SERVICE}:
            raise AuthorizationDenied("Formal Task targets require a supported requester")
        if selection_action not in {Action.TASK_CREATE, Action.SCHEDULE_MANAGE}:
            raise InvalidMutation("Formal target selection requires its actual creation action")
        if not 1 <= limit <= 100:
            raise InvalidMutation("Formal Task target page must contain 1 to 100 entries")
        workspace = await self.platform.get_workspace(subject, workspace_id)
        permissions = await self.permissions(subject)
        scope = ResourceScope(subject.tenant_id, workspace.organization_id, workspace_id)
        headers = await self.store.target_headers(
            subject.tenant_id, workspace_id, limit=limit + 1, after=cursor
        )
        items = []
        for h in headers[:limit]:
            e, a = h.employee, h.activation
            requests = (
                (
                    selection_action,
                    "task" if selection_action is Action.TASK_CREATE else "schedule",
                    None,
                    "active" if selection_action is Action.TASK_CREATE else None,
                ),
                (Action.DIGITAL_EMPLOYEE_READ, "digital_employee", e.id, e.status),
                (Action.EMPLOYEE_RELEASE_READ, "employee_release", a.release_id, "executable"),
            )
            if not all(
                evaluate(
                    permissions,
                    AuthorizationRequest(action.value, kind, identity, scope),
                    ResourceAttributes(e.owner_principal_id, status),
                ).allowed
                for action, kind, identity, status in requests
            ):
                continue
            await self.store.verify_target(h)
            qualified = await self.execution.resolve_employee_release(
                subject,
                a.release_id,
                employee_id=e.id,
                purpose=ReleasePurpose.FORMAL,
                organization_id=workspace.organization_id,
                workspace_id=workspace_id,
                evaluation_context_id=None,
            )
            if qualified.checksum != h.release_checksum:
                raise InvalidMutation("Formal Task target changed during the current read")
            items.append(
                FormalTaskTarget(
                    employee_id=e.id,
                    employee_name=e.display_name,
                    employee_key=e.business_key,
                    employee_version=e.version,
                    employee_release_id=a.release_id,
                    release_version=h.release_version,
                    release_checksum=h.release_checksum,
                    activation_revision=a.revision,
                )
            )
        if await self.permissions(subject) != permissions:
            raise AuthorizationDenied("Formal Task target permissions changed during the read")
        if await self.platform.get_workspace(subject, workspace_id) != workspace:
            raise InvalidMutation("Formal Task target workspace changed during the read")
        return FormalTaskTargetList(
            scope=AssetScopeContract(
                tenant_id=subject.tenant_id,
                organization_id=workspace.organization_id,
                workspace_id=workspace_id,
            ),
            items=tuple(items),
            next_cursor=headers[limit - 1].employee.id if len(headers) > limit else None,
        )

    async def create(
        self, subject: AuthorizationSubject, request: CreateFormalTaskRequest, key: str
    ) -> TaskRecord:
        try:
            async with asyncio.timeout(CREATION_SECONDS):
                return await self._create(subject, request, key)
        except TimeoutError as error:
            raise FormalTaskUnavailable(
                "Formal Task outcome is unavailable; retry the same original request and key"
            ) from error

    async def _create(
        self, subject: AuthorizationSubject, request: CreateFormalTaskRequest, key: str
    ) -> TaskRecord:
        request = CreateFormalTaskRequest.model_validate(request.model_dump())
        if subject.actor_type not in {ActorType.HUMAN, ActorType.SERVICE}:
            raise AuthorizationDenied(
                "Formal Task creation requires a supported requester identity"
            )
        if not key or key != key.strip() or len(key) > 128:
            raise InvalidMutation("Formal Task requires a bounded stable Idempotency-Key")
        task_id = formal_task_identity(subject.tenant_id, subject.principal_id, key)
        await self.permissions(subject)
        old = await self.store.existing(subject.tenant_id, task_id)
        if old is not None:
            task, binding = old
            if (
                binding.requested_by != subject.principal_id
                or binding.request_checksum != payload_checksum(request.model_dump(mode="json"))
                or binding.request != request
            ):
                raise IdempotencyConflict("Formal Task key already has different original inputs")
            # This confirms a past committed request; it does not issue another execution.
            await self.tasks.get_task(subject, task.id)
            self.require(
                await self.permissions(subject),
                Action.TASK_CREATE,
                "task",
                task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
                task.owner_principal_id,
            )
            return task
        # Resolve real target scopes and authorize their headers before detailed
        # selection/input errors can reveal another organization's configuration.
        await self.platform.get_workspace(subject, request.workspace_id)
        target = await self.store.target(
            subject.tenant_id, request.employee_id, request.workspace_id
        )
        if target is None:
            raise ResourceNotFound("Formal Task target is unavailable in its actual workspace")
        permissions = await self.permissions(subject)
        scope = ResourceScope(subject.tenant_id, target.organization_id, request.workspace_id)
        for action, kind, identity in (
            (Action.TASK_CREATE, "task", task_id),
            (Action.DIGITAL_EMPLOYEE_READ, "digital_employee", target.id),
        ):
            self.require(
                permissions,
                action,
                kind,
                identity,
                scope,
                target.owner_principal_id,
                target.status,
            )
        source = await self.store.source(subject.tenant_id, request)

        async def verify() -> FormalTaskAuthorization:
            return await self.qualify(subject, task_id, request, source)

        authority = await verify()
        return await self.store.create(subject, task_id, request, source, authority, key, verify)

    async def qualify(
        self,
        subject: AuthorizationSubject,
        task_id: UUID,
        request: CreateFormalTaskRequest,
        source: FormalTaskSource,
    ) -> FormalTaskAuthorization:
        return await self.qualify_selection(subject, task_id, request, source, Action.TASK_CREATE)

    async def qualify_selection(
        self,
        subject: AuthorizationSubject,
        resource_id: UUID | None,
        request: CreateFormalTaskRequest,
        source: FormalTaskSource,
        action: Action,
        *,
        schedule: FormalScheduleRevisionDocument | None = None,
        selection_status: str | None = "active",
    ) -> FormalTaskAuthorization:
        """Qualify an exact new selection under the actual server-side use case."""
        if action not in {Action.TASK_CREATE, Action.SCHEDULE_MANAGE}:
            raise InvalidMutation("Formal source selection requires a supported creation action")
        permissions = await self.permissions(subject)
        e, c, a = source.employee, source.candidate, source.activation
        scope = ResourceScope(subject.tenant_id, e.organization_id, request.workspace_id)
        current_employee = await self.store.target(subject.tenant_id, e.id, request.workspace_id)
        workspace = await self.platform.get_workspace(subject, request.workspace_id)
        if current_employee != e or (
            workspace.tenant_id,
            workspace.organization_id,
            workspace.id,
            workspace.status,
        ) != (subject.tenant_id, e.organization_id, request.workspace_id, "active"):
            raise InvalidMutation("Formal Task current employee or workspace changed")
        if (
            (e.tenant_id, e.id, e.status) != (subject.tenant_id, request.employee_id, "active")
            or e.organization_id is None
            or (a.release_id, a.revision, a.enabled)
            != (request.employee_release_id, request.activation_revision, True)
            or c.receipt.checksum != request.release_checksum
            or c.publication_id is None
            or c.evaluation_gate_decision != "passed"
            or c.status != "executable"
        ):
            raise InvalidMutation("Formal Task selection is not its exact active published version")
        for required_action, kind, identity, status in (
            (
                action,
                "schedule" if action is Action.SCHEDULE_MANAGE else "task",
                resource_id,
                selection_status,
            ),
            (Action.DIGITAL_EMPLOYEE_READ, "digital_employee", e.id, e.status),
            (Action.EMPLOYEE_RELEASE_READ, "employee_release", c.receipt.release_id, c.status),
        ):
            self.require(
                permissions, required_action, kind, identity, scope, e.owner_principal_id, status
            )
        qualified = await self.execution.resolve_employee_release(
            subject,
            request.employee_release_id,
            employee_id=e.id,
            purpose=ReleasePurpose.FORMAL,
            organization_id=e.organization_id,
            workspace_id=request.workspace_id,
            evaluation_context_id=None,
            schedule_id=schedule.schedule_id if schedule is not None else None,
            schedule_revision=schedule.revision if schedule is not None else None,
        )
        if qualified.checksum != request.release_checksum:
            raise InvalidMutation("Formal Task release changed during qualification")
        ref = c.receipt.snapshot.content.model_policy
        if ref is None:
            raise InvalidMutation("Formal Task has no frozen model policy")
        execution_subject = AuthorizationSubject(
            e.principal_id,
            ActorType.DIGITAL_EMPLOYEE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            subject.tenant_id,
            (
                f"formal-task-policy:{resource_id}"
                if action is Action.TASK_CREATE and resource_id is not None
                else f"formal-schedule-policy:{resource_id or request.employee_release_id}"
            ),
            subject.correlation_id,
            subject.trace_id,
            subject.trace_parent,
        )
        execution_permissions = await self.permissions(execution_subject)
        policy = await self.policies.get_version(
            execution_subject, AssetKind.MODEL_POLICY, ref.object_id, ref.version
        )
        if policy.checksum != ref.checksum or not isinstance(
            policy.snapshot.definition, ModelPolicyDefinition
        ):
            raise InvalidMutation("Formal Task model policy differs from its frozen source")
        for index, item in enumerate(source.inputs):
            r = item.reference
            artifact = await self.artifacts.get_artifact(subject, r.artifact_id)
            if (
                artifact.tenant_id,
                artifact.organization_id,
                artifact.workspace_id,
                artifact.status,
            ) != (subject.tenant_id, e.organization_id, request.workspace_id, "active"):
                raise InvalidMutation("Formal Task input is outside its exact execution scope")
            data = await self.artifacts.download_bounded(
                subject, r.artifact_id, r.artifact_version, max_bytes=65536
            )
            classified = classify_model_input(data)
            if (
                data.checksum != r.checksum
                or (
                    index == 0
                    and (classified.kind != "case_input" or classified.case_goal != request.goal)
                )
                or (index > 0 and classified.kind != "source_fixture")
            ):
                raise InvalidMutation("Formal Task inputs must be approved non-sensitive originals")
        if request.require_approval:
            assert request.approver_principal_id is not None
            await self.humans.require(
                subject,
                TaskAgentHumanAssignment(
                    approver_principal_id=request.approver_principal_id,
                    escalation_principal_id=request.escalation_principal_id,
                ),
                scope=scope,
                release_id=request.employee_release_id,
                owner_principal_id=e.owner_principal_id,
                execution_principal_id=e.principal_id,
                employee_principal_id=e.principal_id,
            )
        if await self.permissions(subject) != permissions:
            raise AuthorizationDenied("Formal Task source permissions changed during qualification")
        if await self.permissions(execution_subject) != execution_permissions:
            raise AuthorizationDenied("Formal Task employee policy permissions changed")
        return FormalTaskAuthorization(
            replace(
                permissions.context,
                trace_parent=subject.trace_parent,
                policy_versions=tuple(
                    sorted(
                        set(
                            (
                                *permissions.context.policy_versions,
                                *execution_permissions.context.policy_versions,
                            )
                        )
                    )
                ),
            ),
            policy.snapshot.definition,
        )
