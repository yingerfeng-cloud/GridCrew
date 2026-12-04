"""Append-only native attempt admissions. Neither a send fact nor Task lifecycle state."""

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
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from gridcrew_persistence.models import Base


class _Attempt:
    __tablename__: str
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    registration_id: Mapped[UUID] = mapped_column(nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    run_generation: Mapped[int] = mapped_column(Integer, nullable=False)
    namespace: Mapped[str] = mapped_column(String(256), nullable=False)
    workflow_id: Mapped[str] = mapped_column(String(256), nullable=False)
    native_run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    native_activity_id: Mapped[str] = mapped_column(String(256), nullable=False)
    native_attempt: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    admitted_by: Mapped[UUID] = mapped_column(nullable=False)
    admitted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @declared_attr.directive
    def __table_args__(cls) -> tuple[object, ...]:
        table = cls.__tablename__
        parent = "skill_runs" if table == "skill_attempts" else "tool_calls"
        constraints = (
            UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant"),
            UniqueConstraint("tenant_id", "registration_id", "number", name=f"uq_{table}_number"),
            UniqueConstraint(
                "tenant_id",
                "registration_id",
                "namespace",
                "native_run_id",
                "native_activity_id",
                "native_attempt",
                name=f"uq_{table}_native",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "registration_id"],
                [f"{parent}.tenant_id", f"{parent}.id"],
                name=f"fk_{table}_registration",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "task_id", "native_run_id"],
                [
                    "workflow_execution_runs.tenant_id",
                    "workflow_execution_runs.task_id",
                    "workflow_execution_runs.run_id",
                ],
                name=f"fk_{table}_native_run",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "admitted_by"],
                ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
                name=f"fk_{table}_actor",
            ),
            CheckConstraint(
                "number BETWEEN 1 AND 3 AND native_attempt BETWEEN 1 AND 3 AND run_generation>=1",
                name=f"ck_{table}_number",
            ),
            CheckConstraint(
                "checksum ~ '^[0-9a-f]{64}$' AND jsonb_typeof(snapshot)='object' "
                "AND octet_length(snapshot::text)<=8192",
                name=f"ck_{table}_snapshot",
            ),
        )
        if table == "tool_call_attempts":
            return (
                *constraints,
                ForeignKeyConstraint(
                    ["tenant_id", "parent_skill_attempt_id"],
                    ["skill_attempts.tenant_id", "skill_attempts.id"],
                    name="fk_tool_attempts_parent_skill",
                ),
            )
        return constraints


class SkillAttempt(_Attempt, Base):
    __tablename__ = "skill_attempts"


class ToolCallAttempt(_Attempt, Base):
    __tablename__ = "tool_call_attempts"
    parent_skill_attempt_id: Mapped[UUID | None] = mapped_column()


Index("ix_tool_call_attempts_task", ToolCallAttempt.tenant_id, ToolCallAttempt.task_id)
