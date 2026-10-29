"""Immutable provenance for ordinary Tasks created for candidate sandbox use."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class SandboxTaskBinding(Base):
    __tablename__ = "sandbox_task_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"], ["tasks.tenant_id", "tasks.id"], name="fk_sandbox_task"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_releases.tenant_id",
                "employee_releases.digital_employee_id",
                "employee_releases.id",
            ],
            name="fk_sandbox_candidate",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "context_id"],
            [
                "employee_evaluation_contexts.tenant_id",
                "employee_evaluation_contexts.employee_id",
                "employee_evaluation_contexts.id",
            ],
            name="fk_sandbox_context",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dataset_id", "dataset_version"],
            [
                "dataset_versions.tenant_id",
                "dataset_versions.dataset_id",
                "dataset_versions.version",
            ],
            name="fk_sandbox_dataset",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "round_account_id"],
            ["model_budget_accounts.tenant_id", "model_budget_accounts.id"],
            name="fk_sandbox_round",
        ),
        CheckConstraint(
            "checksum ~ '^[0-9a-f]{64}$' AND request_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_sandbox_hashes",
        ),
        CheckConstraint(
            "jsonb_typeof(document)='object' AND octet_length(document::text)<=65536",
            name="ck_sandbox_document",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    context_id: Mapped[UUID] = mapped_column(nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(nullable=False)
    dataset_version: Mapped[int] = mapped_column(Integer, nullable=False)
    round_account_id: Mapped[UUID] = mapped_column(nullable=False)
    request_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
