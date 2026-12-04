"""PostgreSQL adapter for M2 release and execution facts."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from typing import cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    EmployeeReleaseRecord,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
)
from gridcrew_application.execution import QualifiedReleaseRecord
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, assembly_bytes
from gridcrew_contracts.formal_schedules import FormalScheduleRevisionDocument
from gridcrew_contracts.formal_tasks import FormalTaskBindingDocument
from gridcrew_domain.assembly import AssetScope
from gridcrew_domain.release_use import ReleaseQualificationFacts
from pydantic import ValidationError
from sqlalchemy import literal, select, union_all
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.assembly_models import (
    EmployeeAssemblyDraft,
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
    EmployeeReleasePublication,
    EmployeeWorkspaceActivation,
    EvaluationGateDecision,
)
from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.models import (
    Base,
    DigitalEmployee,
    EmployeeRelease,
    EmployeeReleasePolicyReference,
    Organization,
    PermissionPolicyVersion,
    Position,
    Principal,
    ServiceIdentity,
    Task,
    Tenant,
    TenantMembership,
    Workspace,
    WorkspaceMembership,
)

_VERSIONED_DEPENDENCIES = {
    "skill": ("skills", "skill_versions"),
    "workflow": ("workflow_definitions", "workflow_definition_versions"),
    "tool": ("tools", "tool_versions"),
    "connector": ("connectors", "connector_versions"),
    "model_policy": ("model_policies", "model_policy_versions"),
    "autonomy_policy": ("autonomy_policies", "autonomy_policy_versions"),
    "memory_policy": ("memory_policies", "memory_policy_versions"),
    "data_scope_policy": ("data_scope_policies", "data_scope_policy_versions"),
    "prompt": ("prompt_templates", "prompt_template_versions"),
    "connector_environment": ("connector_environments", "connector_environment_bindings"),
    "knowledge_snapshot": ("knowledge_snapshots", "knowledge_snapshot_versions"),
}


class SqlExecutionFactStore:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    @classmethod
    def from_engine(cls, engine: AsyncEngine) -> SqlExecutionFactStore:
        return cls(async_sessionmaker(engine, expire_on_commit=False))

    async def get_release_qualification(
        self,
        tenant_id: UUID,
        release_id: UUID,
        *,
        workspace_id: UUID | None,
        task_id: UUID | None = None,
        schedule_id: UUID | None = None,
        schedule_revision: int | None = None,
    ) -> QualifiedReleaseRecord | None:
        """Read immutable bodies plus current qualification facts, never client booleans."""
        async with self._session_factory() as session:
            return await self.qualify_in_session(
                session,
                tenant_id,
                release_id,
                workspace_id=workspace_id,
                task_id=task_id,
                schedule_id=schedule_id,
                schedule_revision=schedule_revision,
            )

    @staticmethod
    async def qualify_in_session(
        session: AsyncSession,
        tenant_id: UUID,
        release_id: UUID,
        *,
        workspace_id: UUID | None,
        task_id: UUID | None = None,
        schedule_id: UUID | None = None,
        schedule_revision: int | None = None,
    ) -> QualifiedReleaseRecord | None:
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == tenant_id,
                EmployeeRelease.id == release_id,
            )
        )
        if release is None:
            return None
        record = await _release_record(session, release)
        employee = await session.scalar(
            select(DigitalEmployee)
            .join(
                Position,
                (Position.tenant_id == DigitalEmployee.tenant_id)
                & (Position.id == DigitalEmployee.position_id),
            )
            .where(
                DigitalEmployee.tenant_id == tenant_id,
                DigitalEmployee.id == record.employee_id,
                DigitalEmployee.status == "active",
                Position.status == "active",
            )
        )
        if employee is None:
            return None
        org = await session.scalar(
            select(Organization)
            .join(Tenant, Tenant.id == Organization.tenant_id)
            .where(
                Organization.tenant_id == tenant_id,
                Organization.id == record.organization_id,
                Organization.status == "active",
                Tenant.status == "active",
            )
        )
        if org is None:
            return None
        if (
            workspace_id is not None
            and await session.scalar(
                select(Workspace.id).where(
                    Workspace.tenant_id == tenant_id,
                    Workspace.id == workspace_id,
                    Workspace.organization_id == record.organization_id,
                    Workspace.status == "active",
                )
            )
            is None
        ):
            return None
        assembled = None
        if release.source_kind == "acceptance_import":
            encoded = json.dumps(
                release.snapshot,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
                allow_nan=False,
            ).encode()
            scope = AssetScope(tenant_id, record.organization_id)
        elif release.source_kind == "assembly":
            try:
                assembled = AssembledReleaseSnapshot.model_validate(release.snapshot)
                encoded = assembly_bytes(release.snapshot)
            except (ValidationError, ValueError) as error:
                raise InvalidMutation("assembled release body is invalid") from error
            if (
                assembled.employee_id != record.employee_id
                or assembled.scope.tenant_id != tenant_id
                or assembled.scope.organization_id != record.organization_id
                or assembled.release_version != release.release_version
                or assembled.dependency_checksum != release.dependency_checksum
                or assembled.dependency_manifest.model_dump(mode="json")
                != release.dependency_manifest
                or assembled.input_schema != release.input_schema
                or assembled.output_schema != release.output_schema
                or assembled.workflow.type != release.workflow_type
                or assembled.workflow.build_id != release.workflow_build_id
                or assembled.workflow.contract_version != release.workflow_contract_version
                or assembled.employee.principal_id != employee.principal_id
                or assembled.employee.owner_principal_id != employee.owner_principal_id
                or assembled.content.position.object_id != employee.position_id
            ):
                raise InvalidMutation("assembled release fields differ from its snapshot")
            scope = AssetScope(tenant_id, assembled.scope.organization_id)
            await _verify_current_dependencies(session, assembled)
        else:
            raise InvalidMutation("unsupported release source")
        if hashlib.sha256(encoded).hexdigest() != release.checksum:
            raise InvalidMutation("release checksum is invalid")
        if (schedule_id is None) != (schedule_revision is None) or (
            schedule_id is not None and task_id is not None
        ):
            raise InvalidMutation("Release qualification requires one original execution source")
        bound: FormalTaskBindingDocument | FormalScheduleRevisionDocument | None = None
        if task_id is not None:
            from gridcrew_persistence.formal_task_sources import read_formal_task_binding

            task = await session.get(Task, task_id)
            if task is None or (task.tenant_id, task.employee_release_id, task.workspace_id) != (
                tenant_id,
                release_id,
                workspace_id,
            ):
                raise InvalidMutation("Formal release qualification has another original Task")
            bound = await read_formal_task_binding(session, task)
        elif schedule_id is not None:
            from gridcrew_persistence.formal_schedule_sources import read_formal_schedule_revision

            if type(schedule_revision) is not int or schedule_revision < 1:
                raise InvalidMutation("Formal Schedule qualification requires its exact revision")
            bound = await read_formal_schedule_revision(
                session, tenant_id, schedule_id, schedule_revision
            )
            if (
                bound.scope.workspace_id != workspace_id
                or bound.request.employee_release_id != release_id
            ):
                raise InvalidMutation("Formal Schedule qualification has another original scope")
        if bound is not None:
            if employee.version < bound.employee_version:
                raise InvalidMutation(
                    "Formal Task employee revision moved behind its original binding"
                )
            if assembled is None or (
                bound.employee_id,
                bound.execution_principal_id,
                bound.owner_principal_id,
                bound.release_version,
                bound.request.release_checksum,
                bound.dependency_checksum,
            ) != (
                employee.id,
                employee.principal_id,
                employee.owner_principal_id,
                release.release_version,
                release.checksum,
                release.dependency_checksum,
            ):
                raise InvalidMutation("Formal Task no longer has its original employee facts")
        evaluation = await session.scalar(
            select(EmployeeEvaluationContext)
            .join(
                EmployeeReleaseEvaluationBinding,
                (EmployeeReleaseEvaluationBinding.tenant_id == EmployeeEvaluationContext.tenant_id)
                & (
                    EmployeeReleaseEvaluationBinding.employee_id
                    == EmployeeEvaluationContext.employee_id
                )
                & (EmployeeReleaseEvaluationBinding.context_id == EmployeeEvaluationContext.id),
            )
            .join(Principal, Principal.id == EmployeeEvaluationContext.principal_id)
            .join(
                TenantMembership,
                (TenantMembership.tenant_id == EmployeeEvaluationContext.tenant_id)
                & (TenantMembership.principal_id == EmployeeEvaluationContext.principal_id),
            )
            .where(
                EmployeeReleaseEvaluationBinding.tenant_id == tenant_id,
                EmployeeReleaseEvaluationBinding.release_id == release_id,
                EmployeeEvaluationContext.workspace_id == workspace_id,
                EmployeeEvaluationContext.organization_id == record.organization_id,
                Principal.status == "active",
                Principal.id != employee.principal_id,
                TenantMembership.status == "active",
            )
        )
        if evaluation is not None:
            principal = await session.get(Principal, evaluation.principal_id)
            identity = None
            if principal is not None and principal.actor_type == "service":
                identity = await session.scalar(
                    select(ServiceIdentity.id).where(
                        ServiceIdentity.tenant_id == tenant_id,
                        ServiceIdentity.principal_id == evaluation.principal_id,
                        ServiceIdentity.status == "active",
                    )
                )
            elif principal is not None and principal.actor_type == "digital_employee":
                identity = await session.scalar(
                    select(DigitalEmployee.id).where(
                        DigitalEmployee.tenant_id == tenant_id,
                        DigitalEmployee.principal_id == evaluation.principal_id,
                        DigitalEmployee.status == "active",
                    )
                )
            if identity is None:
                evaluation = None
        publication = await session.scalar(
            select(EmployeeReleasePublication)
            .join(
                EvaluationGateDecision,
                (EvaluationGateDecision.tenant_id == EmployeeReleasePublication.tenant_id)
                & (EvaluationGateDecision.id == EmployeeReleasePublication.evaluation_gate_id),
            )
            .where(
                EmployeeReleasePublication.tenant_id == tenant_id,
                EmployeeReleasePublication.release_id == release_id,
                EmployeeReleasePublication.employee_id == record.employee_id,
                EmployeeReleasePublication.candidate_checksum == release.checksum,
                EmployeeReleasePublication.dependency_checksum == release.dependency_checksum,
                EvaluationGateDecision.decision == "passed",
                EvaluationGateDecision.candidate_checksum == release.checksum,
                EvaluationGateDecision.dependency_checksum == release.dependency_checksum,
            )
        )
        activation = None
        if publication is not None:
            owner = await session.scalar(
                select(Principal.id)
                .join(TenantMembership, TenantMembership.principal_id == Principal.id)
                .where(
                    Principal.id == employee.owner_principal_id,
                    Principal.actor_type == "human",
                    Principal.status == "active",
                    TenantMembership.tenant_id == tenant_id,
                    TenantMembership.status == "active",
                )
            )
            query = (
                select(EmployeeWorkspaceActivation)
                .join(
                    WorkspaceMembership,
                    (WorkspaceMembership.tenant_id == EmployeeWorkspaceActivation.tenant_id)
                    & (WorkspaceMembership.workspace_id == EmployeeWorkspaceActivation.workspace_id)
                    & (WorkspaceMembership.principal_id == employee.principal_id),
                )
                .join(Principal, Principal.id == WorkspaceMembership.principal_id)
                .join(
                    TenantMembership,
                    (TenantMembership.tenant_id == WorkspaceMembership.tenant_id)
                    & (TenantMembership.principal_id == WorkspaceMembership.principal_id),
                )
                .where(
                    EmployeeWorkspaceActivation.tenant_id == tenant_id,
                    EmployeeWorkspaceActivation.employee_id == record.employee_id,
                    EmployeeWorkspaceActivation.workspace_id == workspace_id,
                    EmployeeWorkspaceActivation.organization_id == record.organization_id,
                    EmployeeWorkspaceActivation.enabled.is_(True),
                    WorkspaceMembership.status == "active",
                    Principal.status == "active",
                    Principal.actor_type == "digital_employee",
                    TenantMembership.status == "active",
                    literal(owner is not None),
                )
            )
            query = query.where(
                EmployeeWorkspaceActivation.release_id == release_id
                if bound is None
                else EmployeeWorkspaceActivation.revision >= bound.request.activation_revision
            )
            activation = await session.scalar(query)
        facts = ReleaseQualificationFacts(
            scope,
            release.id,
            record.employee_id,
            release.checksum,
            release.source_kind,
            release.status,
            publication is not None,
            evaluation.id if evaluation is not None else None,
            evaluation.principal_id if evaluation is not None else None,
            evaluation.workspace_id if evaluation is not None else None,
            activation.workspace_id if activation is not None else None,
        )
        return QualifiedReleaseRecord(
            record,
            facts,
            assembled,
            formal_task_binding=bound if isinstance(bound, FormalTaskBindingDocument) else None,
        )

    async def list_employee_releases(self, tenant_id: UUID) -> tuple[EmployeeReleaseRecord, ...]:
        async with self._session_factory() as session:
            releases = (
                await session.scalars(
                    select(EmployeeRelease)
                    .where(EmployeeRelease.tenant_id == tenant_id)
                    .order_by(
                        EmployeeRelease.digital_employee_id,
                        EmployeeRelease.release_version,
                        EmployeeRelease.id,
                    )
                )
            ).all()
            return tuple([await _release_record(session, release) for release in releases])

    async def get_employee_release(
        self, tenant_id: UUID, release_id: UUID
    ) -> EmployeeReleaseRecord | None:
        async with self._session_factory() as session:
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == tenant_id,
                    EmployeeRelease.id == release_id,
                )
            )
            return await _release_record(session, release) if release is not None else None

    async def import_acceptance_release(
        self,
        *,
        context: ActorContext,
        employee_id: UUID,
        release_version: int,
        workflow_type: str,
        workflow_build_id: str,
        workflow_contract_version: int,
        input_schema: Mapping[str, object],
        output_schema: Mapping[str, object],
        policy_references: tuple[str, ...],
        dependency_manifest: Mapping[str, object],
        snapshot: Mapping[str, object],
        checksum: str,
        metadata: MutationMetadata,
    ) -> EmployeeReleaseRecord:
        parsed_policies = tuple(_parse_policy_reference(item) for item in policy_references)
        try:
            async with self._session_factory() as session, session.begin():
                await lock_idempotency(session, context, metadata)
                replay = await replay_result(session, context, metadata, "employee_release")
                if replay is not None:
                    return _record_from_payload(replay)
                employee, position = await _validate_employee(
                    session, context.tenant_id, employee_id
                )
                await _validate_policies(session, context.tenant_id, parsed_policies)
                release = EmployeeRelease(
                    id=uuid4(),
                    tenant_id=context.tenant_id,
                    digital_employee_id=employee_id,
                    release_version=release_version,
                    workflow_type=workflow_type,
                    workflow_build_id=workflow_build_id,
                    workflow_contract_version=workflow_contract_version,
                    input_schema=dict(input_schema),
                    output_schema=dict(output_schema),
                    dependency_manifest=dict(dependency_manifest),
                    snapshot=dict(snapshot),
                    checksum=checksum,
                    source_kind="acceptance_import",
                    status="executable",
                    imported_by=context.principal_id,
                )
                session.add(release)
                await session.flush()
                for policy_id, policy_version in parsed_policies:
                    session.add(
                        EmployeeReleasePolicyReference(
                            tenant_id=context.tenant_id,
                            employee_release_id=release.id,
                            policy_id=policy_id,
                            policy_version=policy_version,
                        )
                    )
                await session.flush()
                record = _record(
                    release,
                    policy_references,
                    organization_id=position.organization_id,
                    owner_principal_id=employee.owner_principal_id,
                )
                payload = _record_payload(record)
                await append_change(
                    session,
                    context=context,
                    metadata=metadata,
                    object_type="employee_release",
                    object_id=release.id,
                    object_version=release_version,
                    result=payload,
                    before=None,
                    organization_id=None,
                    workspace_id=None,
                )
                return record
        except IntegrityError as error:
            raise ResourceConflict("employee release conflicts with persisted facts") from error


def _parse_policy_reference(value: str) -> tuple[UUID, int]:
    try:
        policy_id_text, version_text = value.rsplit(":", 1)
        policy_id = UUID(policy_id_text)
        version = int(version_text)
    except (TypeError, ValueError) as error:
        raise InvalidMutation("policy references must use '<uuid>:<version>'") from error
    if policy_id.int == 0 or version < 1:
        raise InvalidMutation("policy references require a real UUID and positive version")
    return policy_id, version


async def _validate_employee(
    session: AsyncSession, tenant_id: UUID, employee_id: UUID
) -> tuple[DigitalEmployee, Position]:
    employee = await session.scalar(
        select(DigitalEmployee).where(
            DigitalEmployee.tenant_id == tenant_id,
            DigitalEmployee.id == employee_id,
            DigitalEmployee.status == "active",
            DigitalEmployee.active_release_id.is_(None),
        )
    )
    if employee is None:
        raise ResourceNotFound("digital employee not found or is not executable")
    position = await session.scalar(
        select(Position).where(
            Position.tenant_id == tenant_id,
            Position.id == employee.position_id,
            Position.status == "active",
        )
    )
    owner = await session.scalar(
        select(Principal)
        .join(TenantMembership, TenantMembership.principal_id == Principal.id)
        .where(
            TenantMembership.tenant_id == tenant_id,
            TenantMembership.principal_id == employee.owner_principal_id,
            TenantMembership.status == "active",
            Principal.actor_type == "human",
            Principal.status == "active",
        )
    )
    if position is None or owner is None:
        raise ResourceNotFound("employee position or owner is not executable")
    return employee, position


async def _validate_policies(
    session: AsyncSession, tenant_id: UUID, references: tuple[tuple[UUID, int], ...]
) -> None:
    for policy_id, version in references:
        policy = await session.scalar(
            select(PermissionPolicyVersion).where(
                PermissionPolicyVersion.tenant_id == tenant_id,
                PermissionPolicyVersion.policy_id == policy_id,
                PermissionPolicyVersion.version == version,
            )
        )
        if policy is None:
            raise ResourceNotFound("permission policy version not found")


async def _release_record(session: AsyncSession, release: EmployeeRelease) -> EmployeeReleaseRecord:
    employee = await session.scalar(
        select(DigitalEmployee).where(
            DigitalEmployee.tenant_id == release.tenant_id,
            DigitalEmployee.id == release.digital_employee_id,
        )
    )
    if employee is None:
        raise ResourceNotFound("employee release references a missing employee")
    position = await session.scalar(
        select(Position).where(
            Position.tenant_id == release.tenant_id,
            Position.id == employee.position_id,
        )
    )
    if position is None:
        raise ResourceNotFound("employee release references a missing position")
    organization_id = position.organization_id
    if release.source_kind == "assembly":
        historical_scope = await session.scalar(
            select(EmployeeAssemblyDraft.organization_id).where(
                EmployeeAssemblyDraft.tenant_id == release.tenant_id,
                EmployeeAssemblyDraft.id == release.draft_id,
                EmployeeAssemblyDraft.employee_id == release.digital_employee_id,
            )
        )
        if historical_scope is None:
            raise ResourceNotFound("assembled release references a missing historical scope")
        organization_id = historical_scope
    references = (
        await session.scalars(
            select(EmployeeReleasePolicyReference)
            .where(
                EmployeeReleasePolicyReference.tenant_id == release.tenant_id,
                EmployeeReleasePolicyReference.employee_release_id == release.id,
            )
            .order_by(
                EmployeeReleasePolicyReference.policy_id,
                EmployeeReleasePolicyReference.policy_version,
            )
        )
    ).all()
    return _record(
        release,
        tuple(f"{item.policy_id}:{item.policy_version}" for item in references),
        organization_id=organization_id,
        owner_principal_id=employee.owner_principal_id,
    )


def _record(
    release: EmployeeRelease,
    policy_references: tuple[str, ...],
    *,
    organization_id: UUID,
    owner_principal_id: UUID,
) -> EmployeeReleaseRecord:
    return EmployeeReleaseRecord(
        id=release.id,
        tenant_id=release.tenant_id,
        employee_id=release.digital_employee_id,
        organization_id=organization_id,
        owner_principal_id=owner_principal_id,
        release_version=release.release_version,
        workflow_type=release.workflow_type,
        workflow_build_id=release.workflow_build_id,
        workflow_contract_version=release.workflow_contract_version,
        input_schema=release.input_schema,
        output_schema=release.output_schema,
        policy_references=policy_references,
        dependency_manifest=release.dependency_manifest,
        checksum=release.checksum,
        source_kind=release.source_kind,
        status=release.status,
    )


def _record_payload(record: EmployeeReleaseRecord) -> dict[str, object]:
    return {
        "id": str(record.id),
        "tenant_id": str(record.tenant_id),
        "employee_id": str(record.employee_id),
        "organization_id": str(record.organization_id),
        "owner_principal_id": str(record.owner_principal_id),
        "release_version": record.release_version,
        "workflow_type": record.workflow_type,
        "workflow_build_id": record.workflow_build_id,
        "workflow_contract_version": record.workflow_contract_version,
        "input_schema": dict(record.input_schema),
        "output_schema": dict(record.output_schema),
        "policy_references": list(record.policy_references),
        "dependency_manifest": dict(record.dependency_manifest),
        "checksum": record.checksum,
        "source_kind": record.source_kind,
        "status": record.status,
    }


def _record_from_payload(payload: dict[str, object]) -> EmployeeReleaseRecord:
    return EmployeeReleaseRecord(
        id=UUID(str(payload["id"])),
        tenant_id=UUID(str(payload["tenant_id"])),
        employee_id=UUID(str(payload["employee_id"])),
        organization_id=UUID(str(payload["organization_id"])),
        owner_principal_id=UUID(str(payload["owner_principal_id"])),
        release_version=int(cast(int, payload["release_version"])),
        workflow_type=str(payload["workflow_type"]),
        workflow_build_id=str(payload["workflow_build_id"]),
        workflow_contract_version=int(cast(int, payload["workflow_contract_version"])),
        input_schema=cast(dict[str, object], payload["input_schema"]),
        output_schema=cast(dict[str, object], payload["output_schema"]),
        policy_references=tuple(cast(list[str], payload["policy_references"])),
        dependency_manifest=cast(dict[str, object], payload["dependency_manifest"]),
        checksum=str(payload["checksum"]),
        source_kind=str(payload["source_kind"]),
        status=str(payload["status"]),
    )


async def _verify_current_dependencies(
    session: AsyncSession, snapshot: AssembledReleaseSnapshot
) -> None:
    # Legacy permission/template versions keep their existing FK and candidate hash checks.
    references = [
        node.descriptor.reference
        for node in snapshot.dependency_manifest.nodes
        if node.descriptor.reference.kind in _VERSIONED_DEPENDENCIES
    ]
    if not references:
        return
    lookups = []
    for index, reference in enumerate(references):
        stable_name, version_name = _VERSIONED_DEPENDENCIES[reference.kind]
        stable, version = Base.metadata.tables[stable_name], Base.metadata.tables[version_name]
        lookups.append(
            select(
                literal(index).label("node_index"),
                stable.c.status,
                stable.c.organization_id,
                stable.c.workspace_id,
                version.c.snapshot,
                version.c.checksum,
                version.c.schema_version,
            )
            .join_from(
                stable,
                version,
                (stable.c.tenant_id == version.c.tenant_id) & (stable.c.id == version.c.object_id),
            )
            .where(
                version.c.tenant_id == reference.scope.tenant_id,
                version.c.object_id == reference.object_id,
                version.c.version == reference.version,
            )
        )
    # A single statement sees one committed state for the whole dependency manifest.
    rows = {row.node_index: row for row in await session.execute(union_all(*lookups))}
    for index, reference in enumerate(references):
        row = rows.get(index)
        if (
            row is None
            or row.status != "active"
            or row.checksum != reference.checksum
            or row.organization_id != reference.scope.organization_id
            or row.workspace_id != reference.scope.workspace_id
            or row.schema_version != reference.schema_version
            or hashlib.sha256(assembly_bytes(row.snapshot)).hexdigest() != reference.checksum
        ):
            raise InvalidMutation("release dependency is unavailable or damaged")
