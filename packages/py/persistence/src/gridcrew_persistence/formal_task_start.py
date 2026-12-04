"""Current formal start authorization, followed by the original Temporal Task transport."""

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
    StartDispatch,
)
from gridcrew_application.dispatch import AssembledTaskStartQualification
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.policy import Action
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.release_use import ReleasePurpose
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.formal_task_sources import (
    formal_task_start_source,
    read_formal_task_binding,
)
from gridcrew_persistence.models import EmployeeRelease, Principal, Task


class SqlFormalTaskStartQualification:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        execution: ExecutionFactService,
        humans: TaskHumanAssignmentValidator,
    ) -> None:
        self.sessions, self.authorization, self.execution, self.humans = (
            sessions,
            authorization,
            execution,
            humans,
        )

    async def require_current(self, dispatch: StartDispatch) -> None:
        async with self.sessions() as session:
            task = await session.get(Task, dispatch.task_id)
            release = await session.get(EmployeeRelease, task.employee_release_id) if task else None
            if (
                task is None
                or release is None
                or (
                    task.tenant_id,
                    task.requester_principal_id,
                    task.organization_id,
                    task.workspace_id,
                )
                != (
                    dispatch.tenant_id,
                    dispatch.actor_id,
                    dispatch.organization_id,
                    dispatch.workspace_id,
                )
            ):
                raise InvalidMutation("Formal dispatch differs from its original Task requester")
            doc = await read_formal_task_binding(session, task)
            await formal_task_start_source(session, task, release)
            actor = await session.get(Principal, doc.execution_principal_id)
            if actor is None or (actor.actor_type, actor.status) != ("digital_employee", "active"):
                raise AuthorizationDenied("Formal Task employee identity is unavailable")
        requester = AuthorizationSubject(
            dispatch.actor_id,
            dispatch.actor_type,
            AuthenticationMethod.TRUSTED_SYSTEM,
            dispatch.tenant_id,
            "formal-task-dispatch",
            str(dispatch.payload["correlation_id"]),
            str(dispatch.payload["trace_id"]),
        )
        scope = ResourceScope(dispatch.tenant_id, dispatch.organization_id, dispatch.workspace_id)
        for action, kind, identity, attributes in (
            (Action.TASK_CREATE, "task", task.id, ResourceAttributes(task.owner_principal_id)),
            (
                Action.EMPLOYEE_RELEASE_READ,
                "employee_release",
                release.id,
                ResourceAttributes(doc.owner_principal_id, release.status),
            ),
            *(
                (action, "artifact", ref.artifact_id, ResourceAttributes(status="active"))
                for ref in (doc.request.goal_input, *doc.request.sources)
                for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD)
            ),
        ):
            context, decision = await self.authorization.authorize(
                principal_id=requester.principal_id,
                actor_type=requester.actor_type,
                authentication_method=requester.authentication_method,
                tenant_id=requester.tenant_id,
                request=AuthorizationRequest(action.value, kind, identity, scope),
                resource=attributes,
                source_fingerprint=requester.source_fingerprint,
                correlation_id=requester.correlation_id,
                trace_id=requester.trace_id,
            )
            if (
                context is None
                or not decision.allowed
                or (context.principal_id, context.tenant_id, context.actor_type)
                != (requester.principal_id, requester.tenant_id, requester.actor_type)
            ):
                raise AuthorizationDenied(
                    "Formal Task requester no longer has scoped source rights"
                )
        subject = AuthorizationSubject(
            doc.execution_principal_id,
            ActorType.DIGITAL_EMPLOYEE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            dispatch.tenant_id,
            "formal-task-execution",
            requester.correlation_id,
            requester.trace_id,
        )
        qualified = await self.execution.resolve_employee_release(
            subject,
            release.id,
            employee_id=doc.employee_id,
            purpose=ReleasePurpose.FORMAL,
            organization_id=dispatch.organization_id,
            workspace_id=dispatch.workspace_id,
            evaluation_context_id=None,
            task_id=task.id,
        )
        if qualified.checksum != dispatch.release_checksum:
            raise InvalidMutation("Formal Task original release changed before native start")
        r = doc.request
        if r.require_approval:
            assert r.approver_principal_id is not None
            await self.humans.require(
                requester,
                TaskAgentHumanAssignment(
                    approver_principal_id=r.approver_principal_id,
                    escalation_principal_id=r.escalation_principal_id,
                ),
                scope=scope,
                release_id=release.id,
                owner_principal_id=task.owner_principal_id,
                execution_principal_id=doc.execution_principal_id,
                employee_principal_id=doc.execution_principal_id,
            )


class SqlAssembledTaskStartQualification:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        evaluation: AssembledTaskStartQualification,
        formal: AssembledTaskStartQualification,
        *,
        sandbox: AssembledTaskStartQualification | None = None,
    ) -> None:
        self.sessions, self.evaluation, self.formal = sessions, evaluation, formal
        self.sandbox = sandbox

    async def require_current(self, dispatch: StartDispatch) -> None:
        async with self.sessions() as session:
            task = await session.get(Task, dispatch.task_id)
            if task is None or task.tenant_id != dispatch.tenant_id:
                raise InvalidMutation("Assembled dispatch has no original Task")
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        if manifest.purpose == "formal":
            await self.formal.require_current(dispatch)
        elif manifest.purpose == "evaluation":
            await self.evaluation.require_current(dispatch)
        elif manifest.purpose == "sandbox" and self.sandbox is not None:
            await self.sandbox.require_current(dispatch)
        else:
            raise InvalidMutation("Assembled Task has no supported server-bound execution purpose")
