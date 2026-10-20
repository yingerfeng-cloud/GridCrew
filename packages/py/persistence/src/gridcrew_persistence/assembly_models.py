"""M3 assembly and qualification facts; EmployeeRelease remains the only snapshot table."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base, TimestampMixin


class PositionVersion(Base):
    __tablename__ = "position_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "object_id"],
            ["positions.tenant_id", "positions.id"],
            name="fk_position_versions_position",
        ),
        CheckConstraint("version >= 1", name="ck_position_versions_version"),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_position_versions_checksum"),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    object_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EmployeeAssemblyDraft(TimestampMixin, Base):
    __tablename__ = "employee_assembly_drafts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_assembly_drafts_tenant_id"),
        UniqueConstraint("tenant_id", "employee_id", "id", name="uq_assembly_drafts_employee_id"),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["digital_employees.tenant_id", "digital_employees.id"],
            name="fk_assembly_drafts_employee",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_assembly_drafts_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_assembly_drafts_owner",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "id", "current_revision"],
            [
                "employee_assembly_draft_revisions.tenant_id",
                "employee_assembly_draft_revisions.draft_id",
                "employee_assembly_draft_revisions.revision",
            ],
            name="fk_assembly_draft_current_revision",
            use_alter=True,
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    owner_principal_id: Mapped[UUID] = mapped_column(nullable=False)
    current_revision: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)


class EmployeeAssemblyDraftRevision(Base):
    __tablename__ = "employee_assembly_draft_revisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "employee_id", "draft_id", "revision", name="uq_assembly_revision_employee"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "draft_id"],
            [
                "employee_assembly_drafts.tenant_id",
                "employee_assembly_drafts.employee_id",
                "employee_assembly_drafts.id",
            ],
            name="fk_assembly_revision_draft",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "position_id", "position_version"],
            [
                "position_versions.tenant_id",
                "position_versions.object_id",
                "position_versions.version",
            ],
            name="fk_assembly_revision_position",
        ),
        CheckConstraint("revision >= 1", name="ck_assembly_revision"),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_assembly_revision_checksum"),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    draft_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    position_id: Mapped[UUID] = mapped_column(nullable=False)
    position_version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EmployeeEvaluationContext(Base):
    __tablename__ = "employee_evaluation_contexts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "employee_id", "id", name="uq_evaluation_context_employee"),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id"],
            ["digital_employees.tenant_id", "digital_employees.id"],
            name="fk_evaluation_context_employee",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
            name="fk_evaluation_context_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_evaluation_context_principal",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    principal_id: Mapped[UUID] = mapped_column(nullable=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EmployeeReleaseEvaluationBinding(Base):
    __tablename__ = "employee_release_evaluation_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_releases.tenant_id",
                "employee_releases.digital_employee_id",
                "employee_releases.id",
            ],
            name="fk_release_evaluation_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "context_id"],
            [
                "employee_evaluation_contexts.tenant_id",
                "employee_evaluation_contexts.employee_id",
                "employee_evaluation_contexts.id",
            ],
            name="fk_release_evaluation_context",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    release_id: Mapped[UUID] = mapped_column(primary_key=True)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    context_id: Mapped[UUID] = mapped_column(nullable=False)


class EvaluationGateDecision(Base):
    __tablename__ = "evaluation_gate_decisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "employee_id", "release_id", "id", name="uq_evaluation_gate_release"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_releases.tenant_id",
                "employee_releases.digital_employee_id",
                "employee_releases.id",
            ],
            name="fk_evaluation_gate_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id", "publication_operation_id"],
            [
                "employee_publication_operations.tenant_id",
                "employee_publication_operations.employee_id",
                "employee_publication_operations.release_id",
                "employee_publication_operations.id",
            ],
            name="fk_evaluation_gate_publication_operation",
        ),
        UniqueConstraint(
            "tenant_id", "publication_operation_id", name="uq_evaluation_gate_publication_operation"
        ),
        CheckConstraint(
            "(decision='pending' AND publication_operation_id IS NULL "
            "AND source IS NULL AND source_checksum IS NULL) OR "
            "(decision IN ('passed','failed','unknown') AND publication_operation_id IS NOT NULL "
            "AND source IS NOT NULL AND source_checksum IS NOT NULL "
            "AND jsonb_typeof(source)='object' AND octet_length(source::text)<=32768 "
            "AND source_checksum ~ '^[0-9a-f]{64}$')",
            name="ck_evaluation_gate_publication_source",
        ),
        CheckConstraint(
            "candidate_checksum ~ '^[0-9a-f]{64}$' AND dependency_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_evaluation_gate_checksums",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    candidate_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    dependency_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    decision: Mapped[str] = mapped_column(String(32), server_default="pending", nullable=False)
    publication_operation_id: Mapped[UUID | None] = mapped_column(nullable=True)
    source: Mapped[dict[str, object] | None] = mapped_column(JSONB, nullable=True)
    source_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class EmployeeReleasePublication(Base):
    __tablename__ = "employee_release_publications"
    __table_args__ = (
        UniqueConstraint("tenant_id", "employee_id", "release_id", name="uq_publication_release"),
        UniqueConstraint("tenant_id", "operation_id", name="uq_publication_operation"),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_releases.tenant_id",
                "employee_releases.digital_employee_id",
                "employee_releases.id",
            ],
            name="fk_publication_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id", "evaluation_gate_id"],
            [
                "evaluation_gate_decisions.tenant_id",
                "evaluation_gate_decisions.employee_id",
                "evaluation_gate_decisions.release_id",
                "evaluation_gate_decisions.id",
            ],
            name="fk_publication_gate",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    candidate_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    dependency_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    evaluation_gate_id: Mapped[UUID] = mapped_column(nullable=False)
    published_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    operation_id: Mapped[UUID] = mapped_column(nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class EmployeeWorkspaceActivation(Base):
    __tablename__ = "employee_workspace_activations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "organization_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
            name="fk_activation_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_release_publications.tenant_id",
                "employee_release_publications.employee_id",
                "employee_release_publications.release_id",
            ],
            name="fk_activation_published_release",
        ),
        CheckConstraint("revision >= 1", name="ck_activation_revision"),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    employee_id: Mapped[UUID] = mapped_column(primary_key=True)
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    revision: Mapped[int] = mapped_column(Integer, server_default="1", nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, server_default="true", nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ReleaseDependencyReference(Base):
    __tablename__ = "release_dependency_references"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "release_id"],
            ["employee_releases.tenant_id", "employee_releases.id"],
            name="fk_release_dependency_release",
        ),
        CheckConstraint("version >= 1", name="ck_release_dependency_version"),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_release_dependency_checksum"),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    release_id: Mapped[UUID] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(64), primary_key=True)
    object_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column()
    workspace_id: Mapped[UUID | None] = mapped_column()
    descriptor: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class ReleaseDependencyEdge(Base):
    __tablename__ = "release_dependency_edges"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "release_id", "parent_kind", "parent_id", "parent_version"],
            [
                "release_dependency_references.tenant_id",
                "release_dependency_references.release_id",
                "release_dependency_references.kind",
                "release_dependency_references.object_id",
                "release_dependency_references.version",
            ],
            name="fk_dependency_edge_parent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "release_id", "child_kind", "child_id", "child_version"],
            [
                "release_dependency_references.tenant_id",
                "release_dependency_references.release_id",
                "release_dependency_references.kind",
                "release_dependency_references.object_id",
                "release_dependency_references.version",
            ],
            name="fk_dependency_edge_child",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    release_id: Mapped[UUID] = mapped_column(primary_key=True)
    parent_kind: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_id: Mapped[UUID] = mapped_column(primary_key=True)
    parent_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    child_kind: Mapped[str] = mapped_column(String(64), primary_key=True)
    child_id: Mapped[UUID] = mapped_column(primary_key=True)
    child_version: Mapped[int] = mapped_column(Integer, primary_key=True)


class EmployeeReleaseRevocation(Base):
    __tablename__ = "employee_release_revocations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "release_id", name="uq_release_revocation"),
        UniqueConstraint("tenant_id", "operation_id", name="uq_revocation_operation"),
        ForeignKeyConstraint(
            ["tenant_id", "revoked_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_release_revocation_actor_scope",
        ),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_release_revocation_request"),
        CheckConstraint(
            "length(reason) BETWEEN 1 AND 512 AND reason = btrim(reason)",
            name="ck_release_revocation_reason",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_releases.tenant_id",
                "employee_releases.digital_employee_id",
                "employee_releases.id",
            ],
            name="fk_revocation_release",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    revoked_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    revoked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    operation_id: Mapped[UUID] = mapped_column(nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)


class EmployeeActivationEvent(Base):
    __tablename__ = "employee_activation_events"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "employee_id",
            "workspace_id",
            "revision",
            name="uq_activation_event_revision",
        ),
        UniqueConstraint(
            "tenant_id", "operation_id", "workspace_id", name="uq_activation_event_operation"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "workspace_id"],
            [
                "employee_workspace_activations.tenant_id",
                "employee_workspace_activations.employee_id",
                "employee_workspace_activations.workspace_id",
            ],
            name="fk_activation_event_mapping",
            deferrable=True,
            initially="DEFERRED",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_activation_event_actor_scope",
        ),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_activation_event_request"),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_activation_event_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "previous_release_id"],
            [
                "employee_release_publications.tenant_id",
                "employee_release_publications.employee_id",
                "employee_release_publications.release_id",
            ],
            name="fk_activation_event_previous",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_release_publications.tenant_id",
                "employee_release_publications.employee_id",
                "employee_release_publications.release_id",
            ],
            name="fk_activation_event_release",
        ),
        CheckConstraint("revision >= 1", name="ck_activation_event_revision"),
        CheckConstraint(
            "action IN ('activate', 'rollout', 'disable', 'rollback')",
            name="ck_activation_event_action",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    operation_id: Mapped[UUID] = mapped_column(nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    previous_release_id: Mapped[UUID | None] = mapped_column()
    release_id: Mapped[UUID | None] = mapped_column()
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
