"""Immutable evaluation inputs/assignments. Temporal owns every case Task's lifecycle."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
    true,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class EvaluationCaseInput(Base):
    __tablename__ = "evaluation_case_inputs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "dataset_id", "dataset_version"],
            [
                "dataset_versions.tenant_id",
                "dataset_versions.dataset_id",
                "dataset_versions.version",
            ],
            name="fk_case_input_dataset",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "artifact_id", "artifact_version"],
            [
                "artifact_versions.tenant_id",
                "artifact_versions.artifact_id",
                "artifact_versions.version",
            ],
            name="fk_case_input_artifact",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_case_input_creator",
        ),
        CheckConstraint(
            "checksum ~ '^[0-9a-f]{64}$' AND preset_checksum ~ '^[0-9a-f]{64}$'",
            name="ck_case_input_checksums",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    dataset_id: Mapped[UUID] = mapped_column(primary_key=True)
    dataset_version: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    artifact_id: Mapped[UUID] = mapped_column(nullable=False)
    artifact_version: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    preset_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EvaluationRun(Base):
    __tablename__ = "evaluation_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_evaluation_run_tenant"),
        UniqueConstraint(
            "tenant_id", "organization_id", "workspace_id", "id", name="uq_evaluation_run_scope"
        ),
        UniqueConstraint(
            "tenant_id", "requested_by", "request_key", name="uq_evaluation_run_request"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "organization_id", "workspace_id"],
            ["workspaces.tenant_id", "workspaces.organization_id", "workspaces.id"],
            name="fk_run_workspace",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "release_id"],
            [
                "employee_releases.tenant_id",
                "employee_releases.digital_employee_id",
                "employee_releases.id",
            ],
            name="fk_run_candidate",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "employee_id", "evaluation_context_id"],
            [
                "employee_evaluation_contexts.tenant_id",
                "employee_evaluation_contexts.employee_id",
                "employee_evaluation_contexts.id",
            ],
            name="fk_run_context",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "suite_id", "suite_version"],
            ["suite_versions.tenant_id", "suite_versions.suite_id", "suite_versions.version"],
            name="fk_run_suite",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "dataset_id", "dataset_version"],
            [
                "dataset_versions.tenant_id",
                "dataset_versions.dataset_id",
                "dataset_versions.version",
            ],
            name="fk_run_dataset",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "requested_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_run_requester",
        ),
        CheckConstraint(
            "checksum ~ '^[0-9a-f]{64}$' AND request_hash ~ '^[0-9a-f]{64}$' "
            "AND jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=262144",
            name="ck_run_snapshot",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    organization_id: Mapped[UUID] = mapped_column(nullable=False)
    workspace_id: Mapped[UUID] = mapped_column(nullable=False)
    employee_id: Mapped[UUID] = mapped_column(nullable=False)
    release_id: Mapped[UUID] = mapped_column(nullable=False)
    evaluation_context_id: Mapped[UUID] = mapped_column(nullable=False)
    suite_id: Mapped[UUID] = mapped_column(nullable=False)
    suite_version: Mapped[int] = mapped_column(Integer, nullable=False)
    dataset_id: Mapped[UUID] = mapped_column(nullable=False)
    dataset_version: Mapped[int] = mapped_column(Integer, nullable=False)
    requested_by: Mapped[UUID] = mapped_column(nullable=False)
    request_key: Mapped[str] = mapped_column(String(128), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class EvaluationRound(Base):
    __tablename__ = "evaluation_rounds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["evaluation_runs.tenant_id", "evaluation_runs.id"],
            name="fk_round_run",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "budget_account_id"],
            ["model_budget_accounts.tenant_id", "model_budget_accounts.id"],
            name="fk_round_budget",
        ),
        UniqueConstraint("tenant_id", "budget_account_id", name="uq_round_budget"),
        CheckConstraint("round_number BETWEEN 1 AND 3", name="ck_round_number"),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    round_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    budget_account_id: Mapped[UUID] = mapped_column(nullable=False)


class EvaluationCaseTask(Base):
    __tablename__ = "evaluation_case_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id", "round_number"],
            [
                "evaluation_rounds.tenant_id",
                "evaluation_rounds.run_id",
                "evaluation_rounds.round_number",
            ],
            name="fk_case_task_round",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"], ["tasks.tenant_id", "tasks.id"], name="fk_case_task_task"
        ),
        UniqueConstraint("tenant_id", "task_id", name="uq_case_task_assignment"),
        UniqueConstraint(
            "tenant_id",
            "run_id",
            "round_number",
            "case_id",
            "task_id",
            name="uq_case_task_result_source",
        ),
        CheckConstraint("input_digest ~ '^[0-9a-f]{64}$'", name="ck_case_task_digest"),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    round_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    input_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    start_required: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=true())
