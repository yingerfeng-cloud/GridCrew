"""Independent M3 registry/policy tables sharing only mapping mechanics."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from gridcrew_persistence.models import Base, TimestampMixin


class VersionedObjectMixin(TimestampMixin):
    __tablename__: str
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column()
    workspace_id: Mapped[UUID | None] = mapped_column()
    owner_principal_id: Mapped[UUID] = mapped_column(nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, server_default="active")
    revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    current_version: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    @declared_attr.directive
    def __table_args__(cls) -> tuple[object, ...]:
        table = cls.__tablename__
        return (
            UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id"),
            UniqueConstraint("tenant_id", "business_key", name=f"uq_{table}_key"),
            ForeignKeyConstraint(
                ["tenant_id", "organization_id"],
                ["organizations.tenant_id", "organizations.id"],
                name=f"fk_{table}_organization",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "organization_id", "workspace_id"],
                ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
                name=f"fk_{table}_workspace",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "owner_principal_id"],
                ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
                name=f"fk_{table}_owner",
            ),
            CheckConstraint(
                "workspace_id IS NULL OR organization_id IS NOT NULL", name=f"ck_{table}_scope"
            ),
            CheckConstraint("status IN ('active', 'disabled')", name=f"ck_{table}_status"),
            CheckConstraint("revision >= 1", name=f"ck_{table}_revision"),
            ForeignKeyConstraint(
                ["tenant_id", "id", "current_version"],
                [
                    f"{STABLE_TABLES[table]}.tenant_id",
                    f"{STABLE_TABLES[table]}.object_id",
                    f"{STABLE_TABLES[table]}.version",
                ],
                name=f"fk_{table}_current_version",
                use_alter=True,
            ),
        )


class ImmutableVersionMixin:
    __tablename__: str
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    object_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    @declared_attr.directive
    def __table_args__(cls) -> tuple[object, ...]:
        table = cls.__tablename__
        stable = VERSION_TABLES[table]
        return (
            ForeignKeyConstraint(
                ["tenant_id", "object_id"],
                [f"{stable}.tenant_id", f"{stable}.id"],
                name=f"fk_{table}_object",
            ),
            CheckConstraint("version >= 1 AND schema_version = 1", name=f"ck_{table}_version"),
            CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name=f"ck_{table}_checksum"),
            CheckConstraint(
                "jsonb_typeof(snapshot) = 'object' AND octet_length(snapshot::text) <= 131072",
                name=f"ck_{table}_snapshot",
            ),
        )


# Each type has its own stable object, version table and foreign key identity.
VERSION_TABLES = {
    "skill_versions": "skills",
    "workflow_definition_versions": "workflow_definitions",
    "tool_versions": "tools",
    "connector_versions": "connectors",
    "model_policy_versions": "model_policies",
    "autonomy_policy_versions": "autonomy_policies",
    "memory_policy_versions": "memory_policies",
    "data_scope_policy_versions": "data_scope_policies",
    "prompt_template_versions": "prompt_templates",
    "connector_environment_bindings": "connector_environments",
    "knowledge_snapshot_versions": "knowledge_snapshots",
}
STABLE_TABLES = {stable: versions for versions, stable in VERSION_TABLES.items()}


class Skill(VersionedObjectMixin, Base):
    __tablename__ = "skills"


class SkillVersion(ImmutableVersionMixin, Base):
    __tablename__ = "skill_versions"


class WorkflowDefinition(VersionedObjectMixin, Base):
    __tablename__ = "workflow_definitions"


class WorkflowDefinitionVersion(ImmutableVersionMixin, Base):
    __tablename__ = "workflow_definition_versions"


class Tool(VersionedObjectMixin, Base):
    __tablename__ = "tools"


class ToolVersion(ImmutableVersionMixin, Base):
    __tablename__ = "tool_versions"


class Connector(VersionedObjectMixin, Base):
    __tablename__ = "connectors"


class ConnectorVersion(ImmutableVersionMixin, Base):
    __tablename__ = "connector_versions"


class ModelPolicy(VersionedObjectMixin, Base):
    __tablename__ = "model_policies"


class ModelPolicyVersion(ImmutableVersionMixin, Base):
    __tablename__ = "model_policy_versions"


class AutonomyPolicy(VersionedObjectMixin, Base):
    __tablename__ = "autonomy_policies"


class AutonomyPolicyVersion(ImmutableVersionMixin, Base):
    __tablename__ = "autonomy_policy_versions"


class MemoryPolicy(VersionedObjectMixin, Base):
    __tablename__ = "memory_policies"


class MemoryPolicyVersion(ImmutableVersionMixin, Base):
    __tablename__ = "memory_policy_versions"


class DataScopePolicy(VersionedObjectMixin, Base):
    __tablename__ = "data_scope_policies"


class DataScopePolicyVersion(ImmutableVersionMixin, Base):
    __tablename__ = "data_scope_policy_versions"


class PromptTemplate(VersionedObjectMixin, Base):
    __tablename__ = "prompt_templates"


class PromptTemplateVersion(ImmutableVersionMixin, Base):
    __tablename__ = "prompt_template_versions"


class ConnectorEnvironment(VersionedObjectMixin, Base):
    __tablename__ = "connector_environments"


class ConnectorEnvironmentBinding(ImmutableVersionMixin, Base):
    __tablename__ = "connector_environment_bindings"

    connector_id: Mapped[UUID] = mapped_column(nullable=False)
    connector_version: Mapped[int] = mapped_column(Integer, nullable=False)
    endpoint_allowlist: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    endpoint_allowlist_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    credential_ref: Mapped[str | None] = mapped_column(String(512))

    @declared_attr.directive
    def __table_args__(cls) -> tuple[object, ...]:
        return (
            *super().__table_args__,
            ForeignKeyConstraint(
                ["tenant_id", "connector_id", "connector_version"],
                [
                    "connector_versions.tenant_id",
                    "connector_versions.object_id",
                    "connector_versions.version",
                ],
                name="fk_connector_environment_connector",
            ),
            CheckConstraint(
                "jsonb_typeof(endpoint_allowlist) = 'array' "
                "AND jsonb_array_length(endpoint_allowlist) BETWEEN 1 AND 16 "
                "AND endpoint_allowlist_checksum ~ '^[0-9a-f]{64}$'",
                name="ck_connector_environment_allowlist",
            ),
            CheckConstraint(
                "credential_ref IS NULL OR credential_ref ~ '^(env|secret):[a-zA-Z0-9_./-]+$'",
                name="ck_connector_environment_credential_ref",
            ),
        )


class KnowledgeSnapshot(VersionedObjectMixin, Base):
    __tablename__ = "knowledge_snapshots"


class KnowledgeSnapshotVersion(ImmutableVersionMixin, Base):
    __tablename__ = "knowledge_snapshot_versions"


class KnowledgeSnapshotItem(Base):
    __tablename__ = "knowledge_snapshot_items"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "snapshot_id", "snapshot_version"],
            [
                "knowledge_snapshot_versions.tenant_id",
                "knowledge_snapshot_versions.object_id",
                "knowledge_snapshot_versions.version",
            ],
            name="fk_knowledge_items_snapshot",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_knowledge_items_artifact",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            name="fk_knowledge_items_evidence",
        ),
        CheckConstraint(
            "(artifact_id IS NOT NULL AND artifact_version IS NOT NULL "
            "AND artifact_version >= 1 AND evidence_id IS NULL) "
            "OR (artifact_id IS NULL AND artifact_version IS NULL AND evidence_id IS NOT NULL)",
            name="ck_knowledge_items_source",
        ),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_knowledge_items_checksum"),
        CheckConstraint(
            "read_purpose IN ('task_context', 'evaluation_context', 'assembly_reference')",
            name="ck_knowledge_items_purpose",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    snapshot_id: Mapped[UUID] = mapped_column(primary_key=True)
    snapshot_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    artifact_id: Mapped[UUID | None] = mapped_column()
    artifact_version: Mapped[int | None] = mapped_column(Integer)
    evidence_id: Mapped[UUID | None] = mapped_column()
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    data_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    read_purpose: Mapped[str] = mapped_column(String(64), nullable=False)


class DataScopePermissionReference(Base):
    __tablename__ = "data_scope_permission_references"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "object_id", "version"],
            [
                "data_scope_policy_versions.tenant_id",
                "data_scope_policy_versions.object_id",
                "data_scope_policy_versions.version",
            ],
            name="fk_data_scope_permission_parent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "permission_policy_id", "permission_version"],
            [
                "permission_policy_versions.tenant_id",
                "permission_policy_versions.policy_id",
                "permission_policy_versions.version",
            ],
            name="fk_data_scope_permission_target",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    object_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    permission_policy_id: Mapped[UUID] = mapped_column(primary_key=True)
    permission_version: Mapped[int] = mapped_column(Integer, primary_key=True)


class DataScopeWorkspaceReference(Base):
    __tablename__ = "data_scope_workspace_references"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "object_id", "version"],
            [
                "data_scope_policy_versions.tenant_id",
                "data_scope_policy_versions.object_id",
                "data_scope_policy_versions.version",
            ],
            name="fk_data_scope_workspace_parent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
            name="fk_data_scope_workspace_target",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    object_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(primary_key=True)
