"""Immutable registration inputs; completion is read from existing upload/provenance facts."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class ConnectorSourceIntent(Base):
    __tablename__ = "connector_source_intents"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "actor_id", "operation_key", name="uq_source_intent_operation"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_source_intent_actor",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_read_id"],
            ["connector_source_reads.tenant_id", "connector_source_reads.id"],
            name="fk_source_intent_read",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
            name="fk_source_intent_workspace",
        ),
        Index("ix_source_intent_recent", "tenant_id", "actor_id", "created_at", "id"),
        CheckConstraint(
            "operation_key ~ '^[a-zA-Z0-9_.:-]+$' AND length(business_key)>0 "
            "AND business_key=btrim(business_key) AND length(title)>0 AND title=btrim(title)",
            name="ck_source_intent_inputs",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    actor_id: Mapped[UUID] = mapped_column(nullable=False)
    source_read_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    operation_key: Mapped[str] = mapped_column(String(119), nullable=False)
    business_key: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
