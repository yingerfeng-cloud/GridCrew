"""SQLAlchemy mappings for M0 metadata and M1 platform facts."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class PlatformMetadata(Base):
    __tablename__ = "gridcrew_platform_metadata"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    schema_version: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class Principal(TimestampMixin, Base):
    __tablename__ = "principals"
    __table_args__ = (
        CheckConstraint(
            "actor_type IN ('human', 'service', 'digital_employee', 'system')",
            name="ck_principals_actor_type",
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_principals_status"),
        CheckConstraint("version >= 1", name="ck_principals_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class Tenant(TimestampMixin, Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("status IN ('active', 'disabled')", name="ck_tenants_status"),
        CheckConstraint("version >= 1", name="ck_tenants_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class UserProfile(TimestampMixin, Base):
    __tablename__ = "user_profiles"

    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(256), nullable=False)


class ExternalIdentity(Base):
    __tablename__ = "external_identities"
    __table_args__ = (
        UniqueConstraint("issuer", "subject", name="uq_external_identities_issuer_subject"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    subject: Mapped[str] = mapped_column(String(512), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    last_authenticated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class TenantMembership(TimestampMixin, Base):
    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tenant_memberships_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "principal_id", name="uq_tenant_memberships_tenant_principal"
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_tenant_memberships_status"),
        CheckConstraint("version >= 1", name="ck_tenant_memberships_version"),
        Index("ix_tenant_memberships_principal", "principal_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class ServiceIdentity(TimestampMixin, Base):
    __tablename__ = "service_identities"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_service_identities_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "business_key", name="uq_service_identities_tenant_business_key"
        ),
        UniqueConstraint(
            "tenant_id", "principal_id", name="uq_service_identities_tenant_principal"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_service_identities_tenant_membership",
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_service_identities_status"),
        CheckConstraint("version >= 1", name="ck_service_identities_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    credential_ref: Mapped[str] = mapped_column(String(512), nullable=False)
    purpose: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class Organization(TimestampMixin, Base):
    __tablename__ = "organizations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_organizations_tenant_id_id"),
        UniqueConstraint("tenant_id", "business_key", name="uq_organizations_tenant_business_key"),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_organizations_parent_same_tenant",
        ),
        CheckConstraint("parent_id IS NULL OR parent_id <> id", name="ck_organizations_not_self"),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_organizations_status"),
        CheckConstraint("version >= 1", name="ck_organizations_version"),
        Index("ix_organizations_tenant_parent", "tenant_id", "parent_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_id: Mapped[UUID | None] = mapped_column()
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class OrganizationMembership(TimestampMixin, Base):
    __tablename__ = "organization_memberships"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "organization_id",
            "principal_id",
            name="uq_organization_memberships_scope",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_organization_memberships_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_organization_memberships_tenant_membership",
        ),
        CheckConstraint(
            "status IN ('active', 'disabled')", name="ck_organization_memberships_status"
        ),
        CheckConstraint("version >= 1", name="ck_organization_memberships_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class Workspace(TimestampMixin, Base):
    __tablename__ = "workspaces"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_workspaces_tenant_id_id"),
        UniqueConstraint("tenant_id", "business_key", name="uq_workspaces_tenant_business_key"),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_workspaces_organization",
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_workspaces_status"),
        CheckConstraint("version >= 1", name="ck_workspaces_version"),
        Index("ix_workspaces_tenant_organization", "tenant_id", "organization_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class WorkspaceMembership(TimestampMixin, Base):
    __tablename__ = "workspace_memberships"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "workspace_id", "principal_id", name="uq_workspace_memberships_scope"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_workspace_memberships_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_workspace_memberships_tenant_membership",
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_workspace_memberships_status"),
        CheckConstraint("version >= 1", name="ck_workspace_memberships_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class BrowserLoginTransaction(Base):
    __tablename__ = "browser_login_transactions"
    __table_args__ = (Index("ix_browser_login_transactions_expiry", "expires_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    state_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False, unique=True)
    browser_binding_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    nonce: Mapped[str] = mapped_column(String(256), nullable=False)
    pkce_verifier: Mapped[str] = mapped_column(String(256), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(1024), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class BrowserSession(Base):
    __tablename__ = "browser_sessions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["selected_tenant_id", "principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_browser_sessions_selected_membership",
        ),
        Index("ix_browser_sessions_expiry", "idle_expires_at", "absolute_expires_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    session_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False, unique=True)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    selected_tenant_id: Mapped[UUID | None] = mapped_column()
    csrf_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    idle_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    absolute_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AccessRole(TimestampMixin, Base):
    __tablename__ = "access_roles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_access_roles_tenant_id_id"),
        UniqueConstraint("tenant_id", "business_key", name="uq_access_roles_tenant_business_key"),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_access_roles_status"),
        CheckConstraint("version >= 1", name="ck_access_roles_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class PermissionPolicy(TimestampMixin, Base):
    __tablename__ = "permission_policies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_permission_policies_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "business_key", name="uq_permission_policies_tenant_business_key"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "id", "current_version"],
            [
                "permission_policy_versions.tenant_id",
                "permission_policy_versions.policy_id",
                "permission_policy_versions.version",
            ],
            name="fk_permission_policies_current_version",
            use_alter=True,
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    current_version: Mapped[int | None] = mapped_column(Integer)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)


class PermissionPolicyVersion(Base):
    __tablename__ = "permission_policy_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "policy_id"],
            ["permission_policies.tenant_id", "permission_policies.id"],
            name="fk_permission_policy_versions_policy",
        ),
        CheckConstraint("version >= 1", name="ck_permission_policy_versions_version"),
        CheckConstraint("effect IN ('allow', 'deny')", name="ck_permission_policy_versions_effect"),
        CheckConstraint("schema_version >= 1", name="ck_permission_policy_versions_schema"),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    policy_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    effect: Mapped[str] = mapped_column(String(16), nullable=False)
    actions: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    conditions: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RolePolicyBinding(Base):
    __tablename__ = "role_policy_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["access_roles.tenant_id", "access_roles.id"],
            name="fk_role_policy_bindings_role",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id", "policy_version"],
            [
                "permission_policy_versions.tenant_id",
                "permission_policy_versions.policy_id",
                "permission_policy_versions.version",
            ],
            name="fk_role_policy_bindings_policy_version",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    role_id: Mapped[UUID] = mapped_column(primary_key=True)
    policy_id: Mapped[UUID] = mapped_column(primary_key=True)
    policy_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class RoleAssignment(TimestampMixin, Base):
    __tablename__ = "role_assignments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_role_assignments_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "principal_id",
            "role_id",
            "scope_type",
            "organization_id",
            "workspace_id",
            name="uq_role_assignments_effective_scope",
            postgresql_nulls_not_distinct=True,
        ),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_role_assignments_membership",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["access_roles.tenant_id", "access_roles.id"],
            name="fk_role_assignments_role",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_role_assignments_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_role_assignments_workspace",
        ),
        CheckConstraint(
            "(scope_type = 'tenant' AND organization_id IS NULL AND workspace_id IS NULL) OR "
            "(scope_type = 'organization' AND organization_id IS NOT NULL AND "
            "workspace_id IS NULL) OR "
            "(scope_type = 'workspace' AND organization_id IS NULL AND "
            "workspace_id IS NOT NULL)",
            name="ck_role_assignments_scope",
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_role_assignments_status"),
        CheckConstraint("version >= 1", name="ck_role_assignments_version"),
        Index("ix_role_assignments_principal", "tenant_id", "principal_id", "status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    role_id: Mapped[UUID] = mapped_column(nullable=False)
    scope_type: Mapped[str] = mapped_column(String(32), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column()
    workspace_id: Mapped[UUID | None] = mapped_column()
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class PositionTemplate(TimestampMixin, Base):
    __tablename__ = "position_templates"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_position_templates_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "business_key", name="uq_position_templates_tenant_business_key"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "id", "current_version"],
            [
                "position_template_versions.tenant_id",
                "position_template_versions.template_id",
                "position_template_versions.version",
            ],
            name="fk_position_templates_current_version",
            use_alter=True,
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_position_templates_status"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    current_version: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)


class PositionTemplateVersion(Base):
    __tablename__ = "position_template_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "template_id"],
            ["position_templates.tenant_id", "position_templates.id"],
            name="fk_position_template_versions_template",
        ),
        CheckConstraint("version >= 1", name="ck_position_template_versions_version"),
        CheckConstraint("schema_version >= 1", name="ck_position_template_versions_schema"),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    template_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    responsibilities: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Position(TimestampMixin, Base):
    __tablename__ = "positions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_positions_tenant_id_id"),
        UniqueConstraint("tenant_id", "business_key", name="uq_positions_tenant_business_key"),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_positions_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "template_id", "template_version"],
            [
                "position_template_versions.tenant_id",
                "position_template_versions.template_id",
                "position_template_versions.version",
            ],
            name="fk_positions_template_version",
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_positions_status"),
        CheckConstraint("version >= 1", name="ck_positions_version"),
        Index("ix_positions_organization", "tenant_id", "organization_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    template_id: Mapped[UUID] = mapped_column(nullable=False)
    template_version: Mapped[int] = mapped_column(Integer, nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class DigitalEmployee(TimestampMixin, Base):
    __tablename__ = "digital_employees"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_digital_employees_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "business_key", name="uq_digital_employees_tenant_business_key"
        ),
        UniqueConstraint("tenant_id", "principal_id", name="uq_digital_employees_tenant_principal"),
        ForeignKeyConstraint(
            ["tenant_id", "principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_digital_employees_membership",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_digital_employees_owner_membership",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "position_id"],
            ["positions.tenant_id", "positions.id"],
            name="fk_digital_employees_position",
        ),
        CheckConstraint("active_release_id IS NULL", name="ck_digital_employees_no_m1_release"),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_digital_employees_status"),
        CheckConstraint("version >= 1", name="ck_digital_employees_version"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    owner_principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    position_id: Mapped[UUID] = mapped_column(nullable=False)
    active_release_id: Mapped[UUID | None] = mapped_column()
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class Artifact(TimestampMixin, Base):
    __tablename__ = "artifacts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_artifacts_tenant_id_id"),
        UniqueConstraint("tenant_id", "business_key", name="uq_artifacts_tenant_business_key"),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_artifacts_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "id", "current_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_artifacts_current_version",
            use_alter=True,
        ),
        CheckConstraint("status IN ('active', 'disabled')", name="ck_artifacts_status"),
        CheckConstraint("version >= 1", name="ck_artifacts_version"),
        Index("ix_artifacts_workspace", "tenant_id", "workspace_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    current_version: Mapped[int | None] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    updated_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class ArtifactUpload(Base):
    __tablename__ = "artifact_uploads"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_artifact_uploads_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "actor_id", "operation_id", name="uq_artifact_uploads_operation"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id"],
            ["artifacts.tenant_id", "artifacts.id"],
            name="fk_artifact_uploads_artifact",
        ),
        CheckConstraint(
            "state IN ('received', 'validated', 'staged', 'pending_storage', 'committed', "
            "'failed', 'aborted')",
            name="ck_artifact_uploads_state",
        ),
        CheckConstraint("schema_version >= 1", name="ck_artifact_uploads_schema"),
        CheckConstraint("size_bytes >= 0", name="ck_artifact_uploads_size"),
        Index("ix_artifact_uploads_state", "tenant_id", "state"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    operation_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    requested_metadata: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    staging_key: Mapped[str | None] = mapped_column(String(1024))
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    checksum: Mapped[str | None] = mapped_column(String(64))
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    error_code: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ArtifactVersion(Base):
    __tablename__ = "artifact_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id"],
            ["artifacts.tenant_id", "artifacts.id"],
            name="fk_artifact_versions_artifact",
        ),
        UniqueConstraint("object_key", name="uq_artifact_versions_object_key"),
        CheckConstraint("version >= 1", name="ck_artifact_versions_version"),
        CheckConstraint("size_bytes > 0", name="ck_artifact_versions_size"),
        CheckConstraint(
            "storage_status IN ('pending_storage', 'available', 'failed')",
            name="ck_artifact_versions_storage_status",
        ),
        CheckConstraint(
            "scan_status IN ('not_scanned', 'clean', 'blocked', 'failed')",
            name="ck_artifact_versions_scan_status",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    artifact_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    object_key: Mapped[str] = mapped_column(String(1024), nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    media_type: Mapped[str] = mapped_column(String(128), nullable=False)
    storage_status: Mapped[str] = mapped_column(String(32), nullable=False)
    scan_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="not_scanned", server_default="not_scanned"
    )
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class Evidence(Base):
    __tablename__ = "evidence"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_evidence_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_evidence_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_evidence_workspace",
        ),
        CheckConstraint(
            "(workspace_id IS NULL AND organization_id IS NULL) OR workspace_id IS NOT NULL",
            name="ck_evidence_scope",
        ),
        CheckConstraint("schema_version >= 1", name="ck_evidence_schema"),
        CheckConstraint(
            "verification_status IN ('unverified', 'verified', 'failed')",
            name="ck_evidence_verification_status",
        ),
        Index("ix_evidence_tenant_created", "tenant_id", "created_at"),
        Index(
            "ix_evidence_organization_created",
            "tenant_id",
            "organization_id",
            "created_at",
        ),
        Index(
            "ix_evidence_workspace_created",
            "tenant_id",
            "workspace_id",
            "created_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column()
    workspace_id: Mapped[UUID | None] = mapped_column()
    source_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[str] = mapped_column(String(1024), nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(256))
    service_or_model_version: Mapped[str | None] = mapped_column(String(256))
    data_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    verification_status: Mapped[str] = mapped_column(String(32), nullable=False)
    verification_details: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ArtifactEvidenceLink(Base):
    __tablename__ = "artifact_evidence_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_artifact_evidence_links_artifact_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            name="fk_artifact_evidence_links_evidence",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_artifact_evidence_links_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "artifact_id",
            "artifact_version",
            "evidence_id",
            "relation_type",
            name="uq_artifact_evidence_links_relation",
        ),
        CheckConstraint(
            "(status = 'active' AND revoked_by IS NULL AND revoked_at IS NULL) OR "
            "(status = 'revoked' AND revoked_by IS NOT NULL AND revoked_at IS NOT NULL)",
            name="ck_artifact_evidence_links_revocation",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    relation_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    revoked_by: Mapped[UUID | None] = mapped_column(ForeignKey("principals.id"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_audit_events_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_audit_events_workspace",
        ),
        CheckConstraint("schema_version >= 1", name="ck_audit_events_schema"),
        Index("ix_audit_events_tenant_occurred", "tenant_id", "occurred_at"),
        Index(
            "ix_audit_events_organization_occurred",
            "tenant_id",
            "organization_id",
            "occurred_at",
        ),
        Index(
            "ix_audit_events_workspace_occurred",
            "tenant_id",
            "workspace_id",
            "occurred_at",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column()
    workspace_id: Mapped[UUID | None] = mapped_column()
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(256), nullable=False)
    object_type: Mapped[str] = mapped_column(String(128), nullable=False)
    object_id: Mapped[UUID] = mapped_column(nullable=False)
    before_summary: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    after_summary: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    policy_versions: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    correlation_id: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SecurityAuditEvent(Base):
    __tablename__ = "security_audit_events"
    __table_args__ = (Index("ix_security_audit_events_occurred", "occurred_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID | None] = mapped_column(ForeignKey("tenants.id"))
    principal_id: Mapped[UUID | None] = mapped_column(ForeignKey("principals.id"))
    category: Mapped[str] = mapped_column(String(128), nullable=False)
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class OutboxEvent(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_outbox_events_idempotency"),
        CheckConstraint("schema_version >= 1", name="ck_outbox_events_schema"),
        CheckConstraint("aggregate_version >= 1", name="ck_outbox_events_aggregate_version"),
        CheckConstraint("attempt_count >= 0", name="ck_outbox_events_attempt_count"),
        CheckConstraint(
            "status IN ('pending', 'leased', 'delivered', 'quarantined')",
            name="ck_outbox_events_status",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_outbox_events_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_outbox_events_workspace",
        ),
        Index("ix_outbox_events_claim", "status", "available_at", "lease_expires_at"),
    )

    event_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    event_type: Mapped[str] = mapped_column(String(256), nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    organization_id: Mapped[UUID | None] = mapped_column()
    workspace_id: Mapped[UUID | None] = mapped_column()
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    producer: Mapped[str] = mapped_column(String(128), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(256), nullable=False)
    causation_id: Mapped[str | None] = mapped_column(String(256))
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(256), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(128), nullable=False)
    aggregate_id: Mapped[UUID] = mapped_column(nullable=False)
    aggregate_version: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(256))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(128))


class InboxReceipt(Base):
    __tablename__ = "inbox_receipts"

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    consumer_name: Mapped[str] = mapped_column(String(256), primary_key=True)
    event_id: Mapped[UUID] = mapped_column(primary_key=True)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    result: Mapped[str] = mapped_column(String(32), nullable=False)


class ProjectionCheckpoint(Base):
    __tablename__ = "projection_checkpoints"
    __table_args__ = (CheckConstraint("applied_version >= 1", name="ck_projection_version"),)

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    projector_name: Mapped[str] = mapped_column(String(256), primary_key=True)
    aggregate_type: Mapped[str] = mapped_column(
        String(128), primary_key=True, default="legacy", server_default="legacy"
    )
    aggregate_id: Mapped[UUID] = mapped_column(primary_key=True)
    applied_version: Mapped[int] = mapped_column(Integer, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
