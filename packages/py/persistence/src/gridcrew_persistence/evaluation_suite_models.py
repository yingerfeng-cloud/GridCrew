"""Independent stable suites, immutable configurations and concrete version references."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class EvaluationSuite(Base):
    __tablename__ = "evaluation_suites"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_evaluation_suite_tenant"),
        UniqueConstraint("tenant_id", "business_key", name="uq_evaluation_suite_key"),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
            name="fk_evaluation_suite_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_evaluation_suite_owner",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "id", "current_version"],
            ["suite_versions.tenant_id", "suite_versions.suite_id", "suite_versions.version"],
            name="fk_evaluation_suite_current",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "status IN ('active','disabled') AND current_version>=1",
            name="ck_evaluation_suite_state",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    owner_principal_id: Mapped[UUID] = mapped_column(nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, nullable=False)


class SuiteVersion(Base):
    __tablename__ = "suite_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "suite_id"],
            ["evaluation_suites.tenant_id", "evaluation_suites.id"],
            name="fk_suite_version_object",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_suite_version_creator",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dataset_id", "dataset_version"],
            [
                "dataset_versions.tenant_id",
                "dataset_versions.dataset_id",
                "dataset_versions.version",
            ],
            name="fk_suite_version_dataset",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "model_policy_id", "model_policy_version"],
            [
                "model_policy_versions.tenant_id",
                "model_policy_versions.object_id",
                "model_policy_versions.version",
            ],
            name="fk_suite_version_model",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "autonomy_policy_id", "autonomy_policy_version"],
            [
                "autonomy_policy_versions.tenant_id",
                "autonomy_policy_versions.object_id",
                "autonomy_policy_versions.version",
            ],
            name="fk_suite_version_autonomy",
        ),
        CheckConstraint(
            "version>=1 AND checksum ~ '^[0-9a-f]{64}$' "
            "AND jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=32768",
            name="ck_suite_version_snapshot",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    suite_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    dataset_id: Mapped[UUID] = mapped_column(nullable=False)
    dataset_version: Mapped[int] = mapped_column(Integer, nullable=False)
    model_policy_id: Mapped[UUID] = mapped_column(nullable=False)
    model_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    autonomy_policy_id: Mapped[UUID] = mapped_column(nullable=False)
    autonomy_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SuiteEnvironment(Base):
    __tablename__ = "suite_environments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "suite_id", "suite_version"],
            ["suite_versions.tenant_id", "suite_versions.suite_id", "suite_versions.version"],
            name="fk_suite_environment_suite",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "environment_id", "environment_version"],
            [
                "connector_environment_bindings.tenant_id",
                "connector_environment_bindings.object_id",
                "connector_environment_bindings.version",
            ],
            name="fk_suite_environment_binding",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    suite_id: Mapped[UUID] = mapped_column(primary_key=True)
    suite_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    environment_id: Mapped[UUID] = mapped_column(primary_key=True)
    environment_version: Mapped[int] = mapped_column(Integer, primary_key=True)
