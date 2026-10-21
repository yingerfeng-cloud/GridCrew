"""Immutable Schedule revision provenance, never a scheduling engine."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class FormalScheduleRevisionBinding(Base):
    __tablename__ = "formal_schedule_revision_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "schedule_id", "revision"],
            [
                "schedule_revisions.tenant_id",
                "schedule_revisions.schedule_id",
                "schedule_revisions.revision",
            ],
            name="fk_formal_schedule_revision",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_release_publications.tenant_id",
                "employee_release_publications.employee_id",
                "employee_release_publications.release_id",
            ],
            name="fk_formal_schedule_publication",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "workspace_id", "activation_revision"],
            [
                "employee_activation_events.tenant_id",
                "employee_activation_events.employee_id",
                "employee_activation_events.workspace_id",
                "employee_activation_events.revision",
            ],
            name="fk_formal_schedule_activation",
        ),
        CheckConstraint(
            "revision>=1 AND activation_revision>=1", name="ck_formal_schedule_revisions"
        ),
        CheckConstraint(
            "checksum ~ '^[0-9a-f]{64}$' AND request_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_formal_schedule_hashes",
        ),
        CheckConstraint(
            "jsonb_typeof(document)='object' AND octet_length(document::text)<=65536",
            name="ck_formal_schedule_document",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    schedule_id: Mapped[UUID] = mapped_column(primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    activation_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    service_principal_id: Mapped[UUID] = mapped_column(nullable=False)
    request_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
