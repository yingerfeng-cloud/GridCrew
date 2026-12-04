"""Small immutable diagnostic observations, separate from Artifact/Evidence and ToolCall."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class ConnectorSourceRead(Base):
    __tablename__ = "connector_source_reads"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_source_read_tenant_id"),
        UniqueConstraint("tenant_id", "actor_id", "operation_key", name="uq_source_read_operation"),
        ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_source_read_actor",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "connector_id", "connector_version"],
            [
                "connector_versions.tenant_id",
                "connector_versions.object_id",
                "connector_versions.version",
            ],
            name="fk_source_read_connector",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "environment_id", "environment_version"],
            [
                "connector_environment_bindings.tenant_id",
                "connector_environment_bindings.object_id",
                "connector_environment_bindings.version",
            ],
            name="fk_source_read_environment",
        ),
        CheckConstraint(
            "request_checksum ~ '^[0-9a-f]{64}$' AND response_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_source_read_checksums",
        ),
        CheckConstraint("operation_key ~ '^[a-zA-Z0-9_.:-]+$'", name="ck_source_read_key"),
        CheckConstraint(
            "jsonb_typeof(snapshot) = 'object' AND octet_length(snapshot::text) <= 8192 "
            "AND NOT (snapshot ? 'content_base64')",
            name="ck_source_read_snapshot",
        ),
        Index(
            "ix_source_read_recent", "tenant_id", "actor_id", "environment_id", "observed_at", "id"
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    actor_id: Mapped[UUID] = mapped_column(nullable=False)
    connector_id: Mapped[UUID] = mapped_column(nullable=False)
    connector_version: Mapped[int] = mapped_column(Integer, nullable=False)
    environment_id: Mapped[UUID] = mapped_column(nullable=False)
    environment_version: Mapped[int] = mapped_column(Integer, nullable=False)
    operation_key: Mapped[str] = mapped_column(String(256), nullable=False)
    request_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    response_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class ConnectorSourceRegistration(Base):
    __tablename__ = "connector_source_registrations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_source_registration_tenant"),
        UniqueConstraint(
            "tenant_id",
            "actor_id",
            "source_read_id",
            "artifact_id",
            "artifact_version",
            name="uq_source_registration_target",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_read_id"],
            ["connector_source_reads.tenant_id", "connector_source_reads.id"],
            name="fk_source_registration_read",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_source_registration_actor",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_source_registration_artifact",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            name="fk_source_registration_evidence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "link_id"],
            ["artifact_evidence_links.tenant_id", "artifact_evidence_links.id"],
            name="fk_source_registration_link",
        ),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_source_registration_checksum"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    actor_id: Mapped[UUID] = mapped_column(nullable=False)
    source_read_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    link_id: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
