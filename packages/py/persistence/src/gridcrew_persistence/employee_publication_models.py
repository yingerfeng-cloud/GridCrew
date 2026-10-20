"""Immutable publication requests; execution remains an existing Temporal dispatch owner."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import CheckConstraint, DateTime, ForeignKeyConstraint, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class EmployeePublicationOperation(Base):
    __tablename__ = "employee_publication_operations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_employee_publication_operation_tenant"),
        UniqueConstraint(
            "tenant_id",
            "employee_id",
            "release_id",
            "id",
            name="uq_employee_publication_operation_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_releases.tenant_id",
                "employee_releases.digital_employee_id",
                "employee_releases.id",
            ],
            name="fk_employee_publication_operation_release",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id"],
            ["organizations.tenant_id", "organizations.id"],
            name="fk_employee_publication_operation_organization",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "requested_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_employee_publication_operation_requester",
        ),
        CheckConstraint(
            "request_checksum ~ '^[0-9a-f]{64}$' AND snapshot_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_employee_publication_operation_checksums",
        ),
        CheckConstraint(
            "jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=8192",
            name="ck_employee_publication_operation_snapshot",
        ),
        CheckConstraint(
            "actor_type IN ('human','digital_employee','service') "
            "AND length(correlation_id) BETWEEN 1 AND 256 AND length(trace_id) BETWEEN 1 AND 256",
            name="ck_employee_publication_operation_actor",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    request_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    requested_by: Mapped[UUID] = mapped_column(nullable=False)
    requested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(256), nullable=False)
    trace_id: Mapped[str] = mapped_column(String(256), nullable=False)
