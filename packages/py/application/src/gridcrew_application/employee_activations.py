"""Current-authority atomic configuration of published employee releases and spaces."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Literal, Protocol
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_contracts.employee_activations import (
    ActivationAction,
    ChangeEmployeeWorkspaceActivations,
    DisableEmployeeRequest,
    EmployeeActivationReceipt,
    EmployeeWorkspaceActivations,
    EmployeeWorkspaceActivationView,
    RevokeEmployeeReleaseRequest,
)
from gridcrew_contracts.employee_assembly import AssemblyCandidateHistoryView
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
    VersionConflict,
)
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.employee_publications import require_current_candidate_dependencies
from gridcrew_application.platform import PlatformApplicationError
from gridcrew_application.policy import Action, AuthorizationSnapshot, evaluate
from gridcrew_application.workforce import DigitalEmployeeRecord, WorkforceService

NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/m3/employee-activation-operation/v1")
CONFIGURATION_SECONDS = 90
PositiveAction = Literal["activate", "rollout", "rollback"]
GovernanceRequest = (
    ChangeEmployeeWorkspaceActivations | DisableEmployeeRequest | RevokeEmployeeReleaseRequest
)


class EmployeeConfigurationUnavailable(PlatformApplicationError):
    code = "GC-EMPLOYEE-CONFIGURATION-UNAVAILABLE"
    status_code = 503


@dataclass(frozen=True, slots=True)
class EmployeeGovernanceFacts:
    employee: DigitalEmployeeRecord
    activations: tuple[EmployeeWorkspaceActivationView, ...]


@dataclass(frozen=True, slots=True)
class GovernanceWorkspace:
    tenant_id: UUID
    organization_id: UUID
    id: UUID
    status: str


@dataclass(frozen=True, slots=True)
class GovernanceRelease:
    tenant_id: UUID
    employee_id: UUID
    id: UUID
    status: str


class EmployeeActivationStore(Protocol):
    async def inventory(self, tenant: UUID, employee: UUID) -> EmployeeGovernanceFacts | None: ...
    async def receipt(self, tenant: UUID, operation: UUID) -> EmployeeActivationReceipt | None: ...
    async def workspace(self, tenant: UUID, identity: UUID) -> GovernanceWorkspace | None: ...
    async def release(self, tenant: UUID, identity: UUID) -> GovernanceRelease | None: ...
    async def membership(self, tenant: UUID, workspace: UUID, principal: UUID) -> str | None: ...
    async def apply(
        self,
        *,
        context: ActorContext,
        metadata: MutationMetadata,
        operation: UUID,
        employee: DigitalEmployeeRecord,
        action: ActivationAction,
        request: GovernanceRequest,
        candidate: AssemblyCandidateHistoryView | None,
        release: UUID | None,
        expected_version: int,
        verify_current: Callable[[], Awaitable[None]],
    ) -> EmployeeActivationReceipt: ...


def governance_action(action: ActivationAction) -> Action:
    return {
        "activate": Action.EMPLOYEE_RELEASE_ACTIVATE,
        "rollout": Action.EMPLOYEE_RELEASE_ACTIVATE,
        "rollback": Action.EMPLOYEE_RELEASE_ROLLBACK,
        "disable": Action.DIGITAL_EMPLOYEE_MANAGE,
        "revoke": Action.EMPLOYEE_RELEASE_REVOKE,
    }[action]


class EmployeeActivationService:
    def __init__(
        self,
        authorization: AuthorizationService,
        assembly: AssemblyDraftService,
        workforce: WorkforceService,
        store: EmployeeActivationStore,
    ) -> None:
        self.authorization, self.assembly, self.workforce, self.store = (
            authorization,
            assembly,
            workforce,
            store,
        )

    async def _permissions(self, subject: AuthorizationSubject) -> AuthorizationSnapshot:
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
            raise AuthorizationDenied("Employee configuration requires the current real actor")
        return value

    def _require(
        self,
        permissions: AuthorizationSnapshot,
        employee: DigitalEmployeeRecord,
        action: Action,
        workspace: UUID | None = None,
        release: UUID | None = None,
        *,
        status: str | None = None,
    ) -> None:
        decision = evaluate(
            permissions,
            request=AuthorizationRequest(
                action.value,
                "employee_release" if release else "digital_employee",
                release or employee.id,
                ResourceScope(employee.tenant_id, employee.organization_id, workspace),
            ),
            resource=ResourceAttributes(
                employee.owner_principal_id, status if status is not None else employee.status
            ),
        )
        if not decision.allowed:
            raise AuthorizationDenied(
                "Employee configuration requires current organization and workspace authority"
            )

    async def _inventory(
        self,
        subject: AuthorizationSubject,
        identity: UUID,
    ) -> EmployeeGovernanceFacts:
        employee = await self.workforce.get_digital_employee(subject, identity)
        facts = await self.store.inventory(subject.tenant_id, identity)
        if facts is None:
            raise ResourceNotFound("Employee configuration not found")
        if facts.employee != employee:
            raise VersionConflict("Employee changed while reading its workspace configuration")
        return facts

    async def list(
        self, subject: AuthorizationSubject, identity: UUID
    ) -> EmployeeWorkspaceActivations:
        facts = await self._inventory(subject, identity)
        permissions = await self._permissions(subject)
        visible = []
        for state in facts.activations:
            workspace = await self.store.workspace(subject.tenant_id, state.workspace_id)
            if workspace is None or not self._workspace_allowed(
                permissions, workspace, Action.WORKSPACE_READ
            ):
                continue
            visible.append(state)
        if (
            await self._permissions(subject) != permissions
            or await self._inventory(subject, identity) != facts
        ):
            raise VersionConflict(
                "Current authority or workspace configuration changed during the read"
            )
        if facts.employee.status not in {"active", "disabled"}:
            raise InvalidMutation("Employee configuration has an unsupported status")
        return EmployeeWorkspaceActivations(
            tenant_id=subject.tenant_id,
            employee_id=identity,
            employee_version=facts.employee.version,
            employee_status="active" if facts.employee.status == "active" else "disabled",
            default_release_id=facts.employee.active_release_id,
            items=tuple(visible),
            total=len(visible),
        )

    def _workspace_allowed(
        self, permissions: AuthorizationSnapshot, workspace: GovernanceWorkspace, action: Action
    ) -> bool:
        return evaluate(
            permissions,
            request=AuthorizationRequest(
                action.value,
                "workspace_membership"
                if action is Action.WORKSPACE_MEMBERSHIP_MANAGE
                else "workspace",
                workspace.id,
                ResourceScope(workspace.tenant_id, workspace.organization_id, workspace.id),
            ),
            resource=ResourceAttributes()
            if action is Action.WORKSPACE_MEMBERSHIP_MANAGE
            else ResourceAttributes(status=workspace.status),
        ).allowed

    async def _authorize_change(
        self,
        permissions: AuthorizationSnapshot,
        facts: EmployeeGovernanceFacts,
        action: ActivationAction,
        workspaces: tuple[UUID, ...],
        release: UUID | None,
    ) -> None:
        required = governance_action(action)
        resource_status = facts.employee.status
        # An organization check prevents one-space grants from becoming global employee control.
        if release is None:
            self._require(permissions, facts.employee, required)
        else:
            source = await self.store.release(facts.employee.tenant_id, release)
            if (
                source is None
                or source.employee_id != facts.employee.id
                or not evaluate(
                    permissions,
                    request=AuthorizationRequest(
                        required.value,
                        "employee_release",
                        release,
                        ResourceScope(facts.employee.tenant_id, facts.employee.organization_id),
                    ),
                    resource=ResourceAttributes(facts.employee.owner_principal_id, source.status),
                ).allowed
            ):
                raise AuthorizationDenied(
                    "Release configuration requires current organization authority"
                )
            resource_status = source.status
        for workspace in workspaces:
            self._require(
                permissions, facts.employee, required, workspace, release, status=resource_status
            )
            space = await self.store.workspace(facts.employee.tenant_id, workspace)
            if (
                space is None
                or space.organization_id != facts.employee.organization_id
                or not self._workspace_allowed(permissions, space, Action.WORKSPACE_READ)
                or not self._workspace_allowed(permissions, space, Action.WORKSPACE_UPDATE)
            ):
                raise AuthorizationDenied(
                    "Employee configuration requires each actual target workspace's "
                    "management permission"
                )
            if (
                action in {"activate", "rollout", "rollback"}
                and await self.store.membership(
                    facts.employee.tenant_id, workspace, facts.employee.principal_id
                )
                is None
                and not self._workspace_allowed(
                    permissions, space, Action.WORKSPACE_MEMBERSHIP_MANAGE
                )
            ):
                raise AuthorizationDenied(
                    "Joining the employee requires current workspace membership "
                    "management permission"
                )

    async def change(
        self,
        subject: AuthorizationSubject,
        identity: UUID,
        action: ActivationAction,
        request: GovernanceRequest,
        *,
        expected_version: int,
        key: str,
        release: UUID | None = None,
    ) -> EmployeeActivationReceipt:
        try:
            async with asyncio.timeout(CONFIGURATION_SECONDS):
                return await self._change(
                    subject,
                    identity,
                    action,
                    request,
                    expected_version=expected_version,
                    key=key,
                    release=release,
                )
        except TimeoutError:
            raise EmployeeConfigurationUnavailable(
                "Employee configuration could not finish within its bound; retry the original key"
            ) from None

    async def _change(
        self,
        subject: AuthorizationSubject,
        identity: UUID,
        action: ActivationAction,
        request: GovernanceRequest,
        *,
        expected_version: int,
        key: str,
        release: UUID | None = None,
    ) -> EmployeeActivationReceipt:
        if type(expected_version) is not int or expected_version < 1:
            raise InvalidMutation("If-Match requires a positive employee version")
        if not key.strip() or len(key) > 128:
            raise InvalidMutation("A bounded nonempty idempotency key is required")
        key = key.strip()
        positive = action in {"activate", "rollout", "rollback"}
        if positive:
            if not isinstance(request, ChangeEmployeeWorkspaceActivations) or release is not None:
                raise InvalidMutation("Workspace activation requires its exact typed request")
            request = ChangeEmployeeWorkspaceActivations.model_validate(request.model_dump())
            release = request.release_id
        elif action == "revoke":
            if not isinstance(request, RevokeEmployeeReleaseRequest) or release is None:
                raise InvalidMutation("Revocation requires its exact release and request")
            request = RevokeEmployeeReleaseRequest.model_validate(request.model_dump())
        elif action == "disable":
            if type(request) is not DisableEmployeeRequest or release is not None:
                raise InvalidMutation("Disable requires its exact employee request")
            request = DisableEmployeeRequest.model_validate(request.model_dump())
        else:
            raise InvalidMutation("Unsupported employee configuration action")
        facts = await self._inventory(subject, identity)
        workspaces = (
            tuple(sorted((t.workspace_id for t in request.targets), key=str))
            if isinstance(request, ChangeEmployeeWorkspaceActivations)
            or (isinstance(request, DisableEmployeeRequest) and not request.stop_employee)
            else tuple(s.workspace_id for s in facts.activations)
            if action == "disable"
            else ()
        )
        permissions = await self._permissions(subject)
        await self._authorize_change(permissions, facts, action, workspaces, release)
        operation = uuid5(
            NAMESPACE,
            f"{subject.tenant_id}:{subject.principal_id}:{hashlib.sha256(key.encode()).hexdigest()}",
        )
        context = replace(permissions.context, trace_parent=subject.trace_parent)
        metadata = MutationMetadata(
            action=governance_action(action).value,
            idempotency_key=f"employee-activation:{operation}",
            request_digest=payload_checksum(
                {
                    "action": action,
                    "tenant_id": str(subject.tenant_id),
                    "employee_id": str(identity),
                    "release_id": str(release) if release else None,
                    "expected_version": expected_version,
                    "actor_id": str(subject.principal_id),
                    "request": request.model_dump(mode="json"),
                }
            ),
            policy_versions=permissions.context.policy_versions,
            reason=request.reason,
        )
        previous = await self.store.receipt(subject.tenant_id, operation)
        if previous is not None:
            if (
                previous.request_checksum != metadata.request_digest
                or previous.actor_id != subject.principal_id
            ):
                raise IdempotencyConflict(
                    "Idempotency key already belongs to a different configuration request"
                )
            return previous
        if facts.employee.version != expected_version:
            raise VersionConflict("Employee version does not match If-Match")
        candidate = None
        if isinstance(request, ChangeEmployeeWorkspaceActivations):
            candidate = await self.assembly.get_candidate_history(subject, request.release_id)
            c = candidate.receipt
            if (
                facts.employee.status != "active"
                or candidate.status != "executable"
                or candidate.publication_id is None
                or c.snapshot.employee_id != identity
                or c.snapshot.scope.tenant_id != subject.tenant_id
                or c.snapshot.scope.organization_id != facts.employee.organization_id
                or c.snapshot.employee.owner_principal_id != facts.employee.owner_principal_id
                or (c.checksum, c.snapshot.dependency_checksum)
                != (request.candidate_checksum, request.dependency_checksum)
            ):
                raise InvalidMutation(
                    "Activation requires this employee's current published candidate"
                )
            await require_current_candidate_dependencies(self.assembly, subject, candidate)

        async def verify_current() -> None:
            current = await self._permissions(subject)
            await self._authorize_change(current, facts, action, workspaces, release)
            if current != permissions:
                raise AuthorizationDenied("Employee configuration authority changed before commit")
            if await self.workforce.get_digital_employee(subject, identity) != facts.employee:
                raise VersionConflict("Employee source changed before configuration commit")
            if candidate is not None:
                reread = await self.assembly.get_candidate_history(
                    subject, candidate.receipt.release_id
                )
                if reread != candidate:
                    raise VersionConflict("Published candidate changed before activation")
                await require_current_candidate_dependencies(self.assembly, subject, reread)

        await verify_current()
        return await self.store.apply(
            context=context,
            metadata=metadata,
            operation=operation,
            employee=facts.employee,
            action=action,
            request=request,
            candidate=candidate,
            release=release,
            expected_version=expected_version,
            verify_current=verify_current,
        )

    async def get_receipt(
        self, subject: AuthorizationSubject, operation: UUID
    ) -> EmployeeActivationReceipt:
        value = await self.store.receipt(subject.tenant_id, operation)
        if value is None:
            raise ResourceNotFound("Employee configuration receipt not found")
        if value.actor_id != subject.principal_id:
            raise AuthorizationDenied("Configuration receipt belongs to another requester")
        facts = await self._inventory(subject, value.employee_id)
        permissions = await self._permissions(subject)
        workspaces = tuple(t.after.workspace_id for t in value.transitions)
        await self._authorize_change(permissions, facts, value.action, workspaces, value.release_id)
        if await self._permissions(subject) != permissions:
            raise AuthorizationDenied("Configuration receipt authority changed during the read")
        return value
