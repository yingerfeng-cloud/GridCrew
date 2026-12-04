"""Model request, lease, send and receipt facts; never Task lifecycle authority."""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class ModelCall(Base):
    __tablename__ = "model_calls"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_model_call_tenant"),
        UniqueConstraint("tenant_id", "call_key", name="uq_model_call_key"),
        UniqueConstraint("tenant_id", "operation_id", name="uq_model_call_operation"),
        ForeignKeyConstraint(
            ["tenant_id", "operation_id"],
            ["activity_operations.tenant_id", "activity_operations.operation_id"],
            name="fk_model_call_operation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "budget_reservation_id"],
            ["model_budget_reservations.tenant_id", "model_budget_reservations.id"],
            name="fk_model_call_budget",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "model_policy_id", "model_policy_version"],
            [
                "model_policy_versions.tenant_id",
                "model_policy_versions.object_id",
                "model_policy_versions.version",
            ],
            name="fk_model_call_policy",
        ),
        CheckConstraint("revision >= 1", name="ck_model_call_revision"),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_model_call_hash"),
        CheckConstraint(
            "state IN ('registered','claimed','sending','unknown','received')",
            name="ck_model_call_state",
        ),
        CheckConstraint(
            "fence >= 0 AND attempt_count >= 0 AND attempt_count <= 6",
            name="ck_model_call_attempt_count",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    operation_id: Mapped[UUID] = mapped_column(nullable=False)
    call_key: Mapped[str] = mapped_column(String(128), nullable=False)
    model_policy_id: Mapped[UUID] = mapped_column(nullable=False)
    model_policy_version: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    request_body: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    budget_reservation_id: Mapped[UUID] = mapped_column(nullable=False)
    deadline: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    fence: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ModelCallAttempt(Base):
    __tablename__ = "model_call_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "call_id"],
            ["model_calls.tenant_id", "model_calls.id"],
            name="fk_model_attempt_call",
        ),
        CheckConstraint(
            "number >= 1 AND number <= 6 AND fence >= 1", name="ck_model_attempt_number"
        ),
        CheckConstraint(
            "state IN ('claimed','abandoned_unsent','sending','unknown','received')",
            name="ck_model_attempt_state",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "owner_principal_id"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_model_attempt_owner",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    call_id: Mapped[UUID] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(Integer, primary_key=True)
    fence: Mapped[int] = mapped_column(Integer, nullable=False)
    claim_handle: Mapped[UUID] = mapped_column("token", nullable=False)
    owner_principal_id: Mapped[UUID] = mapped_column(nullable=False)
    lease_until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    target_key: Mapped[str] = mapped_column(String(128), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ModelCallStoredReceipt(Base):
    __tablename__ = "model_call_receipts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "call_id", "attempt_number"],
            [
                "model_call_attempts.tenant_id",
                "model_call_attempts.call_id",
                "model_call_attempts.number",
            ],
            name="fk_model_receipt_attempt",
        ),
        UniqueConstraint(
            "tenant_id", "call_id", "attempt_number", "checksum", name="uq_model_receipt_bytes"
        ),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_model_receipt_hash"),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    call_id: Mapped[UUID] = mapped_column(nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    body: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ModelCallSendBinding(Base):
    """Exact nonsecret account/target identity captured in the send transaction."""

    __tablename__ = "model_call_send_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "input_evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            name="fk_model_send_input_evidence",
        ),
        CheckConstraint(
            "(input_evidence_id IS NULL AND input_evidence_checksum IS NULL "
            "AND input_payload_checksum IS NULL) OR "
            "(input_evidence_id IS NOT NULL AND input_evidence_checksum IS NOT NULL "
            "AND input_payload_checksum IS NOT NULL "
            "AND input_evidence_checksum ~ '^[0-9a-f]{64}$' "
            "AND input_payload_checksum ~ '^[0-9a-f]{64}$')",
            name="ck_model_send_input_evidence",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "call_id", "attempt_number"],
            [
                "model_call_attempts.tenant_id",
                "model_call_attempts.call_id",
                "model_call_attempts.number",
            ],
            name="fk_model_send_binding_attempt",
        ),
        CheckConstraint("checksum ~ '^[0-9a-f]{64}$'", name="ck_model_send_binding_checksum"),
        CheckConstraint(
            "jsonb_typeof(snapshot)='object' AND octet_length(snapshot::text)<=8192",
            name="ck_model_send_binding_snapshot",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    call_id: Mapped[UUID] = mapped_column(primary_key=True)
    attempt_number: Mapped[int] = mapped_column(Integer, primary_key=True)
    snapshot: Mapped[dict[str, object]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    input_evidence_id: Mapped[UUID | None] = mapped_column()
    input_evidence_checksum: Mapped[str | None] = mapped_column(String(64))
    input_payload_checksum: Mapped[str | None] = mapped_column(String(64))
