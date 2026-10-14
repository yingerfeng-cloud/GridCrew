"""Content-free task model call projections; receipts are not aggregate settlement."""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import AwareDatetime, Field

from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.gateways import Amount, GatewayErrorCategory, GatewayOutcome, TokenUsage


class TaskModelCallView(FrozenContract):
    id: UUID
    task_id: UUID
    state: Literal["registered", "claimed", "sending", "unknown", "received"]
    attempt_count: Annotated[int, Field(strict=True, ge=0, le=6)]
    created_at: AwareDatetime
    deadline: AwareDatetime


class TaskModelCallList(FrozenContract):
    tenant_id: UUID
    task_id: UUID
    items: tuple[TaskModelCallView, ...]
    next_cursor: UUID | None = None


class TaskModelReceiptView(FrozenContract):
    id: UUID
    call_id: UUID
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    recorded_at: AwareDatetime
    outcome: GatewayOutcome
    schema_validation: Literal["valid", "invalid", "not_checked"]
    cancelled_late: bool
    usage: TokenUsage
    cost_status: Literal["actual", "estimated", "unknown"]
    currency: Literal["CNY", "USD"] | None
    estimated_amount: Amount | None
    actual_amount: Amount | None
    sent_at: AwareDatetime | None
    received_at: AwareDatetime | None
    error_category: GatewayErrorCategory | None


class TaskModelReceiptList(FrozenContract):
    tenant_id: UUID
    task_id: UUID
    call_id: UUID
    items: tuple[TaskModelReceiptView, ...]
    next_cursor: UUID | None = None
