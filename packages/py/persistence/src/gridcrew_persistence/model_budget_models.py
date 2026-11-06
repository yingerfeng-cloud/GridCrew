"""Budget facts linked to concrete existing Activity operations, never a scheduler."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from gridcrew_persistence.models import Base


class ModelBudgetPool(Base):
    __tablename__ = "model_budget_pools"
    __table_args__ = (
        UniqueConstraint("tenant_id", "profile_key", name="uq_model_budget_pool_tenant"),
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_model_budget_pool_creator",
        ),
        CheckConstraint("profile_key = 'm3-acceptance-v1'", name="ck_model_budget_profile"),
    )
    # One approved profile across this database; changing tenant cannot mint another 500 CNY pool.
    profile_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    created_by: Mapped[UUID] = mapped_column(ForeignKey("principals.id"), nullable=False)


class ModelBudgetAccount(Base):
    __tablename__ = "model_budget_accounts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_model_budget_account_tenant"),
        UniqueConstraint("profile_key", "kind", "bucket_key", name="uq_model_budget_bucket"),
        ForeignKeyConstraint(
            ["tenant_id", "profile_key"],
            ["model_budget_pools.tenant_id", "model_budget_pools.profile_key"],
            name="fk_model_budget_account_pool",
        ),
        CheckConstraint("kind IN ('total','daily','round','task')", name="ck_model_budget_kind"),
        CheckConstraint(
            "kind <> 'total' OR bucket_key = 'total'", name="ck_model_budget_total_bucket"
        ),
        CheckConstraint(
            "limit_amount > 0 AND held_amount >= 0 AND settled_amount >= 0",
            name="ck_model_budget_amounts",
        ),
        CheckConstraint(
            "limit_amount <= CASE kind WHEN 'total' THEN 500 WHEN 'daily' THEN 100 "
            "WHEN 'round' THEN 30 WHEN 'task' THEN 1 END",
            name="ck_model_budget_ceiling",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    profile_key: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    bucket_key: Mapped[str] = mapped_column(String(128), nullable=False)
    limit_amount: Mapped[Decimal] = mapped_column(Numeric(38, 8), nullable=False)
    held_amount: Mapped[Decimal] = mapped_column(
        Numeric(38, 8), nullable=False, default=Decimal("0")
    )
    settled_amount: Mapped[Decimal] = mapped_column(
        Numeric(38, 8), nullable=False, default=Decimal("0")
    )


class ModelBudgetTaskBinding(Base):
    """Accounting assignment, not an EvaluationRun or permission to execute a Task."""

    __tablename__ = "model_budget_task_bindings"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["tasks.tenant_id", "tasks.id"],
            name="fk_model_budget_binding_task",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "profile_key"],
            ["model_budget_pools.tenant_id", "model_budget_pools.profile_key"],
            name="fk_model_budget_binding_pool",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "round_account_id"],
            ["model_budget_accounts.tenant_id", "model_budget_accounts.id"],
            name="fk_model_budget_binding_round",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by"],
            ["tenant_memberships.tenant_id", "tenant_memberships.principal_id"],
            name="fk_model_budget_binding_creator",
        ),
        CheckConstraint("profile_key = 'm3-acceptance-v1'", name="ck_model_budget_binding_profile"),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    profile_key: Mapped[str] = mapped_column(String(64), nullable=False)
    round_account_id: Mapped[UUID] = mapped_column(nullable=False)
    created_by: Mapped[UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ModelBudgetReservation(Base):
    __tablename__ = "model_budget_reservations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_model_budget_reservation_tenant"),
        UniqueConstraint("tenant_id", "operation_id", name="uq_model_budget_operation"),
        ForeignKeyConstraint(
            ["tenant_id", "operation_id"],
            ["activity_operations.tenant_id", "activity_operations.operation_id"],
            name="fk_model_budget_operation",
        ),
        CheckConstraint("request_hash ~ '^[0-9a-f]{64}$'", name="ck_model_budget_request_hash"),
        CheckConstraint("amount > 0 AND amount <= 1", name="ck_model_budget_reservation_amount"),
        CheckConstraint("revision >= 1", name="ck_model_budget_reservation_revision"),
        CheckConstraint(
            "state IN ('held','pending','settled','released')",
            name="ck_model_budget_reservation_state",
        ),
        CheckConstraint(
            "state <> 'released' OR sent_at IS NULL", name="ck_model_budget_release_unsent"
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    operation_id: Mapped[UUID] = mapped_column(nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(38, 8), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


class ModelBudgetReservationAccount(Base):
    __tablename__ = "model_budget_reservation_accounts"
    __table_args__ = (
        Index("ix_model_budget_links_account", "tenant_id", "account_id", "reservation_id"),
        ForeignKeyConstraint(
            ["tenant_id", "reservation_id"],
            ["model_budget_reservations.tenant_id", "model_budget_reservations.id"],
            name="fk_model_budget_reservation_link",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "account_id"],
            ["model_budget_accounts.tenant_id", "model_budget_accounts.id"],
            name="fk_model_budget_account_link",
        ),
    )
    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    reservation_id: Mapped[UUID] = mapped_column(primary_key=True)
    account_id: Mapped[UUID] = mapped_column(primary_key=True)


class ModelBudgetSettlement(Base):
    __tablename__ = "model_budget_settlements"
    __table_args__ = (
        Index(
            "ix_model_budget_settlement_reservation_kind", "tenant_id", "reservation_id", "kind"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "reservation_id"],
            ["model_budget_reservations.tenant_id", "model_budget_reservations.id"],
            name="fk_model_budget_settlement_reservation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "evidence_id"],
            ["evidence.tenant_id", "evidence.id"],
            name="fk_model_budget_settlement_evidence",
        ),
        UniqueConstraint("tenant_id", "evidence_id", name="uq_model_budget_charge_proof"),
        Index(
            "uq_model_budget_primary",
            "tenant_id",
            "reservation_id",
            unique=True,
            postgresql_where=text("kind = 'primary'"),
        ),
        Index(
            "uq_model_budget_test_calculation",
            "tenant_id",
            "reservation_id",
            unique=True,
            postgresql_where=text("kind = 'test_calculation'"),
        ),
        CheckConstraint("proof_hash ~ '^[0-9a-f]{64}$'", name="ck_model_budget_proof_hash"),
        CheckConstraint(
            "kind IN ('primary','additional','unsent_release','test_calculation')",
            name="ck_model_budget_settlement_kind",
        ),
        CheckConstraint("amount >= 0", name="ck_model_budget_settlement_amount"),
        CheckConstraint(
            "(kind = 'unsent_release' AND evidence_id IS NULL AND amount = 0) OR "
            "(kind <> 'unsent_release' AND evidence_id IS NOT NULL)",
            name="ck_model_budget_settlement_source",
        ),
    )
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(ForeignKey("tenants.id"), nullable=False)
    reservation_id: Mapped[UUID] = mapped_column(nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(38, 8), nullable=False)
    proof_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    evidence_id: Mapped[UUID | None] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
