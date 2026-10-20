"""Append-only evaluation result facts; no task or evaluation execution state machine."""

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


class EvaluationResult(Base):
    __tablename__ = "evaluation_results"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_evaluation_result_tenant"),
        UniqueConstraint("tenant_id", "id", "run_id", name="uq_evaluation_result_run"),
        UniqueConstraint(
            "tenant_id", "created_by", "request_key", name="uq_evaluation_result_request"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id", "workspace_id", "run_id"],
            [
                "evaluation_runs.tenant_id",
                "evaluation_runs.organization_id",
                "evaluation_runs.workspace_id",
                "evaluation_runs.id",
            ],
            name="fk_evaluation_result_run",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_evaluation_result_creator",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            name="fk_evaluation_result_evidence",
            deferrable=True,
            initially="DEFERRED",
        ),
        CheckConstraint(
            "status IN ('passed','failed','unknown') AND publication_qualification='not_issued'",
            name="ck_evaluation_result_status",
        ),
        CheckConstraint(
            "run_checksum ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' "
            "AND result_checksum ~ '^[0-9a-f]{64}$' AND document_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_evaluation_result_checksums",
        ),
        CheckConstraint(
            "jsonb_typeof(document)='object' AND octet_length(document::text)<=16384 "
            "AND jsonb_typeof(summary)='object' AND octet_length(summary::text)<=262144",
            name="ck_evaluation_result_documents",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    run_id: Mapped[UUID] = mapped_column(nullable=False)
    run_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    journal_collection_id: Mapped[UUID] = mapped_column(nullable=False)
    request_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    document_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    summary: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    publication_qualification: Mapped[str] = mapped_column(String(32), nullable=False)
    evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EvaluationCaseResult(Base):
    __tablename__ = "evaluation_case_results"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "result_id", "run_id"],
            ["evaluation_results.tenant_id", "evaluation_results.id", "evaluation_results.run_id"],
            name="fk_evaluation_case_result_collection",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id", "round_number", "case_id", "task_id"],
            [
                "evaluation_case_tasks.tenant_id",
                "evaluation_case_tasks.run_id",
                "evaluation_case_tasks.round_number",
                "evaluation_case_tasks.case_id",
                "evaluation_case_tasks.task_id",
            ],
            name="fk_evaluation_case_result_assignment",
        ),
        CheckConstraint(
            "round_number BETWEEN 1 AND 3 AND checksum ~ '^[0-9a-f]{64}$' "
            "AND status IN ('passed','failed','unknown')",
            name="ck_evaluation_case_result_identity",
        ),
        CheckConstraint(
            "jsonb_typeof(body)='object' AND octet_length(body::text)<=65536",
            name="ck_evaluation_case_result_body",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    result_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(nullable=False)
    round_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    body: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)


class EvaluationRoundResult(Base):
    __tablename__ = "evaluation_round_results"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "result_id", "run_id"],
            ["evaluation_results.tenant_id", "evaluation_results.id", "evaluation_results.run_id"],
            name="fk_evaluation_round_result_collection",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id", "round_number"],
            [
                "evaluation_rounds.tenant_id",
                "evaluation_rounds.run_id",
                "evaluation_rounds.round_number",
            ],
            name="fk_evaluation_round_result_assignment",
        ),
        CheckConstraint(
            "round_number BETWEEN 1 AND 3 AND checksum ~ '^[0-9a-f]{64}$' "
            "AND status IN ('passed','failed','unknown')",
            name="ck_evaluation_round_result_identity",
        ),
        CheckConstraint(
            "jsonb_typeof(body)='object' AND octet_length(body::text)<=65536",
            name="ck_evaluation_round_result_body",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    result_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(nullable=False)
    round_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    body: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
