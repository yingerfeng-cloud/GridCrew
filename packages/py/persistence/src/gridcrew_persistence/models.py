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
    text,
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
        UniqueConstraint("tenant_id", "organization_id", "id", name="uq_workspaces_tenant_org_id"),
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
        ForeignKeyConstraint(
            ["tenant_id", "id", "active_release_id"],
            [
                "employee_releases.tenant_id",
                "employee_releases.digital_employee_id",
                "employee_releases.id",
            ],
            name="fk_employee_active_release",
            use_alter=True,
        ),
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
            "ix_evidence_task_reference",
            text("(verification_details ->> 'task_id')"),
            postgresql_using="hash",
            postgresql_where=text("(verification_details ->> 'task_id') IS NOT NULL"),
        ),
        Index(
            "ix_evidence_call_reference",
            text("(verification_details ->> 'call_id')"),
            postgresql_using="hash",
            postgresql_where=text("(verification_details ->> 'call_id') IS NOT NULL"),
        ),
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


class EmployeeRelease(Base):
    __tablename__ = "employee_releases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_employee_releases_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "digital_employee_id", "id", name="uq_employee_release_employee_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "digital_employee_id", "draft_id", "draft_revision"],
            [
                "employee_assembly_draft_revisions.tenant_id",
                "employee_assembly_draft_revisions.employee_id",
                "employee_assembly_draft_revisions.draft_id",
                "employee_assembly_draft_revisions.revision",
            ],
            name="fk_employee_release_draft",
        ),
        UniqueConstraint(
            "tenant_id",
            "digital_employee_id",
            "release_version",
            name="uq_employee_releases_employee_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "digital_employee_id"],
            ["digital_employees.tenant_id", "digital_employees.id"],
            name="fk_employee_releases_employee",
        ),
        CheckConstraint("release_version >= 1", name="ck_employee_releases_version"),
        CheckConstraint(
            "workflow_contract_version >= 1", name="ck_employee_releases_contract_version"
        ),
        CheckConstraint("status IN ('executable', 'revoked')", name="ck_employee_releases_status"),
        CheckConstraint(
            "source_kind IN ('acceptance_import', 'assembly')",
            name="ck_employee_releases_source_kind",
        ),
        CheckConstraint(
            "(source_kind = 'acceptance_import' AND imported_by IS NOT NULL "
            "AND imported_at IS NOT NULL AND assembled_by IS NULL AND assembled_at IS NULL "
            "AND draft_id IS NULL AND draft_revision IS NULL AND dependency_checksum IS NULL) "
            "OR (source_kind = 'assembly' AND imported_by IS NULL AND imported_at IS NULL "
            "AND assembled_by IS NOT NULL AND assembled_at IS NOT NULL AND draft_id IS NOT NULL "
            "AND draft_revision IS NOT NULL AND draft_revision >= 1 "
            "AND dependency_checksum IS NOT NULL "
            "AND dependency_checksum ~ '^[0-9a-f]{64}$')",
            name="ck_employee_release_provenance",
        ),
        CheckConstraint(
            "(status = 'executable' AND revoked_by IS NULL AND revoked_at IS NULL AND "
            "revoke_reason IS NULL) OR (status = 'revoked' AND revoked_by IS NOT NULL AND "
            "revoked_at IS NOT NULL AND revoke_reason IS NOT NULL)",
            name="ck_employee_releases_revocation",
        ),
        Index("ix_employee_releases_employee", "tenant_id", "digital_employee_id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    digital_employee_id: Mapped[UUID] = mapped_column(nullable=False)
    release_version: Mapped[int] = mapped_column(Integer, nullable=False)
    workflow_type: Mapped[str] = mapped_column(String(128), nullable=False)
    workflow_build_id: Mapped[str] = mapped_column(String(256), nullable=False)
    workflow_contract_version: Mapped[int] = mapped_column(Integer, nullable=False)
    input_schema: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    output_schema: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    dependency_manifest: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="executable")
    imported_by: Mapped[UUID | None] = mapped_column(ForeignKey("principals.id"))
    imported_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True).evaluates_none(), server_default=func.now()
    )
    assembled_by: Mapped[UUID | None] = mapped_column(ForeignKey("principals.id"))
    assembled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    draft_id: Mapped[UUID | None] = mapped_column()
    draft_revision: Mapped[int | None] = mapped_column(Integer)
    dependency_checksum: Mapped[str | None] = mapped_column(String(64))
    revoked_by: Mapped[UUID | None] = mapped_column(ForeignKey("principals.id"))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoke_reason: Mapped[str | None] = mapped_column(Text)


class EmployeeReleasePolicyReference(Base):
    __tablename__ = "employee_release_policy_references"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "employee_release_id"],
            ["employee_releases.tenant_id", "employee_releases.id"],
            name="fk_employee_release_policy_references_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "policy_id", "policy_version"],
            [
                "permission_policy_versions.tenant_id",
                "permission_policy_versions.policy_id",
                "permission_policy_versions.version",
            ],
            name="fk_employee_release_policy_references_policy",
        ),
        CheckConstraint("policy_version >= 1", name="ck_employee_release_policy_version"),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    employee_release_id: Mapped[UUID] = mapped_column(primary_key=True)
    policy_id: Mapped[UUID] = mapped_column(primary_key=True)
    policy_version: Mapped[int] = mapped_column(Integer, primary_key=True)


class Task(TimestampMixin, Base):
    __tablename__ = "tasks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_tasks_tenant_id_id"),
        UniqueConstraint("tenant_id", "business_key", name="uq_tasks_tenant_business_key"),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_tasks_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_tasks_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "requester_principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_tasks_requester",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_tasks_owner",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_release_id"],
            ["employee_releases.tenant_id", "employee_releases.id"],
            name="fk_tasks_employee_release",
        ),
        CheckConstraint(
            "risk_level IN ('low', 'medium', 'high', 'critical')", name="ck_tasks_risk"
        ),
        CheckConstraint("version >= 1", name="ck_tasks_version"),
        Index("ix_tasks_workspace_created", "tenant_id", "workspace_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    requester_principal_id: Mapped[UUID] = mapped_column(nullable=False)
    owner_principal_id: Mapped[UUID] = mapped_column(nullable=False)
    employee_release_id: Mapped[UUID] = mapped_column(nullable=False)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    risk_level: Mapped[str] = mapped_column(String(32), nullable=False)
    input_manifest: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class TaskInputArtifact(Base):
    __tablename__ = "task_input_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_task_input_artifacts_task",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_task_input_artifacts_version",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    artifact_id: Mapped[UUID] = mapped_column(primary_key=True)
    artifact_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    input_role: Mapped[str] = mapped_column(String(64), primary_key=True)


class TaskDeliverable(Base):
    __tablename__ = "task_deliverables"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_task_deliverables_task",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_task_deliverables_version",
        ),
        Index(
            "uq_task_agent_delivery",
            "tenant_id",
            "task_id",
            unique=True,
            postgresql_where=text("relation_type='agent_result'"),
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    artifact_id: Mapped[UUID] = mapped_column(primary_key=True)
    artifact_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    relation_type: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WorkflowExecutionChain(Base):
    __tablename__ = "workflow_execution_chains"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_workflow_execution_chains_task",
        ),
        UniqueConstraint("workflow_id", name="uq_workflow_execution_chains_workflow_id"),
        CheckConstraint("current_generation >= 1", name="ck_workflow_execution_chains_generation"),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    namespace: Mapped[str] = mapped_column(String(128), nullable=False)
    workflow_id: Mapped[str] = mapped_column(String(256), nullable=False)
    workflow_type: Mapped[str] = mapped_column(String(128), nullable=False)
    task_queue: Mapped[str] = mapped_column(String(256), nullable=False)
    first_run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    current_run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    current_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    worker_build_id: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class WorkflowExecutionRun(Base):
    __tablename__ = "workflow_execution_runs"
    __table_args__ = (
        UniqueConstraint("run_id", name="uq_workflow_execution_runs_run_id"),
        UniqueConstraint("tenant_id", "task_id", "run_id", name="uq_workflow_runs_scoped_run"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_workflow_execution_runs_task",
        ),
        CheckConstraint("run_generation >= 1", name="ck_workflow_execution_runs_generation"),
        CheckConstraint(
            "close_status IS NULL OR close_status IN "
            "('completed', 'failed', 'timed_out', 'cancelled', 'terminated', 'continued_as_new')",
            name="ck_workflow_execution_runs_close_status",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_generation: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    parent_run_id: Mapped[str | None] = mapped_column(String(64))
    worker_build_id: Mapped[str] = mapped_column(String(256), nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_reconcile_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    close_status: Mapped[str | None] = mapped_column(String(32))
    close_event_id: Mapped[int | None] = mapped_column(BigInteger)


Index(
    "ix_workflow_execution_runs_reconcile_fairness",
    WorkflowExecutionRun.last_reconcile_attempt_at.asc().nulls_first(),
    WorkflowExecutionRun.started_at,
    postgresql_where=WorkflowExecutionRun.close_status.is_(None),
)


class WorkflowWorkerBuildObservation(Base):
    """Append-only native WorkflowTaskCompleted build facts, separate from release builds."""

    __tablename__ = "workflow_worker_build_observations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id", "run_id"],
            [
                "workflow_execution_runs.tenant_id",
                "workflow_execution_runs.task_id",
                "workflow_execution_runs.run_id",
            ],
            name="fk_worker_build_observations_run",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_worker_build_observations_task",
        ),
        CheckConstraint("event_id > 0", name="ck_worker_build_observations_event"),
        CheckConstraint("length(build_id) > 0", name="ck_worker_build_observations_build"),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("workflow_execution_runs.run_id"), primary_key=True
    )
    event_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    build_id: Mapped[str] = mapped_column(String(256), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class TemporalDispatchRecord(Base):
    __tablename__ = "temporal_dispatch_records"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "kind", "target_id", "command_id", name="uq_temporal_dispatch_identity"
        ),
        CheckConstraint(
            "kind IN ('start', 'update', 'signal', "
            "'schedule_control', 'evaluation', 'publication', 'calibration')",
            name="ck_temporal_dispatch_kind",
        ),
        CheckConstraint(
            "status IN ('pending', 'leased', 'acknowledged', 'rejected', "
            "'outcome_unknown', 'quarantined')",
            name="ck_temporal_dispatch_status",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_temporal_dispatch_attempt_count"),
        Index("ix_temporal_dispatch_claim", "status", "available_at", "lease_expires_at"),
        Index(
            "uq_temporal_evaluation_run",
            "tenant_id",
            "target_id",
            unique=True,
            postgresql_where=text("kind='evaluation'"),
        ),
        Index(
            "uq_temporal_publication_operation",
            "tenant_id",
            "target_id",
            unique=True,
            postgresql_where=text("kind='publication'"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[UUID] = mapped_column(nullable=False)
    command_id: Mapped[UUID] = mapped_column(nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    lease_owner: Mapped[str | None] = mapped_column(String(256))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    temporal_request_id: Mapped[str | None] = mapped_column(String(256))
    acknowledged_run_id: Mapped[str | None] = mapped_column(String(64))
    last_error_code: Mapped[str | None] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class TaskCommand(Base):
    __tablename__ = "task_commands"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_task_commands_task",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_task_commands_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_task_commands_workspace",
        ),
        CheckConstraint("schema_version >= 1", name="ck_task_commands_schema"),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    command_id: Mapped[UUID] = mapped_column(primary_key=True)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    command_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_input_round: Mapped[int | None] = mapped_column(Integer)
    target_approval_round: Mapped[int | None] = mapped_column(Integer)
    expected_task_version: Mapped[int | None] = mapped_column(Integer)
    actor_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class CommandReceipt(Base):
    __tablename__ = "command_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "command_id"],
            ["task_commands.tenant_id", "task_commands.command_id"],
            name="fk_command_receipts_command",
        ),
        UniqueConstraint("tenant_id", "source_event_id", name="uq_command_receipts_source_event"),
        CheckConstraint("receipt_sequence >= 1", name="ck_command_receipts_sequence"),
        CheckConstraint("run_generation >= 1", name="ck_command_receipts_generation"),
        CheckConstraint(
            "phase IN ('persisted', 'delivery_unknown', 'accepted', 'processing', "
            "'completed', 'rejected')",
            name="ck_command_receipts_phase",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    command_id: Mapped[UUID] = mapped_column(primary_key=True)
    receipt_sequence: Mapped[int] = mapped_column(Integer, primary_key=True)
    phase: Mapped[str] = mapped_column(String(32), nullable=False)
    result_code: Mapped[str | None] = mapped_column(String(128))
    result_summary: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    run_id: Mapped[str | None] = mapped_column(String(64))
    run_generation: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class InputRequest(Base):
    __tablename__ = "input_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_input_requests_tenant_id_id"),
        UniqueConstraint("tenant_id", "task_id", "round", name="uq_input_requests_round"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_input_requests_task",
        ),
        CheckConstraint("round >= 1", name="ck_input_requests_round"),
        CheckConstraint(
            "close_reason IS NULL OR close_reason IN ('provided', 'timed_out', 'cancelled')",
            name="ck_input_requests_close_reason",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    schema: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    baseline_input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    assignee_principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    close_reason: Mapped[str | None] = mapped_column(String(32))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class InputRevision(Base):
    __tablename__ = "input_revisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_input_revisions_tenant_id_id"),
        UniqueConstraint("tenant_id", "request_id", "revision", name="uq_input_revisions_revision"),
        ForeignKeyConstraint(
            ["tenant_id", "request_id"],
            ["input_requests.tenant_id", "input_requests.id"],
            name="fk_input_revisions_request",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_input_revisions_task",
        ),
        CheckConstraint("round >= 1 AND revision >= 1", name="ck_input_revisions_versions"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    request_id: Mapped[UUID] = mapped_column(nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    submitted_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    values: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class InputRevisionArtifact(Base):
    __tablename__ = "input_revision_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "input_revision_id"],
            ["input_revisions.tenant_id", "input_revisions.id"],
            name="fk_input_revision_artifacts_revision",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_input_revision_artifacts_version",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    input_revision_id: Mapped[UUID] = mapped_column(primary_key=True)
    artifact_id: Mapped[UUID] = mapped_column(primary_key=True)
    artifact_version: Mapped[int] = mapped_column(Integer, primary_key=True)


class Approval(Base):
    __tablename__ = "approvals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_approvals_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_approvals_task",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    approval_type: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ApprovalRound(Base):
    __tablename__ = "approval_rounds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "approval_id"],
            ["approvals.tenant_id", "approvals.id"],
            name="fk_approval_rounds_approval",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "input_revision_id"],
            ["input_revisions.tenant_id", "input_revisions.id"],
            name="fk_approval_rounds_input_revision",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_approval_rounds_artifact_version",
        ),
        CheckConstraint("round >= 1", name="ck_approval_rounds_round"),
        CheckConstraint(
            "risk_level IN ('low', 'medium', 'high', 'critical')", name="ck_approval_rounds_risk"
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    approval_id: Mapped[UUID] = mapped_column(primary_key=True)
    round: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_action: Mapped[str] = mapped_column(String(128), nullable=False)
    subject_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    input_revision_id: Mapped[UUID | None] = mapped_column()
    artifact_id: Mapped[UUID | None] = mapped_column()
    artifact_version: Mapped[int | None] = mapped_column(Integer)
    risk_level: Mapped[str] = mapped_column(String(32), nullable=False)
    approver_principal_id: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    escalation_principal_id: Mapped[UUID | None] = mapped_column(ForeignKey("principals.id"))
    deadline_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    child_workflow_id: Mapped[str] = mapped_column(String(256), nullable=False)
    child_run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    status_view: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ApprovalDecision(Base):
    __tablename__ = "approval_decisions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_approval_decisions_tenant_id_id"),
        UniqueConstraint("tenant_id", "approval_id", "round", name="uq_approval_decisions_winner"),
        ForeignKeyConstraint(
            ["tenant_id", "approval_id", "round"],
            ["approval_rounds.tenant_id", "approval_rounds.approval_id", "approval_rounds.round"],
            name="fk_approval_decisions_round",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "command_id"],
            ["task_commands.tenant_id", "task_commands.command_id"],
            name="fk_approval_decisions_command",
        ),
        CheckConstraint(
            "decision IN ('approved', 'rejected', 'changes_requested', "
            "'conditionally_approved', 'timed_out')",
            name="ck_approval_decisions_decision",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    approval_id: Mapped[UUID] = mapped_column(nullable=False)
    round: Mapped[int] = mapped_column(Integer, nullable=False)
    command_id: Mapped[UUID] = mapped_column(nullable=False)
    decision: Mapped[str] = mapped_column(String(32), nullable=False)
    conditions: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    decided_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    authorization_result: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    policy_versions: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    decided_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ScheduleBinding(TimestampMixin, Base):
    __tablename__ = "schedule_bindings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_schedule_bindings_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "business_key", name="uq_schedule_bindings_tenant_business_key"
        ),
        UniqueConstraint("temporal_schedule_id", name="uq_schedule_bindings_temporal_id"),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_schedule_bindings_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.id"],
            name="fk_schedule_bindings_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_release_id"],
            ["employee_releases.tenant_id", "employee_releases.id"],
            name="fk_schedule_bindings_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "service_principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_schedule_bindings_service_membership",
        ),
        CheckConstraint(
            "status IN ('paused', 'enabled', 'deleted')", name="ck_schedule_bindings_status"
        ),
        CheckConstraint(
            "current_revision >= 1 AND version >= 1", name="ck_schedule_bindings_versions"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    temporal_schedule_id: Mapped[str] = mapped_column(String(256), nullable=False)
    employee_release_id: Mapped[UUID] = mapped_column(nullable=False)
    service_principal_id: Mapped[UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="paused")
    current_revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default="1")
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)

    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012


class ScheduleRevision(Base):
    __tablename__ = "schedule_revisions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "schedule_id"],
            ["schedule_bindings.tenant_id", "schedule_bindings.id"],
            name="fk_schedule_revisions_binding",
        ),
        CheckConstraint("revision >= 1", name="ck_schedule_revisions_revision"),
        CheckConstraint(
            "overlap_policy IN ('skip', 'buffer_one')", name="ck_schedule_revisions_overlap"
        ),
        CheckConstraint(
            "catchup_window_seconds BETWEEN 60 AND 86400",
            name="ck_schedule_revisions_catchup",
        ),
        CheckConstraint(
            "max_backfill_occurrences BETWEEN 0 AND 100",
            name="ck_schedule_revisions_backfill",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    schedule_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    spec: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    time_zone: Mapped[str] = mapped_column(String(128), nullable=False)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    overlap_policy: Mapped[str] = mapped_column(String(32), nullable=False)
    catchup_window_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    max_backfill_occurrences: Mapped[int] = mapped_column(Integer, nullable=False)
    input_manifest: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ScheduleOccurrence(Base):
    __tablename__ = "schedule_occurrences"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "schedule_id"],
            ["schedule_bindings.tenant_id", "schedule_bindings.id"],
            name="fk_schedule_occurrences_binding",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_schedule_occurrences_task",
        ),
        UniqueConstraint(
            "tenant_id", "schedule_id", "occurrence_key", name="uq_schedule_occurrences_key"
        ),
        CheckConstraint(
            "trigger_kind IN ('scheduled', 'manual', 'backfill', 'retry')",
            name="ck_schedule_occurrences_trigger",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    schedule_id: Mapped[UUID] = mapped_column(nullable=False)
    occurrence_key: Mapped[str] = mapped_column(String(256), nullable=False)
    scheduled_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    trigger_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    workflow_id: Mapped[str | None] = mapped_column(String(256))
    run_id: Mapped[str | None] = mapped_column(String(64))
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ExecutionProjection(Base):
    __tablename__ = "execution_projections"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_execution_projections_task",
        ),
        CheckConstraint(
            "run_generation >= 1 AND run_sequence >= 1 AND chain_sequence >= 1",
            name="ck_execution_projections_sequences",
        ),
        CheckConstraint(
            "sync_status IN ('current', 'stale', 'unknown')", name="ck_execution_projections_sync"
        ),
        UniqueConstraint("tenant_id", "source_event_id", name="uq_execution_projection_source"),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    state: Mapped[str] = mapped_column(String(64), nullable=False)
    detail_code: Mapped[str | None] = mapped_column(String(128))
    namespace: Mapped[str] = mapped_column(String(128), nullable=False)
    workflow_id: Mapped[str] = mapped_column(String(256), nullable=False)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    run_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    chain_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    input_round: Mapped[int | None] = mapped_column(Integer)
    approval_round: Mapped[int | None] = mapped_column(Integer)
    progress: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    synchronized_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    sync_status: Mapped[str] = mapped_column(String(32), nullable=False)


class ExecutionTimelineEvent(Base):
    __tablename__ = "execution_timeline_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_execution_timeline_events_task",
        ),
        UniqueConstraint(
            "tenant_id", "task_id", "chain_sequence", name="uq_execution_timeline_chain"
        ),
        UniqueConstraint("tenant_id", "source_event_id", name="uq_execution_timeline_source"),
        CheckConstraint(
            "run_generation >= 1 AND run_sequence >= 1 AND chain_sequence >= 1",
            name="ck_execution_timeline_sequences",
        ),
        Index("ix_execution_timeline_task", "tenant_id", "task_id", "chain_sequence"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    chain_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    run_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    summary: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(256), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class ActivityOperation(Base):
    __tablename__ = "activity_operations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_activity_operations_task",
        ),
        CheckConstraint(
            "state IN ('claimed', 'applied', 'outcome_unknown', 'failed', "
            "'compensating', 'compensated', 'compensation_pending')",
            name="ck_activity_operations_state",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_activity_operations_attempts"),
        Index(
            "uq_agent_delivery_task",
            "tenant_id",
            "task_id",
            unique=True,
            postgresql_where=text("operation_type='agent_delivery'"),
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), primary_key=True)
    operation_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    operation_type: Mapped[str] = mapped_column(String(128), nullable=False)
    target_type: Mapped[str] = mapped_column(String(128), nullable=False)
    target_id: Mapped[UUID] = mapped_column(nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    external_receipt: Mapped[dict[str, object] | None] = mapped_column(JSONB)
    result_digest: Mapped[str | None] = mapped_column(String(64))
    first_run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    completed_run_id: Mapped[str | None] = mapped_column(String(64))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    outcome_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )


class CompensationReceipt(Base):
    __tablename__ = "compensation_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_compensation_receipts_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "original_operation_id"],
            ["activity_operations.tenant_id", "activity_operations.operation_id"],
            name="fk_compensation_receipts_operation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_compensation_receipts_task",
        ),
        CheckConstraint(
            "result IN ('completed', 'failed')", name="ck_compensation_receipts_result"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    compensation_operation_id: Mapped[UUID] = mapped_column(nullable=False, unique=True)
    original_operation_id: Mapped[UUID] = mapped_column(nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    result_digest: Mapped[str | None] = mapped_column(String(64))
    performed_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)
    performed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    failure_code: Mapped[str | None] = mapped_column(String(128))
