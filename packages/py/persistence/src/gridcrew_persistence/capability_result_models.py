"""Independent append-only Skill/Tool result facts, separate from Artifact and Evidence."""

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


class _Result:
    __tablename__: str
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    registration_id: Mapped[UUID] = mapped_column(nullable=False)
    attempt_id: Mapped[UUID] = mapped_column(nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    output_artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    output_artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    output_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    link_id: Mapped[UUID] = mapped_column(nullable=False)
    body: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

    @declared_attr.directive
    def __table_args__(cls) -> tuple[object, ...]:
        table = cls.__tablename__
        root = "skill_runs" if table == "skill_run_results" else "tool_calls"
        attempt = "skill_attempts" if table == "skill_run_results" else "tool_call_attempts"
        return (
            UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant"),
            UniqueConstraint("tenant_id", "attempt_id", name=f"uq_{table}_attempt"),
            UniqueConstraint("tenant_id", "evidence_id", name=f"uq_{table}_evidence"),
            ForeignKeyConstraint(
                ["tenant_id", "registration_id"],
                [root + ".tenant_id", root + ".id"],
                name=f"fk_{table}_registration",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "attempt_id"],
                [attempt + ".tenant_id", attempt + ".id"],
                name=f"fk_{table}_attempt",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "task_id"], ["tasks.tenant_id", "tasks.id"], name=f"fk_{table}_task"
            ),
            ForeignKeyConstraint(
                ["tenant_id", "output_artifact_id", "output_artifact_version"],
                [
                    "artifact_versions.tenant_id",
                    "artifact_versions.artifact_id",
                    "artifact_versions.version",
                ],
                name=f"fk_{table}_output",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "evidence_id"],
                ["evidence.tenant_id", "evidence.id"],
                name=f"fk_{table}_evidence",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "link_id"],
                ["artifact_evidence_links.tenant_id", "artifact_evidence_links.id"],
                name=f"fk_{table}_link",
            ),
            ForeignKeyConstraint(
                ["tenant_id", "created_by"],
                ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
                name=f"fk_{table}_actor",
            ),
            CheckConstraint(
                "output_artifact_version>=1 AND output_checksum ~ '^[0-9a-f]{64}$' "
                "AND checksum ~ '^[0-9a-f]{64}$'",
                name=f"ck_{table}_hash",
            ),
            CheckConstraint(
                "jsonb_typeof(body)='object' AND octet_length(body::text)<=16384",
                name=f"ck_{table}_body",
            ),
        )


class SkillRunResult(_Result, Base):
    __tablename__ = "skill_run_results"


class ToolCallResult(_Result, Base):
    __tablename__ = "tool_call_results"
