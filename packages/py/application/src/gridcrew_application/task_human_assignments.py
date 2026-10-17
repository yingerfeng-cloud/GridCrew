"""Check existing human identities and rights without granting roles or acting as them."""

from uuid import UUID

from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_domain import ActorType

from gridcrew_application.authorization import (
    AuthenticationMethod,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.identity import IdentityService, PrincipalRecord
from gridcrew_application.platform import AuthorizationDenied, AuthorizationSubject
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    ResourceAttributes,
)


class TaskHumanAssignmentValidator:
    def __init__(self, authorization: AuthorizationService, identity: IdentityService) -> None:
        self.authorization, self.identity = authorization, identity

    async def require(
        self,
        subject: AuthorizationSubject,
        assignment: TaskAgentHumanAssignment,
        *,
        scope: ResourceScope,
        release_id: UUID,
        owner_principal_id: UUID,
        execution_principal_id: UUID,
        employee_principal_id: UUID,
    ) -> tuple[str, ...]:
        assignment = TaskAgentHumanAssignment.model_validate(assignment.model_dump())
        identities = [assignment.approver_principal_id]
        if assignment.escalation_principal_id is not None:
            identities.append(assignment.escalation_principal_id)
        if (
            scope.tenant_id != subject.tenant_id
            or scope.organization_id is None
            or scope.workspace_id is None
            or any(
                identity
                in {
                    subject.principal_id,
                    execution_principal_id,
                    employee_principal_id,
                }
                for identity in identities
            )
        ):
            raise AuthorizationDenied("Approval assignment requires independent scoped humans")
        versions: set[str] = set()
        original: dict[UUID, PrincipalRecord] = {}
        for identity in identities:
            person = await self.identity.get_principal(subject, identity)
            if (
                person.id != identity
                or person.actor_type != "human"
                or person.status != "active"
                or person.membership_status != "active"
            ):
                raise AuthorizationDenied("Assigned human or tenant membership is unavailable")
            original[identity] = person
            # Future approval IDs do not exist here. This is only a scope/owner rights
            # check; actual Task/Approval/source authorization is repeated at use.
            for action, kind, resource_id, attributes in (
                (Action.TASK_READ, "task", None, ResourceAttributes(owner_principal_id)),
                (Action.APPROVAL_READ, "approval", None, ResourceAttributes(owner_principal_id)),
                (Action.APPROVAL_DECIDE, "approval", None, ResourceAttributes(owner_principal_id)),
                (
                    Action.EMPLOYEE_RELEASE_READ,
                    "employee_release",
                    release_id,
                    ResourceAttributes(),
                ),
            ):
                context, decision = await self.authorization.authorize(
                    principal_id=identity,
                    actor_type=ActorType.HUMAN,
                    authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                    tenant_id=subject.tenant_id,
                    request=AuthorizationRequest(action.value, kind, resource_id, scope),
                    resource=attributes,
                    source_fingerprint="internal:human-assignment-check",
                    correlation_id=subject.correlation_id,
                    trace_id=subject.trace_id,
                )
                if (
                    context is None
                    or not decision.allowed
                    or (context.tenant_id, context.principal_id, context.actor_type)
                    != (subject.tenant_id, identity, ActorType.HUMAN)
                ):
                    raise AuthorizationDenied("Assigned human lacks current scoped approval rights")
                versions.update((*context.policy_versions, *decision.policy_versions))
        for identity, person in original.items():
            if await self.identity.get_principal(subject, identity) != person:
                raise AuthorizationDenied("Assigned human changed during the rights check")
        return tuple(sorted(versions))
