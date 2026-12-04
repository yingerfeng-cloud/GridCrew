"""Append-only calibration sources, sends and observations; not a Task state machine."""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class ModelCalibrationRun(Base):
    __tablename__ = "model_calibration_runs"
    __table_args__ = (
        ForeignKeyConstraint(["tenant_id"], ["tenants.id"]),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_calibration_plan_hash"),
        CheckConstraint(
            "jsonb_typeof(document)='object' AND octet_length(document::text)<=16384",
            name="ck_calibration_plan_size",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class ModelCalibrationTask(Base):
    __tablename__ = "model_calibration_tasks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["model_calibration_runs.tenant_id", "model_calibration_runs.run_id"],
        ),
        ForeignKeyConstraint(["tenant_id", "task_id"], ["tasks.tenant_id", "tasks.id"]),
        UniqueConstraint("tenant_id", "run_id", "target_key", name="uq_calibration_target"),
        UniqueConstraint("tenant_id", "run_id", "task_id", name="uq_calibration_run_task"),
        CheckConstraint(
            "target_key IN ('bailian.cn.flash.20260715',"
            "'bailian.cn.qwen38flash.v1','ark.cn.lite.260915','openai.global.terra61.v1',"
            "'openai.global.luna6.v1','openai.global.sol61.v1','openai.global.terra61.none.v1')",
            name="ck_calibration_target",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(nullable=False)
    target_key: Mapped[str] = mapped_column(String(64), nullable=False)


class ModelCalibrationSend(Base):
    __tablename__ = "model_calibration_sends"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id", "task_id"],
            [
                "model_calibration_tasks.tenant_id",
                "model_calibration_tasks.run_id",
                "model_calibration_tasks.task_id",
            ],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "input_evidence_id"], ["evidence.tenant_id", "evidence.id"]
        ),
        UniqueConstraint("tenant_id", "task_id", "number", name="uq_calibration_probe_send"),
        CheckConstraint("number BETWEEN 1 AND 4", name="ck_calibration_probe_number"),
        CheckConstraint("payload_checksum ~ '^[0-9a-f]{64}$'", name="ck_calibration_payload_hash"),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    call_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(nullable=False)
    task_id: Mapped[UUID] = mapped_column(nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    input_evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    payload_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    namespace: Mapped[str] = mapped_column(String(128), nullable=False)
    workflow_id: Mapped[str] = mapped_column(String(256), nullable=False)
    workflow_run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sent_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    probe: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class ModelCalibrationReceipt(Base):
    __tablename__ = "model_calibration_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["model_calibration_sends.tenant_id", "model_calibration_sends.call_id"],
        ),
        ForeignKeyConstraint(
            ["tenant_id", "output_evidence_id"], ["evidence.tenant_id", "evidence.id"]
        ),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_calibration_receipt_hash"),
        CheckConstraint(
            "jsonb_typeof(document)='object' AND octet_length(document::text)<=16384",
            name="ck_calibration_receipt_size",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    call_id: Mapped[UUID] = mapped_column(primary_key=True)
    output_evidence_id: Mapped[UUID] = mapped_column(nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    document: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)


class ModelCalibrationStop(Base):
    __tablename__ = "model_calibration_stops"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            ["model_calibration_runs.tenant_id", "model_calibration_runs.run_id"],
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    run_id: Mapped[UUID] = mapped_column(primary_key=True)
    reason: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
