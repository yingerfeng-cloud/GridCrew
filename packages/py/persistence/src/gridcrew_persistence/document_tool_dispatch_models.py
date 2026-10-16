"""One immutable document Tool dispatch per actual admitted native attempt."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class DocumentToolDispatchRecord(Base):
    __tablename__ = "document_tool_dispatches"
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    registration_id: Mapped[UUID] = mapped_column(nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    body: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_token_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_document_tool_dispatches_tenant"),
        UniqueConstraint("tenant_id", "attempt_id", name="uq_document_tool_dispatches_attempt"),
        *(
            ForeignKeyConstraint(
                ["tenant_id", column],
                [table + ".tenant_id", table + "." + target],
                name="fk_document_tool_dispatches_" + label,
            )
            for column, table, target, label in (
                ("registration_id", "tool_calls", "id", "registration"),
                ("attempt_id", "tool_call_attempts", "id", "attempt"),
                ("task_id", "tasks", "id", "task"),
                ("created_by", "tenant_memberships", "principal_id", "actor"),
            )
        ),
        CheckConstraint(
            "checksum ~ '^[0-9a-f]{64}$' AND owner_token_digest ~ '^[0-9a-f]{64}$'",
            name="ck_document_tool_dispatches_hash",
        ),
        CheckConstraint(
            "jsonb_typeof(body)='object' AND octet_length(body::text)<=16384",
            name="ck_document_tool_dispatches_body",
        ),
    )
