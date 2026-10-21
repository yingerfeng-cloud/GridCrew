"""Atomic published-version workspace configuration, history, audit and Outbox."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from uuid import UUID, uuid5

from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationService,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    VersionConflict,
)
from gridcrew_application.employee_activations import (
    EmployeeGovernanceFacts,
    GovernanceRelease,
    GovernanceRequest,
    GovernanceWorkspace,
    governance_action,
)
from gridcrew_application.evaluation_observers import pinned_evaluation_rules
from gridcrew_application.workforce import DigitalEmployeeRecord
from gridcrew_contracts.employee_activations import (
    ActivationAction,
    ChangeEmployeeWorkspaceActivations,
    DisableEmployeeRequest,
    EmployeeActivationReceipt,
    EmployeeWorkspaceActivationView,
    RevokeEmployeeReleaseRequest,
    WorkspaceActivationTransition,
)
from gridcrew_contracts.employee_assembly import AssemblyCandidateHistoryView
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.assembly_candidates import candidate_history, lock_dependency_manifest
from gridcrew_persistence.assembly_models import (
    EmployeeActivationEvent,
    EmployeeEvaluationContext,
    EmployeeReleasePublication,
    EmployeeReleaseRevocation,
    EmployeeWorkspaceActivation,
)
from gridcrew_persistence.change_log import append_change, lock_idempotency
from gridcrew_persistence.employee_publications import SqlEmployeePublications, lock_publication_iam
from gridcrew_persistence.models import (
    AuditEvent,
    DigitalEmployee,
    EmployeeRelease,
    OutboxEvent,
    Position,
    Principal,
    Workspace,
    WorkspaceMembership,
)
from gridcrew_persistence.workforce import _employee_record


def activation_view(row: EmployeeWorkspaceActivation) -> EmployeeWorkspaceActivationView:
    return EmployeeWorkspaceActivationView.model_validate(
        {name: getattr(row, name) for name in EmployeeWorkspaceActivationView.model_fields}
    )


class SqlEmployeeActivations:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self.sessions = sessions
        self.publications = SqlEmployeePublications(
            sessions, authorization, pinned_evaluation_rules
        )

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, authorization: AuthorizationService
    ) -> "SqlEmployeeActivations":
        return cls(async_sessionmaker(engine, expire_on_commit=False), authorization)

    async def _inventory(
        self,
        session: AsyncSession,
        tenant: UUID,
        identity: UUID,
        *,
        locked: bool = False,
    ) -> tuple[EmployeeGovernanceFacts, DigitalEmployee, Position] | None:
        query = select(DigitalEmployee).where(
            DigitalEmployee.tenant_id == tenant, DigitalEmployee.id == identity
        )
        employee = await session.scalar(query.with_for_update() if locked else query)
        if employee is None:
            return None
        principal = await session.get(Principal, employee.principal_id)
        query_position = select(Position).where(
            Position.tenant_id == tenant, Position.id == employee.position_id
        )
        position = await session.scalar(
            query_position.with_for_update(read=True) if locked else query_position
        )
        if position is None or principal is None:
            raise InvalidMutation("Employee configuration has no exact position or principal")
        query_states = (
            select(EmployeeWorkspaceActivation)
            .where(
                EmployeeWorkspaceActivation.tenant_id == tenant,
                EmployeeWorkspaceActivation.employee_id == identity,
            )
            .order_by(EmployeeWorkspaceActivation.workspace_id)
            .limit(101)
        )
        states = tuple(
            (
                await session.scalars(query_states.with_for_update() if locked else query_states)
            ).all()
        )
        if len(states) > 100:
            raise InvalidMutation("Employee workspace configuration exceeds its bounded inventory")
        facts = EmployeeGovernanceFacts(
            _employee_record(employee, principal, position.organization_id),
            tuple(activation_view(s) for s in states),
        )
        if any(s.organization_id != position.organization_id for s in facts.activations):
            raise InvalidMutation("Employee mapping contains another organization")
        return facts, employee, position

    async def inventory(self, tenant: UUID, employee: UUID) -> EmployeeGovernanceFacts | None:
        async with self.sessions() as session:
            result = await self._inventory(session, tenant, employee)
            return result[0] if result else None

    async def workspace(self, tenant: UUID, identity: UUID) -> GovernanceWorkspace | None:
        async with self.sessions() as session:
            row = await session.scalar(
                select(Workspace).where(Workspace.tenant_id == tenant, Workspace.id == identity)
            )
            return (
                GovernanceWorkspace(row.tenant_id, row.organization_id, row.id, row.status)
                if row
                else None
            )

    async def release(self, tenant: UUID, identity: UUID) -> GovernanceRelease | None:
        async with self.sessions() as session:
            row = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == tenant, EmployeeRelease.id == identity
                )
            )
            return (
                GovernanceRelease(row.tenant_id, row.digital_employee_id, row.id, row.status)
                if row
                else None
            )

    async def membership(self, tenant: UUID, workspace: UUID, principal: UUID) -> str | None:
        async with self.sessions() as session:
            status = await session.scalar(
                select(WorkspaceMembership.status).where(
                    WorkspaceMembership.tenant_id == tenant,
                    WorkspaceMembership.workspace_id == workspace,
                    WorkspaceMembership.principal_id == principal,
                )
            )
            if status is None:
                return None
            if not isinstance(status, str) or status not in {"active", "disabled"}:
                raise InvalidMutation("Workspace membership has an invalid current status")
            return status

    @staticmethod
    async def _receipt(
        session: AsyncSession, tenant: UUID, operation: UUID
    ) -> EmployeeActivationReceipt | None:
        event = await session.scalar(
            select(OutboxEvent).where(
                OutboxEvent.tenant_id == tenant,
                OutboxEvent.idempotency_key == f"employee-activation:{operation}",
            )
        )
        if event is None:
            return None
        value = EmployeeActivationReceipt.model_validate(event.payload.get("result"))
        body = value.model_dump(mode="json")
        if (
            (value.tenant_id, value.operation_id, value.request_checksum, value.actor_id)
            != (tenant, operation, event.payload.get("request_digest"), event.actor_id)
            or event.aggregate_type != "employee_activation_operation"
            or event.aggregate_id != operation
            or event.aggregate_version != value.employee_version
            or event.payload.get("result") != body
            or event.event_type
            != f"gridcrew.{governance_action(value.action).value.replace(':', '.')}.v1"
        ):
            raise InvalidMutation(
                "Employee configuration Outbox receipt differs from its original operation"
            )
        current_employee = await session.get(DigitalEmployee, value.employee_id)
        if (
            current_employee is None
            or current_employee.tenant_id != tenant
            or current_employee.version < value.employee_version
            or (
                current_employee.version == value.employee_version
                and (
                    current_employee.status != value.employee_status
                    or current_employee.active_release_id != value.default_release_id
                )
            )
        ):
            raise InvalidMutation("Configuration receipt differs from its employee facts")
        audits = tuple(
            (
                await session.scalars(
                    select(AuditEvent).where(
                        AuditEvent.tenant_id == tenant,
                        AuditEvent.object_type == "employee_activation_operation",
                        AuditEvent.object_id == operation,
                        AuditEvent.action == governance_action(value.action).value,
                    )
                )
            ).all()
        )
        if (
            len(audits) != 1
            or audits[0].after_summary != body
            or audits[0].actor_id != value.actor_id
        ):
            raise InvalidMutation("Employee configuration receipt has no matching atomic audit")
        events = tuple(
            (
                await session.scalars(
                    select(EmployeeActivationEvent).where(
                        EmployeeActivationEvent.tenant_id == tenant,
                        EmployeeActivationEvent.operation_id == operation,
                    )
                )
            ).all()
        )
        if len(events) != len(value.transitions):
            raise InvalidMutation("Employee configuration receipt has incomplete workspace events")
        by_workspace = {e.workspace_id: e for e in events}
        for transition in value.transitions:
            after, before = transition.after, transition.before
            actual = by_workspace.get(after.workspace_id)
            if actual is None or (
                actual.id,
                actual.tenant_id,
                actual.employee_id,
                actual.revision,
                actual.action,
                actual.previous_release_id,
                actual.release_id,
                actual.actor_id,
                actual.request_hash,
                actual.occurred_at,
            ) != (
                uuid5(operation, f"workspace:{after.workspace_id}"),
                tenant,
                value.employee_id,
                after.revision,
                value.action,
                before.release_id if before else None,
                after.release_id,
                value.actor_id,
                value.request_checksum,
                value.completed_at,
            ):
                raise InvalidMutation("Employee configuration event differs from its receipt")
            current = await session.get(
                EmployeeWorkspaceActivation, (tenant, value.employee_id, after.workspace_id)
            )
            if (
                current is None
                or current.revision < after.revision
                or (current.revision == after.revision and activation_view(current) != after)
            ):
                raise InvalidMutation(
                    "Employee configuration receipt has no matching current or later mapping"
                )
        for workspace in value.joined_workspaces:
            membership = await session.scalar(
                select(WorkspaceMembership).where(
                    WorkspaceMembership.tenant_id == tenant,
                    WorkspaceMembership.workspace_id == workspace,
                    WorkspaceMembership.id == uuid5(operation, f"membership:{workspace}"),
                    WorkspaceMembership.principal_id == current_employee.principal_id,
                )
            )
            if (
                membership is None
                or membership.created_by != value.actor_id
                or membership.created_at != value.completed_at
            ):
                raise InvalidMutation("Configuration receipt has no original workspace join fact")
        if value.action == "revoke":
            revocation = await session.scalar(
                select(EmployeeReleaseRevocation).where(
                    EmployeeReleaseRevocation.tenant_id == tenant,
                    EmployeeReleaseRevocation.operation_id == operation,
                )
            )
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == tenant,
                    EmployeeRelease.id == value.release_id,
                )
            )
            if (
                revocation is None
                or release is None
                or (
                    revocation.id,
                    revocation.employee_id,
                    revocation.release_id,
                    revocation.revoked_by,
                    revocation.revoked_at,
                    revocation.request_hash,
                    revocation.reason,
                )
                != (
                    value.revocation_id,
                    value.employee_id,
                    value.release_id,
                    value.actor_id,
                    value.completed_at,
                    value.request_checksum,
                    audits[0].reason,
                )
                or (
                    release.status,
                    release.revoked_by,
                    release.revoked_at,
                    release.revoke_reason,
                )
                != ("revoked", value.actor_id, value.completed_at, revocation.reason)
            ):
                raise InvalidMutation(
                    "Release revocation has no matching immutable status and receipt"
                )
        return value

    async def receipt(self, tenant: UUID, operation: UUID) -> EmployeeActivationReceipt | None:
        async with self.sessions() as session:
            return await self._receipt(session, tenant, operation)

    async def _published(
        self,
        session: AsyncSession,
        employee: DigitalEmployeeRecord,
        identity: UUID,
        expected: AssemblyCandidateHistoryView,
    ) -> EmployeeRelease:
        release = await session.scalar(
            select(EmployeeRelease)
            .where(
                EmployeeRelease.tenant_id == employee.tenant_id,
                EmployeeRelease.id == identity,
            )
            .with_for_update()
        )
        current = await candidate_history(session, employee.tenant_id, identity)
        if (
            release is None
            or release.source_kind != "assembly"
            or release.status != "executable"
            or release.digital_employee_id != employee.id
            or current != expected
            or current.publication_id is None
            or current.receipt.snapshot.employee.owner_principal_id != employee.owner_principal_id
            or current.receipt.snapshot.content.position.object_id != employee.position_id
            or current.receipt.snapshot.employee.principal_id != employee.principal_id
        ):
            raise InvalidMutation(
                "Activation requires the exact current published employee version"
            )
        publication = await session.scalar(
            select(EmployeeReleasePublication).where(
                EmployeeReleasePublication.tenant_id == employee.tenant_id,
                EmployeeReleasePublication.release_id == identity,
            )
        )
        if publication is None:
            raise InvalidMutation("Activation version has no publication fact")
        receipt = await self.publications._receipt(
            session, employee.tenant_id, publication.operation_id
        )
        if (
            receipt is None
            or receipt.decision != "passed"
            or receipt.publication_id != current.publication_id
        ):
            raise InvalidMutation(
                "Activation version has no original atomic passed publication receipt"
            )
        return release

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
    ) -> EmployeeActivationReceipt:
        try:
            async with self.sessions() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                await lock_publication_iam(session, context.tenant_id, context.principal_id)
                loaded = await self._inventory(session, context.tenant_id, employee.id, locked=True)
                if loaded is None:
                    raise ResourceNotFound("Employee configuration not found")
                facts, model, position = loaded
                await verify_current()
                previous = await self._receipt(session, context.tenant_id, operation)
                if previous is not None:
                    if (
                        previous.request_checksum != metadata.request_digest
                        or previous.actor_id != context.principal_id
                    ):
                        raise IdempotencyConflict(
                            "Employee configuration key belongs to another request"
                        )
                    return previous
                if facts.employee != employee or model.version != expected_version:
                    raise VersionConflict("Employee configuration changed before commit")
                if (
                    metadata.idempotency_key != f"employee-activation:{operation}"
                    or metadata.action != governance_action(action).value
                ):
                    raise InvalidMutation("Employee configuration operation metadata differs")
                now = datetime.now(UTC)
                before_default = model.active_release_id
                states = {s.workspace_id: s for s in facts.activations}
                transitions = []
                joined = []
                memberships = []
                revocation_id = None
                pending_revocation = None
                revoked_model = None
                if isinstance(request, ChangeEmployeeWorkspaceActivations):
                    if (
                        action not in {"activate", "rollout", "rollback"}
                        or candidate is None
                        or release != request.release_id
                    ):
                        raise InvalidMutation("Activation has no exact candidate source")
                    if model.status != "active" or position.status != "active":
                        raise AuthorizationDenied(
                            "Disabled employee or position cannot be activated"
                        )
                    await self.publications._active_employment(
                        session, model, position.organization_id
                    )
                    target_release = await self._published(
                        session, employee, request.release_id, candidate
                    )
                    if (target_release.checksum, target_release.dependency_checksum) != (
                        request.candidate_checksum,
                        request.dependency_checksum,
                    ):
                        raise InvalidMutation("Activation candidate digests differ")
                    await lock_dependency_manifest(
                        session, context, candidate.receipt.snapshot.dependency_manifest
                    )
                    if len(set(states) | {t.workspace_id for t in request.targets}) > 100:
                        raise InvalidMutation(
                            "An employee supports at most 100 explicit workspace mappings"
                        )
                    for target in sorted(request.targets, key=lambda t: str(t.workspace_id)):
                        before = states.get(target.workspace_id)
                        if (
                            before.revision if before else 0,
                            before.release_id if before else None,
                        ) != (target.expected_revision, target.expected_release_id):
                            raise VersionConflict(
                                "Workspace activation revision or original release changed"
                            )
                        workspace = await session.scalar(
                            select(Workspace)
                            .where(
                                Workspace.tenant_id == context.tenant_id,
                                Workspace.id == target.workspace_id,
                                Workspace.organization_id == position.organization_id,
                            )
                            .with_for_update()
                        )
                        isolated = await session.scalar(
                            select(EmployeeEvaluationContext.id).where(
                                EmployeeEvaluationContext.tenant_id == context.tenant_id,
                                EmployeeEvaluationContext.workspace_id == target.workspace_id,
                            )
                        )
                        if (
                            workspace is None
                            or workspace.status != "active"
                            or isolated is not None
                        ):
                            raise InvalidMutation(
                                "Activation requires an active same-organization business workspace"
                            )
                        if action == "rollback":
                            old = await session.scalar(
                                select(EmployeeRelease).where(
                                    EmployeeRelease.tenant_id == context.tenant_id,
                                    EmployeeRelease.id == (before.release_id if before else None),
                                )
                            )
                            if (
                                before is None
                                or old is None
                                or old.digital_employee_id != model.id
                                or target_release.release_version >= old.release_version
                            ):
                                raise InvalidMutation(
                                    "Rollback requires an older still-qualified published version"
                                )
                        membership = await session.scalar(
                            select(WorkspaceMembership)
                            .where(
                                WorkspaceMembership.tenant_id == context.tenant_id,
                                WorkspaceMembership.workspace_id == target.workspace_id,
                                WorkspaceMembership.principal_id == model.principal_id,
                            )
                            .with_for_update()
                        )
                        if membership is None:
                            memberships.append(
                                WorkspaceMembership(
                                    id=uuid5(operation, f"membership:{target.workspace_id}"),
                                    tenant_id=context.tenant_id,
                                    workspace_id=target.workspace_id,
                                    principal_id=model.principal_id,
                                    status="active",
                                    version=1,
                                    created_by=context.principal_id,
                                    created_at=now,
                                    updated_at=now,
                                )
                            )
                            joined.append(target.workspace_id)
                        elif membership.status != "active":
                            raise AuthorizationDenied(
                                "A removed workspace membership cannot be restored by activation"
                            )
                        after = EmployeeWorkspaceActivationView(
                            tenant_id=context.tenant_id,
                            employee_id=model.id,
                            organization_id=position.organization_id,
                            workspace_id=target.workspace_id,
                            release_id=request.release_id,
                            revision=target.expected_revision + 1,
                            enabled=True,
                            updated_by=context.principal_id,
                            updated_at=now,
                        )
                        transitions.append(
                            WorkspaceActivationTransition(before=before, after=after)
                        )
                elif action == "disable" and isinstance(request, DisableEmployeeRequest):
                    selected_states = facts.activations
                    if not request.stop_employee:
                        selected = []
                        for target in request.targets:
                            before = states.get(target.workspace_id)
                            if before is None or (before.revision, before.release_id) != (
                                target.expected_revision,
                                target.expected_release_id,
                            ):
                                raise VersionConflict(
                                    "Stop requires the exact existing workspace revision"
                                )
                            selected.append(before)
                        selected_states = tuple(sorted(selected, key=lambda s: str(s.workspace_id)))
                    for before in selected_states:
                        after = before.model_copy(
                            update={
                                "revision": before.revision + 1,
                                "enabled": False,
                                "updated_by": context.principal_id,
                                "updated_at": now,
                            }
                        )
                        transitions.append(
                            WorkspaceActivationTransition(before=before, after=after)
                        )
                elif action == "revoke" and isinstance(request, RevokeEmployeeReleaseRequest):
                    original = await session.scalar(
                        select(EmployeeRelease)
                        .where(
                            EmployeeRelease.tenant_id == context.tenant_id,
                            EmployeeRelease.digital_employee_id == model.id,
                            EmployeeRelease.id == release,
                        )
                        .with_for_update()
                    )
                    if (
                        original is None
                        or original.source_kind != "assembly"
                        or original.checksum != request.candidate_checksum
                    ):
                        raise InvalidMutation(
                            "Revocation requires this employee's exact assembled version"
                        )
                    if original.status != "executable":
                        raise ResourceConflict("Employee version is already revoked")
                    revocation_id = uuid5(operation, "revocation")
                    pending_revocation = EmployeeReleaseRevocation(
                        id=revocation_id,
                        tenant_id=context.tenant_id,
                        employee_id=model.id,
                        release_id=original.id,
                        revoked_by=context.principal_id,
                        revoked_at=now,
                        reason=request.reason,
                        operation_id=operation,
                        request_hash=metadata.request_digest,
                    )
                    revoked_model = original
                else:
                    raise InvalidMutation("Unsupported employee configuration mutation")
                # All current sources are locked; finish source I/O before any business write.
                await verify_current()
                for membership in memberships:
                    session.add(membership)
                if memberships:
                    # The original activation guard requires membership before the mapping INSERT.
                    await session.flush()
                for transition in transitions:
                    await self._write_transition(
                        session,
                        operation,
                        action,
                        metadata,
                        transition.before,
                        transition.after,
                        now,
                    )
                if isinstance(request, ChangeEmployeeWorkspaceActivations) and request.make_default:
                    model.active_release_id = request.release_id
                if (
                    action == "disable"
                    and isinstance(request, DisableEmployeeRequest)
                    and request.stop_employee
                ):
                    model.status = "disabled"
                if pending_revocation is not None and revoked_model is not None:
                    session.add(pending_revocation)
                    revoked_model.status, revoked_model.revoked_by = "revoked", context.principal_id
                    revoked_model.revoked_at, revoked_model.revoke_reason = now, request.reason
                # The employee lock serializes changes in all spaces, including absent rows.
                model.version = expected_version + 1
                model.updated_by, model.updated_at = context.principal_id, now
                value = EmployeeActivationReceipt.model_validate(
                    {
                        "operation_id": operation,
                        "tenant_id": context.tenant_id,
                        "employee_id": model.id,
                        "action": action,
                        "request_checksum": metadata.request_digest,
                        "actor_id": context.principal_id,
                        "previous_employee_version": expected_version,
                        "employee_version": model.version,
                        "employee_status": model.status,
                        "previous_default_release_id": before_default,
                        "default_release_id": model.active_release_id,
                        "release_id": release,
                        "revocation_id": revocation_id,
                        "stop_employee": action == "disable"
                        and isinstance(request, DisableEmployeeRequest)
                        and request.stop_employee,
                        "transitions": tuple(transitions),
                        "joined_workspaces": tuple(joined),
                        "completed_at": now,
                    }
                )
                await session.flush()
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="employee_activation_operation",
                    object_id=operation,
                    object_version=model.version,
                    result=value.model_dump(mode="json"),
                    before={
                        "employee_version": expected_version,
                        "default_release_id": str(before_default) if before_default else None,
                    },
                    organization_id=position.organization_id,
                    workspace_id=None,
                )
                await session.flush()
                actual = await self._receipt(session, context.tenant_id, operation)
                if actual != value:
                    raise InvalidMutation(
                        "Employee configuration receipt failed its atomic readback"
                    )
                return value
        except IntegrityError as error:
            raise ResourceConflict(
                "Employee configuration conflicts with persisted facts"
            ) from error

    async def _write_transition(
        self,
        session: AsyncSession,
        operation: UUID,
        action: ActivationAction,
        metadata: MutationMetadata,
        before: EmployeeWorkspaceActivationView | None,
        after: EmployeeWorkspaceActivationView,
        now: datetime,
    ) -> None:
        row = await session.get(
            EmployeeWorkspaceActivation, (after.tenant_id, after.employee_id, after.workspace_id)
        )
        if before is None:
            if row is not None:
                raise VersionConflict("Workspace activation was created concurrently")
            session.add(EmployeeWorkspaceActivation(**after.model_dump()))
        else:
            if row is None or activation_view(row) != before:
                raise VersionConflict("Workspace activation changed before update")
            row.release_id, row.revision, row.enabled = (
                after.release_id,
                after.revision,
                after.enabled,
            )
            row.updated_by, row.updated_at = after.updated_by, after.updated_at
        session.add(
            EmployeeActivationEvent(
                id=uuid5(operation, f"workspace:{after.workspace_id}"),
                tenant_id=after.tenant_id,
                employee_id=after.employee_id,
                workspace_id=after.workspace_id,
                revision=after.revision,
                operation_id=operation,
                action=action,
                previous_release_id=before.release_id if before else None,
                release_id=after.release_id,
                actor_id=after.updated_by,
                request_hash=metadata.request_digest,
                occurred_at=now,
            )
        )
