"""Current formal Schedule eligibility for the existing API and native Dispatcher."""

from dataclasses import replace
from uuid import UUID

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    IdentityService,
    InvalidMutation,
    ResourceScope,
)
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.formal_tasks import FormalTaskService
from gridcrew_application.policy import Action, AuthorizationService, AuthorizationSnapshot
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.schedules import ScheduleRecord
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind
from gridcrew_domain.release_use import ReleasePurpose
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.execution import SqlExecutionFactStore
from gridcrew_persistence.formal_schedule_sources import (
    read_formal_schedule_revision,
    require_current_schedule_source,
)
from gridcrew_persistence.formal_tasks import SqlFormalTasks
from gridcrew_persistence.identity import SqlIdentityStore
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from gridcrew_persistence.schedules import ScheduleCreateCommand, SqlScheduleStore


class SqlFormalScheduleControls:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        execution: ExecutionFactService,
        policies: RuntimePolicyService,
        humans: TaskHumanAssignmentValidator,
    ) -> None:
        self.sessions, self.authorization, self.execution = sessions, authorization, execution
        self.policies, self.humans = policies, humans
        self.sources = SqlFormalTasks(sessions, authorization)

    async def permissions(self, subject: AuthorizationSubject) -> AuthorizationSnapshot:
        snapshot = await self.authorization.load_trusted_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None or (
            snapshot.context.tenant_id,
            snapshot.context.principal_id,
            snapshot.context.actor_type,
            snapshot.context.authentication_method,
        ) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Formal Schedule requires its current original identity")
        return snapshot

    async def require_service(
        self, subject: AuthorizationSubject, schedule: UUID, revision: int
    ) -> None:
        async with self.sessions() as session:
            doc = await read_formal_schedule_revision(
                session, subject.tenant_id, schedule, revision
            )
            await require_current_schedule_source(session, subject.tenant_id, schedule, revision)
            source = await self.sources._source(
                session, subject.tenant_id, doc.request, schedule=doc
            )
        service = replace(
            subject,
            principal_id=doc.service_principal_id,
            actor_type=ActorType.SERVICE,
            authentication_method=AuthenticationMethod.SERVICE_BEARER,
            source_fingerprint=f"formal-schedule-control:{schedule}",
        )
        permissions = await self.permissions(service)
        e, c = source.employee, source.candidate
        scope = ResourceScope(subject.tenant_id, e.organization_id, doc.request.workspace_id)
        for action, kind, identity, owner, status in (
            (Action.TASK_CREATE, "task", None, e.owner_principal_id, "active"),
            (
                Action.DIGITAL_EMPLOYEE_READ,
                "digital_employee",
                e.id,
                e.owner_principal_id,
                e.status,
            ),
            (
                Action.EMPLOYEE_RELEASE_READ,
                "employee_release",
                doc.request.employee_release_id,
                e.owner_principal_id,
                c.status,
            ),
            *(
                (a, "artifact", item.reference.artifact_id, item.created_by, "active")
                for item in source.inputs
                for a in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD)
            ),
        ):
            FormalTaskService.require(permissions, action, kind, identity, scope, owner, status)
        await self.execution.resolve_employee_release(
            service,
            doc.request.employee_release_id,
            employee_id=e.id,
            purpose=ReleasePurpose.FORMAL,
            organization_id=e.organization_id,
            workspace_id=doc.request.workspace_id,
            evaluation_context_id=None,
            schedule_id=schedule,
            schedule_revision=revision,
        )
        ref = c.receipt.snapshot.content.model_policy
        if ref is None:
            raise InvalidMutation("Formal Schedule has no fixed model policy")
        employee = replace(
            service,
            principal_id=e.principal_id,
            actor_type=ActorType.DIGITAL_EMPLOYEE,
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
        )
        employee_permissions = await self.permissions(employee)
        policy = await self.policies.get_version(
            employee, AssetKind.MODEL_POLICY, ref.object_id, ref.version
        )
        if policy.checksum != ref.checksum or not isinstance(
            policy.snapshot.definition, ModelPolicyDefinition
        ):
            raise InvalidMutation("Formal Schedule model policy differs from its frozen source")
        if doc.request.require_approval:
            assert doc.request.approver_principal_id is not None
            await self.humans.require(
                service,
                TaskAgentHumanAssignment(
                    approver_principal_id=doc.request.approver_principal_id,
                    escalation_principal_id=doc.request.escalation_principal_id,
                ),
                scope=scope,
                release_id=doc.request.employee_release_id,
                owner_principal_id=e.owner_principal_id,
                execution_principal_id=e.principal_id,
                employee_principal_id=e.principal_id,
            )
        if await self.permissions(service) != permissions:
            raise AuthorizationDenied("Formal Schedule current source permissions changed")
        if await self.permissions(employee) != employee_permissions:
            raise AuthorizationDenied("Formal Schedule employee policy permissions changed")

    async def require(self, subject: AuthorizationSubject, record: ScheduleRecord) -> None:
        await self.require_service(subject, record.id, record.current_revision)

    async def require_create(self, command: ScheduleCreateCommand) -> None:
        if (
            command.actor_id is None
            or command.actor_type is None
            or command.authentication_method is None
        ):
            raise InvalidMutation("Formal Schedule has no original actual creation actor")
        subject = AuthorizationSubject(
            command.actor_id,
            ActorType(command.actor_type),
            AuthenticationMethod(command.authentication_method),
            command.tenant_id,
            "formal-schedule-create-dispatch",
            command.correlation_id,
            command.trace_id,
        )
        record = await SqlScheduleStore(self.sessions).get_schedule(
            command.tenant_id, command.schedule_id
        )
        if record is None:
            raise InvalidMutation("Formal Schedule original creation record is unavailable")
        permissions = await self.permissions(subject)
        FormalTaskService.require(
            permissions,
            Action.SCHEDULE_MANAGE,
            "schedule",
            record.id,
            ResourceScope(record.tenant_id, record.organization_id, record.workspace_id),
            record.owner_principal_id,
            record.status,
        )
        await self.require_service(subject, record.id, command.revision)
        if await self.permissions(subject) != permissions:
            raise AuthorizationDenied("Formal Schedule creation actor permissions changed")


def compose_schedule_controls(
    engine: AsyncEngine,
    authorization: AuthorizationService,
    catalog: DeploymentCatalog,
    *,
    environment: str,
) -> SqlFormalScheduleControls:
    return SqlFormalScheduleControls(
        async_sessionmaker(engine, expire_on_commit=False),
        authorization,
        ExecutionFactService(
            authorization,
            SqlExecutionFactStore.from_engine(engine),
            environment=environment,
            deployment_catalog=catalog,
        ),
        RuntimePolicyService(authorization, SqlRuntimePolicyStore.from_engine(engine)),
        TaskHumanAssignmentValidator(
            authorization, IdentityService(authorization, SqlIdentityStore.from_engine(engine))
        ),
    )
