"""Atomic candidate construction in the existing Release table with a private sandbox."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from uuid import UUID, uuid4

from gridcrew_application import ActorContext, InvalidMutation, MutationMetadata, ResourceNotFound
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.employee_assembly import (
    AssemblyEmployeeSource,
    AssemblySnapshotInvalid,
    CandidatePreparation,
)
from gridcrew_application.platform import VersionConflict
from gridcrew_application.registry_resolution import ResolvedDependency
from gridcrew_application.workforce import _template_document
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.employee_assembly import (
    AssembledReleaseSnapshot,
    AssemblyCandidateHistoryView,
    AssemblyCandidateView,
    ReleaseDependencyManifest,
    assembly_bytes,
)
from gridcrew_domain.assembly import DependencyDescriptor
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.assembly_models import (
    EmployeeAssemblyDraft,
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
    EmployeeReleasePublication,
    EvaluationGateDecision,
    PositionVersion,
    ReleaseDependencyEdge,
    ReleaseDependencyReference,
)
from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.employee_assembly import _draft, _locked_source, _position
from gridcrew_persistence.execution import _VERSIONED_DEPENDENCIES
from gridcrew_persistence.models import (
    Base,
    DigitalEmployee,
    EmployeeRelease,
    EmployeeReleasePolicyReference,
    Position,
    PositionTemplate,
    PositionTemplateVersion,
    Principal,
    ServiceIdentity,
    TenantMembership,
    Workspace,
    WorkspaceMembership,
)
from gridcrew_persistence.position_blueprints import read_blueprint
from gridcrew_persistence.runtime_policies import _permission


async def position_dependency(
    session: AsyncSession,
    tenant_id: UUID,
    ref: AssetVersionContract,
    *,
    lock: bool = False,
) -> ResolvedDependency | None:
    if ref.scope.tenant_id != tenant_id or ref.scope.workspace_id is not None:
        return None
    if ref.kind == "position":
        query = (
            select(Position, PositionVersion)
            .join(
                PositionVersion,
                (PositionVersion.tenant_id == Position.tenant_id)
                & (PositionVersion.object_id == Position.id),
            )
            .where(
                Position.tenant_id == tenant_id,
                Position.id == ref.object_id,
                PositionVersion.version == ref.version,
            )
        )
        row = (
            await session.execute(query.with_for_update(read=True, of=Position) if lock else query)
        ).one_or_none()
        if row is None:
            return None
        stable, version = row
        _position(version)
        body = version.snapshot
        template_id, template_version = (
            UUID(str(body["template_id"])),
            int(str(body["template_version"])),
        )
        template = await session.scalar(
            select(PositionTemplateVersion).where(
                PositionTemplateVersion.tenant_id == tenant_id,
                PositionTemplateVersion.template_id == template_id,
                PositionTemplateVersion.version == template_version,
            )
        )
        if template is None or ref.scope.organization_id != UUID(str(body["organization_id"])):
            return None
        dependency = AssetVersionContract(
            kind="position_template",
            object_id=template_id,
            version=template_version,
            checksum=template.checksum,
            schema_version=template.schema_version,
            scope=AssetScopeContract(tenant_id=tenant_id),
        )
        actual = ref.model_copy(update={"checksum": version.checksum})
        return ResolvedDependency(
            DependencyDescriptor(asset_reference_from_contract(actual)),
            (DependencyDescriptor(asset_reference_from_contract(dependency)),),
            stable.status == "active",
        )
    if ref.kind != "position_template" or ref.scope.organization_id is not None:
        return None
    template_query = (
        select(PositionTemplate, PositionTemplateVersion)
        .join(
            PositionTemplateVersion,
            (PositionTemplateVersion.tenant_id == PositionTemplate.tenant_id)
            & (PositionTemplateVersion.template_id == PositionTemplate.id),
        )
        .where(
            PositionTemplate.tenant_id == tenant_id,
            PositionTemplate.id == ref.object_id,
            PositionTemplateVersion.version == ref.version,
        )
    )
    template_row = (
        await session.execute(
            template_query.with_for_update(read=True, of=PositionTemplate)
            if lock
            else template_query
        )
    ).one_or_none()
    if template_row is None:
        return None
    stable_template, version_template = template_row
    items = version_template.responsibilities.get("items")
    if not isinstance(items, list) or any(not isinstance(item, str) for item in items):
        raise AssemblySnapshotInvalid("Position template responsibilities are invalid")
    blueprint = read_blueprint(version_template)
    if blueprint is None:
        _, sha = _template_document(version_template.name, items, version_template.schema_version)
    else:
        sha = version_template.checksum
    if sha != version_template.checksum:
        raise AssemblySnapshotInvalid("Position template checksum is damaged")
    actual = ref.model_copy(
        update={"checksum": sha, "schema_version": version_template.schema_version}
    )
    return ResolvedDependency(
        DependencyDescriptor(asset_reference_from_contract(actual)),
        (),
        stable_template.status == "active",
    )


async def candidate_receipt(
    session: AsyncSession,
    context: ActorContext,
    metadata: MutationMetadata,
) -> AssemblyCandidateView | None:
    replay = await replay_result(session, context, metadata, "employee_assembly_candidate")
    if replay is None:
        return None
    result = await candidate_view(session, context.tenant_id, UUID(str(replay["release_id"])))
    if result is None or result.checksum != replay["checksum"]:
        raise AssemblySnapshotInvalid("Candidate replay reference is invalid")
    return result


async def candidate_view(
    session: AsyncSession,
    tenant_id: UUID,
    release_id: UUID,
) -> AssemblyCandidateView | None:
    row = (
        await session.execute(
            select(EmployeeRelease, EmployeeEvaluationContext)
            .join(
                EmployeeReleaseEvaluationBinding,
                (EmployeeReleaseEvaluationBinding.tenant_id == EmployeeRelease.tenant_id)
                & (EmployeeReleaseEvaluationBinding.release_id == EmployeeRelease.id),
            )
            .join(
                EmployeeEvaluationContext,
                (EmployeeEvaluationContext.tenant_id == EmployeeReleaseEvaluationBinding.tenant_id)
                & (EmployeeEvaluationContext.id == EmployeeReleaseEvaluationBinding.context_id),
            )
            .where(EmployeeRelease.tenant_id == tenant_id, EmployeeRelease.id == release_id)
        )
    ).one_or_none()
    if row is None:
        return None
    release, context = row
    try:
        snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
        if (
            snapshot.employee_id != release.digital_employee_id
            or snapshot.release_version != release.release_version
            or snapshot.scope.tenant_id != tenant_id
            or release.source_kind != "assembly"
            or snapshot.draft_id != release.draft_id
            or snapshot.draft_revision != release.draft_revision
            or snapshot.dependency_checksum != release.dependency_checksum
            or snapshot.dependency_manifest.model_dump(mode="json") != release.dependency_manifest
            or snapshot.input_schema != release.input_schema
            or snapshot.output_schema != release.output_schema
            or snapshot.workflow.type != release.workflow_type
            or snapshot.workflow.build_id != release.workflow_build_id
            or snapshot.workflow.contract_version != release.workflow_contract_version
            or context.employee_id != snapshot.employee_id
            or context.organization_id != snapshot.scope.organization_id
        ):
            raise ValueError("candidate column integrity")
        return AssemblyCandidateView(
            release_id=release.id,
            snapshot=snapshot,
            checksum=release.checksum,
            evaluation_context_id=context.id,
            evaluation_principal_id=context.principal_id,
            evaluation_workspace_id=context.workspace_id,
        )
    except (TypeError, ValueError) as error:
        raise AssemblySnapshotInvalid("Persisted candidate failed integrity checks") from error


async def candidate_history(
    session: AsyncSession, tenant_id: UUID, release_id: UUID
) -> AssemblyCandidateHistoryView | None:
    view = await candidate_view(session, tenant_id, release_id)
    if view is None:
        return None
    release = await session.scalar(
        select(EmployeeRelease).where(
            EmployeeRelease.tenant_id == tenant_id, EmployeeRelease.id == release_id
        )
    )
    if release is None:
        return None
    publication = await session.scalar(
        select(EmployeeReleasePublication).where(
            EmployeeReleasePublication.tenant_id == tenant_id,
            EmployeeReleasePublication.release_id == release_id,
        )
    )
    gate = await session.scalar(
        select(EvaluationGateDecision)
        .where(
            EvaluationGateDecision.tenant_id == tenant_id,
            EvaluationGateDecision.release_id == release_id,
        )
        .order_by(EvaluationGateDecision.created_at.desc(), EvaluationGateDecision.id.desc())
        .limit(1)
    )
    for fact in (publication, gate):
        if fact is not None and (
            fact.employee_id != view.snapshot.employee_id
            or fact.candidate_checksum != view.checksum
            or fact.dependency_checksum != view.snapshot.dependency_checksum
        ):
            raise AssemblySnapshotInvalid("Candidate history fact checksum does not match")
    if release.assembled_at is None or release.assembled_by is None:
        raise AssemblySnapshotInvalid("Candidate assembly fact is missing")
    try:
        return AssemblyCandidateHistoryView.model_validate(
            {
                "receipt": view,
                "status": release.status,
                "assembled_at": release.assembled_at,
                "assembled_by": release.assembled_by,
                "revoked_at": release.revoked_at,
                "publication_id": publication.id if publication else None,
                "published_at": publication.published_at if publication else None,
                "evaluation_gate_id": gate.id if gate else None,
                "evaluation_gate_decision": gate.decision if gate else None,
            }
        )
    except ValueError as error:
        raise AssemblySnapshotInvalid("Candidate history state failed integrity checks") from error


async def _lock_manifest(
    session: AsyncSession, context: ActorContext, prepared: CandidatePreparation
) -> None:
    await lock_dependency_manifest(session, context, prepared.manifest)


async def lock_dependency_manifest(
    session: AsyncSession, context: ActorContext, manifest: ReleaseDependencyManifest
) -> None:
    """Use the original dependency locks for candidate creation and publication."""
    for node in sorted(
        manifest.nodes,
        key=lambda n: (n.descriptor.reference.kind, str(n.descriptor.reference.object_id)),
    ):
        ref = node.descriptor.reference
        if ref.scope.tenant_id != context.tenant_id:
            raise InvalidMutation("Candidate contains a foreign reference")
        if ref.kind in {"position", "position_template"}:
            value = await position_dependency(session, context.tenant_id, ref, lock=True)
            if (
                value is None
                or not value.available
                or value.descriptor.reference != asset_reference_from_contract(ref)
            ):
                raise InvalidMutation("Candidate Position or template is no longer available")
            continue
        if ref.kind == "permission_policy":
            policy = await _permission(session, context.tenant_id, ref, lock=True)
            if policy is None or policy.checksum != ref.checksum:
                raise InvalidMutation("Candidate permission version is unavailable")
            continue
        names = _VERSIONED_DEPENDENCIES.get(ref.kind)
        if names is None:
            raise InvalidMutation("Unsupported candidate dependency")
        stable, version = (Base.metadata.tables[name] for name in names)
        row = (
            await session.execute(
                select(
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
                    (stable.c.tenant_id == version.c.tenant_id)
                    & (stable.c.id == version.c.object_id),
                )
                .where(
                    version.c.tenant_id == context.tenant_id,
                    version.c.object_id == ref.object_id,
                    version.c.version == ref.version,
                )
                .with_for_update(read=True, of=stable)
            )
        ).one_or_none()
        if (
            row is None
            or row.status != "active"
            or row.checksum != ref.checksum
            or row.schema_version != ref.schema_version
            or row.organization_id != ref.scope.organization_id
            or row.workspace_id != ref.scope.workspace_id
            or hashlib.sha256(assembly_bytes(row.snapshot)).hexdigest() != ref.checksum
        ):
            raise InvalidMutation("Candidate dependency changed before construction")


async def create_candidate(
    session: AsyncSession,
    context: ActorContext,
    source: AssemblyEmployeeSource,
    prepared: CandidatePreparation,
    metadata: MutationMetadata,
) -> AssemblyCandidateView:
    await lock_idempotency(session, context, metadata)
    # Exclusive employee lock serializes the one existing Release sequence, including imports.
    employee = await session.scalar(
        select(DigitalEmployee)
        .where(
            DigitalEmployee.tenant_id == context.tenant_id,
            DigitalEmployee.id == source.identity.employee_id,
        )
        .with_for_update()
    )
    if employee is None:
        raise ResourceNotFound("Employee not found")
    await _locked_source(session, context, source)
    replay = await candidate_receipt(session, context, metadata)
    if replay is not None:
        return replay
    draft = await session.scalar(
        select(EmployeeAssemblyDraft)
        .where(
            EmployeeAssemblyDraft.tenant_id == context.tenant_id,
            EmployeeAssemblyDraft.id == prepared.draft.snapshot.draft_id,
        )
        .with_for_update()
    )
    if draft is None or draft.employee_id != employee.id:
        raise ResourceNotFound("Assembly draft not found")
    current = await _draft(session, context.tenant_id, draft.id)
    if (
        current is None
        or current.snapshot != prepared.draft.snapshot
        or current.checksum != prepared.draft.checksum
        or current.snapshot.employee != source.identity
        or current.snapshot.scope != prepared.manifest.scope
    ):
        raise VersionConflict("Draft or identity changed during candidate construction")
    await _lock_manifest(session, context, prepared)
    last = await session.scalar(
        select(func.max(EmployeeRelease.release_version)).where(
            EmployeeRelease.tenant_id == context.tenant_id,
            EmployeeRelease.digital_employee_id == employee.id,
        )
    )
    number = (last or 0) + 1
    if number > 2147483647:
        raise InvalidMutation("Employee Release sequence exhausted")
    manifest = prepared.manifest.model_dump(mode="json")
    snapshot = AssembledReleaseSnapshot.model_validate(
        {
            "scope": current.snapshot.scope.model_dump(mode="json"),
            "employee_id": str(employee.id),
            "release_version": number,
            "draft_id": str(draft.id),
            "draft_revision": current.snapshot.revision,
            "draft_checksum": current.checksum,
            "employee": current.snapshot.employee.model_dump(mode="json"),
            "content": current.snapshot.content.model_dump(mode="json"),
            "workflow": prepared.workflow.model_dump(mode="json"),
            "input_schema": prepared.input_schema,
            "output_schema": prepared.output_schema,
            "policy_references": sorted(
                f"{r.object_id}:{r.version}" for r in current.snapshot.content.permission_policies
            ),
            "dependency_manifest": manifest,
            "dependency_checksum": hashlib.sha256(assembly_bytes(manifest)).hexdigest(),
        }
    )
    body = snapshot.model_dump(mode="json")
    sha = hashlib.sha256(assembly_bytes(body)).hexdigest()
    release_id, context_id, workspace_id, principal_id = uuid4(), uuid4(), uuid4(), uuid4()
    creator = context.principal_id
    session.add(
        Principal(
            id=principal_id,
            actor_type="service",
            status="active",
            display_name=f"Evaluation {employee.business_key} v{number}",
        )
    )
    session.add(
        Workspace(
            id=workspace_id,
            tenant_id=context.tenant_id,
            organization_id=draft.organization_id,
            business_key=f"evaluation-{context_id}",
            name=f"Evaluation {employee.business_key} v{number}",
            created_by=creator,
            updated_by=creator,
        )
    )
    await session.flush()
    session.add(
        TenantMembership(
            tenant_id=context.tenant_id,
            principal_id=principal_id,
            created_by=creator,
            updated_by=creator,
        )
    )
    await session.flush()
    # This internal reference is a context binding, never a provisioned login credential.
    # No role assignments, business memberships, tokens or shared provider keys are issued.
    session.add(
        ServiceIdentity(
            tenant_id=context.tenant_id,
            principal_id=principal_id,
            business_key=f"evaluation-{context_id}",
            credential_ref=f"internal:employee-evaluation-context:{context_id}",
            purpose="employee_candidate_evaluation",
            created_by=creator,
            updated_by=creator,
        )
    )
    session.add(
        WorkspaceMembership(
            tenant_id=context.tenant_id,
            workspace_id=workspace_id,
            principal_id=principal_id,
            created_by=creator,
        )
    )
    await session.flush()
    session.add(
        EmployeeEvaluationContext(
            id=context_id,
            tenant_id=context.tenant_id,
            employee_id=employee.id,
            organization_id=draft.organization_id,
            workspace_id=workspace_id,
            principal_id=principal_id,
            created_by=creator,
        )
    )
    session.add(
        EmployeeRelease(
            id=release_id,
            tenant_id=context.tenant_id,
            digital_employee_id=employee.id,
            release_version=number,
            workflow_type=snapshot.workflow.type,
            workflow_build_id=snapshot.workflow.build_id,
            workflow_contract_version=snapshot.workflow.contract_version,
            input_schema=snapshot.input_schema,
            output_schema=snapshot.output_schema,
            dependency_manifest=manifest,
            snapshot=body,
            checksum=sha,
            source_kind="assembly",
            status="executable",
            imported_by=None,
            imported_at=None,
            assembled_by=creator,
            assembled_at=datetime.now(UTC),
            draft_id=draft.id,
            draft_revision=current.snapshot.revision,
            dependency_checksum=snapshot.dependency_checksum,
        )
    )
    await session.flush()
    for node in prepared.manifest.nodes:
        ref = node.descriptor.reference
        session.add(
            ReleaseDependencyReference(
                tenant_id=context.tenant_id,
                release_id=release_id,
                kind=ref.kind,
                object_id=ref.object_id,
                version=ref.version,
                checksum=ref.checksum,
                organization_id=ref.scope.organization_id,
                workspace_id=ref.scope.workspace_id,
                descriptor=node.descriptor.model_dump(mode="json"),
            )
        )
    await session.flush()
    for node in prepared.manifest.nodes:
        ref = node.descriptor.reference
        for dep in node.dependencies:
            child = dep.reference
            session.add(
                ReleaseDependencyEdge(
                    tenant_id=context.tenant_id,
                    release_id=release_id,
                    parent_kind=ref.kind,
                    parent_id=ref.object_id,
                    parent_version=ref.version,
                    child_kind=child.kind,
                    child_id=child.object_id,
                    child_version=child.version,
                )
            )
    for ref in current.snapshot.content.permission_policies:
        session.add(
            EmployeeReleasePolicyReference(
                tenant_id=context.tenant_id,
                employee_release_id=release_id,
                policy_id=ref.object_id,
                policy_version=ref.version,
            )
        )
    session.add(
        EmployeeReleaseEvaluationBinding(
            tenant_id=context.tenant_id,
            employee_id=employee.id,
            release_id=release_id,
            context_id=context_id,
        )
    )
    await session.flush()
    view = AssemblyCandidateView(
        release_id=release_id,
        snapshot=snapshot,
        checksum=sha,
        evaluation_context_id=context_id,
        evaluation_principal_id=principal_id,
        evaluation_workspace_id=workspace_id,
    )
    await append_change(
        session,
        context=context,
        metadata=metadata,
        object_type="employee_assembly_candidate",
        object_id=release_id,
        object_version=number,
        before=None,
        organization_id=draft.organization_id,
        workspace_id=None,
        result={
            "release_id": str(release_id),
            "checksum": sha,
            "draft_id": str(draft.id),
            "draft_revision": current.snapshot.revision,
            "dependency_checksum": snapshot.dependency_checksum,
            "evaluation_context_id": str(context_id),
        },
    )
    return view
