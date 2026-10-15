"""Independent immutable SkillRun/ToolCall registration facts, never task execution state."""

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
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from gridcrew_persistence.models import Base


class _CapabilityRegistration:
    __tablename__: str
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    operation_id: Mapped[UUID] = mapped_column(nullable=False)
    decision_evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    capability_id: Mapped[UUID] = mapped_column(nullable=False)
    capability_version: Mapped[int] = mapped_column(Integer, nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @declared_attr.directive
    def __table_args__(cls) -> tuple[object, ...]:
        table = cls.__tablename__
        versions = "skill_versions" if table == "skill_runs" else "tool_versions"
        constraints = (
            UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant"),
            UniqueConstraint("tenant_id", "operation_id", name=f"uq_{table}_operation"),
            ForeignKeyConstraint(
                ["tenant_id", "task_id"], ["tasks.tenant_id", "tasks.id"], name=f"fk_{table}_task"
            ),
            ForeignKeyConstraint(
                ["tenant_id", "release_id"],
                ["employee_releases.tenant_id", "employee_releases.id"],
                name=f"fk_{table}_release",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "organization_id", "workspace_id"],
                ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
                name=f"fk_{table}_workspace",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "operation_id"],
                ["activity_operations.tenant_id", "activity_operations.operation_id"],
                name=f"fk_{table}_operation",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "decision_evidence_id"],
                ["evidence.tenant_id", "evidence.id"],
                name=f"fk_{table}_decision",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "capability_id", "capability_version"],
                [f"{versions}.tenant_id", f"{versions}.object_id", f"{versions}.version"],
                name=f"fk_{table}_version",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "created_by"],
                ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
                name=f"fk_{table}_actor",
            ),
            CheckConstraint(
                "request_hash ~ '^[0-9a-f]{64}$' AND capability_version >= 1",
                name=f"ck_{table}_hash",
            ),
            CheckConstraint(
                "jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=65536",
                name=f"ck_{table}_snapshot",
            ),
        )
        if table == "tool_calls":
            return (
                *constraints,
                ForeignKeyConstraint(
                    ["tenant_id", "parent_skill_run_id"],
                    ["skill_runs.tenant_id", "skill_runs.id"],
                    name="fk_tool_calls_parent_skill",
                ),
                CheckConstraint(
                    "(parent_skill_run_id IS NULL AND tool_slot IS NULL "
                    "AND native_request_hash IS NULL) "
                    "OR (parent_skill_run_id IS NOT NULL AND tool_slot IS NOT NULL "
                    "AND length(tool_slot)>0 AND native_request_hash IS NOT NULL "
                    "AND native_request_hash ~ '^[0-9a-f]{64}$')",
                    name="ck_tool_calls_parent_binding",
                ),
            )
        return constraints


class SkillRun(_CapabilityRegistration, Base):
    __tablename__ = "skill_runs"


class ToolCall(_CapabilityRegistration, Base):
    __tablename__ = "tool_calls"
    parent_skill_run_id: Mapped[UUID | None] = mapped_column()
    tool_slot: Mapped[str | None] = mapped_column(String(128))
    native_request_hash: Mapped[str | None] = mapped_column(String(64))
