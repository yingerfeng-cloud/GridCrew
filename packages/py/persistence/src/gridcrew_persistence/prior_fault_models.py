"""Immutable diagnostic intents, captured receipts and exact case provenance."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import DateTime, ForeignKeyConstraint, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class PriorFaultIntent(Base):
    __tablename__ = "prior_fault_intents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_prior_fault_intent_tenant"),
        UniqueConstraint("tenant_id", "operation_key", name="uq_prior_fault_operation"),
        UniqueConstraint(
            "tenant_id", "dataset_id", "dataset_version", "case_id", name="uq_prior_fault_case"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dataset_id", "dataset_version"],
            [
                "dataset_versions.tenant_id",
                "dataset_versions.dataset_id",
                "dataset_versions.version",
            ],
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    actor_id: Mapped[UUID] = mapped_column(nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(nullable=False)
    dataset_version: Mapped[int] = mapped_column(Integer, nullable=False)
    case_id: Mapped[str] = mapped_column(String(80), nullable=False)
    operation_key: Mapped[str] = mapped_column(String(256), nullable=False)
    request_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class PriorFaultReceipt(Base):
    __tablename__ = "prior_fault_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_prior_fault_receipt_tenant"),
        ForeignKeyConstraint(
            ["tenant_id", "id"], ["prior_fault_intents.tenant_id", "prior_fault_intents.id"]
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
        ),
        ForeignKeyConstraint(["tenant_id", "evidence_id"], ["evidence.tenant_id", "evidence.id"]),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    record_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class PriorFaultCaseInput(Base):
    __tablename__ = "prior_fault_case_inputs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "dataset_id", "dataset_version"],
            [
                "dataset_versions.tenant_id",
                "dataset_versions.dataset_id",
                "dataset_versions.version",
            ],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "observation_id"],
            ["prior_fault_receipts.tenant_id", "prior_fault_receipts.id"],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "goal_artifact_id", "goal_artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    dataset_id: Mapped[UUID] = mapped_column(primary_key=True)
    dataset_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    dataset_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    goal_artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    goal_artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    goal_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    observation_id: Mapped[UUID] = mapped_column(nullable=False)
    record_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
