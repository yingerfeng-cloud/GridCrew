"""Immutable provenance for a Task's original formal workspace activation."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class FormalTaskBinding(Base):
    __tablename__ = "formal_task_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_formal_task_binding_task",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_release_publications.tenant_id",
                "employee_release_publications.employee_id",
                "employee_release_publications.release_id",
            ],
            name="fk_formal_task_binding_publication",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "workspace_id", "activation_revision"],
            [
                "employee_activation_events.tenant_id",
                "employee_activation_events.employee_id",
                "employee_activation_events.workspace_id",
                "employee_activation_events.revision",
            ],
            name="fk_formal_task_binding_activation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "round_account_id"],
            ["model_budget_accounts.tenant_id", "model_budget_accounts.id"],
            name="fk_formal_task_binding_round",
        ),
        CheckConstraint(
            "checksum ~ '^[0-9a-f]{64}$' AND request_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_formal_task_binding_hashes",
        ),
        CheckConstraint("activation_revision >= 1", name="ck_formal_task_binding_revision"),
        CheckConstraint(
            "jsonb_typeof(document)='object' AND octet_length(document::text)<=65536",
            name="ck_formal_task_binding_document",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    activation_revision: Mapped[int] = mapped_column(nullable=False)
    round_account_id: Mapped[UUID] = mapped_column(nullable=False)
    request_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
