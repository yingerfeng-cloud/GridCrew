"""Immutable HTTP observation proof, committed with its concrete Tool result."""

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


class DocumentTransportRecord(Base):
    __tablename__ = "document_transport_observations"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    result_id: Mapped[UUID] = mapped_column(nullable=False)
    dispatch_id: Mapped[UUID] = mapped_column(nullable=False)
    registration_id: Mapped[UUID] = mapped_column(nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    raw_artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    raw_artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    raw_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    raw_link_id: Mapped[UUID] = mapped_column(nullable=False)
    body: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_document_transport_tenant"),
        UniqueConstraint("tenant_id", "attempt_id", name="uq_document_transport_attempt"),
        UniqueConstraint("tenant_id", "result_id", name="uq_document_transport_result"),
        *(
            ForeignKeyConstraint(
                ["tenant_id", column],
                [table + ".tenant_id", table + "." + key],
                name="fk_document_transport_" + label,
            )
            for column, table, key, label in (
                ("result_id", "tool_call_results", "id", "result"),
                ("dispatch_id", "document_tool_dispatches", "id", "dispatch"),
                ("registration_id", "tool_calls", "id", "registration"),
                ("attempt_id", "tool_call_attempts", "id", "attempt"),
                ("task_id", "tasks", "id", "task"),
                ("evidence_id", "evidence", "id", "evidence"),
                ("raw_link_id", "artifact_evidence_links", "id", "raw_link"),
                ("created_by", "tenant_memberships", "principal_id", "actor"),
            )
        ),
        ForeignKeyConstraint(
            ["tenant_id", "raw_artifact_id", "raw_artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_document_transport_raw",
        ),
        CheckConstraint(
            "raw_artifact_version>=1 AND raw_checksum ~ '^[0-9a-f]{64}$' "
            "AND checksum ~ '^[0-9a-f]{64}$'",
            name="ck_document_transport_hash",
        ),
        CheckConstraint(
            "jsonb_typeof(body)='object' AND octet_length(body::text)<=16384",
            name="ck_document_transport_body",
        ),
    )
