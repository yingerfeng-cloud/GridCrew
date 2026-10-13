"""Independent stable evaluation datasets, immutable versions and concrete fixture references."""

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


class EvaluationDataset(Base):
    __tablename__ = "evaluation_datasets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_evaluation_dataset_tenant"),
        UniqueConstraint("tenant_id", "business_key", name="uq_evaluation_dataset_key"),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
            name="fk_evaluation_dataset_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_evaluation_dataset_owner",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "id", "current_version"],
            [
                "dataset_versions.tenant_id",
                "dataset_versions.dataset_id",
                "dataset_versions.version",
            ],
            name="fk_evaluation_dataset_current",
            use_alter=True,
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "status IN ('active','disabled') AND current_version >= 1",
            name="ck_evaluation_dataset_state",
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


class DatasetVersion(Base):
    __tablename__ = "dataset_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "dataset_id"],
            ["evaluation_datasets.tenant_id", "evaluation_datasets.id"],
            name="fk_dataset_version_object",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_dataset_version_creator",
        ),
        CheckConstraint(
            "version >= 1 AND checksum ~ '^[0-9a-f]{64}$' "
            "AND jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=32768",
            name="ck_dataset_version_snapshot",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    dataset_id: Mapped[UUID] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DatasetFixture(Base):
    __tablename__ = "dataset_fixtures"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "dataset_id", "dataset_version"],
            [
                "dataset_versions.tenant_id",
                "dataset_versions.dataset_id",
                "dataset_versions.version",
            ],
            name="fk_dataset_fixture_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_registration_id"],
            ["connector_source_registrations.tenant_id", "connector_source_registrations.id"],
            name="fk_dataset_fixture_provenance",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_dataset_fixture_artifact",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            name="fk_dataset_fixture_evidence",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    dataset_id: Mapped[UUID] = mapped_column(primary_key=True)
    dataset_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    fixture_key: Mapped[str] = mapped_column(String(128), primary_key=True)
    source_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_registration_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(nullable=False)
