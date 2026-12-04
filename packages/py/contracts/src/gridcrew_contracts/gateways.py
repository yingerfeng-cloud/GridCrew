"""Supplier-neutral M3 call contracts; no provider, transport or workflow adapter."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    OutputContractReference,
    PayloadReference,
    PositiveInteger,
    non_nil_uuid,
)

GatewayOutcome = Literal["completed", "failed", "unknown", "cancelled"]
GatewayErrorCategory = Literal[
    "validation",
    "authorization",
    "privacy",
    "budget_exhausted",
    "conflict",
    "permanent_dependency",
    "transient_dependency",
    "outcome_unknown",
    "cancelled",
]
NonnegativeInteger = Annotated[int, Field(strict=True, ge=0)]
Amount = Annotated[Decimal, Field(ge=0, allow_inf_nan=False, max_digits=24, decimal_places=8)]
GatewaySchemaVersion = Annotated[int, Field(strict=True, ge=1, le=1)]


class GatewayExecutionContext(FrozenContract):
    """A descriptive context, never a trusted authorization assertion."""

    scope: AssetScopeContract
    owner_type: Literal["task", "evaluation", "publication"]
    owner_id: UUID
    release: AssetVersionContract
    purpose: Literal["formal", "evaluation", "sandbox"]
    input_revision: PositiveInteger
    input_digest: Checksum
    run_generation: PositiveInteger
    logical_step: LogicalKey
    actor_principal_id: UUID
    correlation_id: UUID

    @model_validator(mode="after")
    def validate_context_shape(self) -> Self:
        for name in ("owner_id", "actor_principal_id", "correlation_id"):
            non_nil_uuid(getattr(self, name), name)
        if self.release.kind != "employee_release":
            raise ValueError("context requires an employee_release reference")
        if self.release.scope.tenant_id != self.scope.tenant_id:
            raise ValueError("context and release must describe the same tenant")
        return self


class GatewayError(FrozenContract):
    category: GatewayErrorCategory
    reason_code: LogicalKey


class ModelCallInputs(FrozenContract):
    """Semantic inputs before budget allocation; never fabricate a reservation reference."""

    schema_version: GatewaySchemaVersion = 1
    context: GatewayExecutionContext
    policy: AssetVersionContract
    operation: Literal["understand", "route", "plan", "explain", "repair"]
    input_references: tuple[PayloadReference, ...] = Field(min_length=1, max_length=32)
    output_contract: OutputContractReference
    deadline: AwareDatetime
    max_input_tokens: PositiveInteger
    max_output_tokens: PositiveInteger

    @model_validator(mode="after")
    def validate_policy(self) -> Self:
        if (
            self.policy.kind != "model_policy"
            or self.policy.scope.tenant_id != self.context.scope.tenant_id
        ):
            raise ValueError("model inputs require a policy in their context tenant")
        return self


class ModelCallRequest(FrozenContract):
    schema_version: GatewaySchemaVersion = 1
    call_key: Annotated[str, Field(min_length=1, max_length=512, pattern=r"^\S+$")]
    request_hash: Checksum
    context: GatewayExecutionContext
    policy: AssetVersionContract
    operation: Literal["understand", "route", "plan", "explain", "repair"]
    input_references: tuple[PayloadReference, ...] = Field(min_length=1, max_length=32)
    output_contract: OutputContractReference
    deadline: AwareDatetime
    max_input_tokens: PositiveInteger
    max_output_tokens: PositiveInteger
    budget_reservation_id: UUID

    @model_validator(mode="after")
    def validate_request_shape(self) -> Self:
        non_nil_uuid(self.budget_reservation_id, "budget_reservation_id")
        if self.policy.kind != "model_policy":
            raise ValueError("model request requires a model_policy reference")
        if self.policy.scope.tenant_id != self.context.scope.tenant_id:
            raise ValueError("model policy must describe the context tenant")
        return self


class TokenUsage(FrozenContract):
    """Normalized totals include their cached/reasoning subsets; None means unavailable."""

    input_tokens: NonnegativeInteger | None = None
    output_tokens: NonnegativeInteger | None = None
    cached_input_tokens: NonnegativeInteger | None = None
    reasoning_output_tokens: NonnegativeInteger | None = None

    @model_validator(mode="after")
    def validate_subsets(self) -> Self:
        if (
            self.input_tokens is not None
            and self.cached_input_tokens is not None
            and self.cached_input_tokens > self.input_tokens
        ):
            raise ValueError("cached tokens exceed normalized input tokens")
        if (
            self.output_tokens is not None
            and self.reasoning_output_tokens is not None
            and self.reasoning_output_tokens > self.output_tokens
        ):
            raise ValueError("reasoning tokens exceed normalized output tokens")
        return self


class CallCost(FrozenContract):
    status: Literal["actual", "estimated", "unknown"]
    currency: Literal["CNY", "USD"] | None = None
    price_version: Annotated[str, Field(min_length=1, max_length=128)] | None = None
    estimated_amount: Amount | None = None
    actual_amount: Amount | None = None

    @model_validator(mode="after")
    def validate_cost_knowledge(self) -> Self:
        has_amount = self.estimated_amount is not None or self.actual_amount is not None
        if has_amount and (self.currency is None or self.price_version is None):
            raise ValueError("known amounts require currency and a price version")
        if self.status == "actual" and self.actual_amount is None:
            raise ValueError("actual cost requires an actual amount")
        if self.status == "estimated" and self.estimated_amount is None:
            raise ValueError("estimated cost requires an estimate")
        if self.status != "actual" and self.actual_amount is not None:
            raise ValueError("unsettled cost cannot claim an actual amount")
        return self


class ModelCallReceipt(FrozenContract):
    schema_version: GatewaySchemaVersion = 1
    call_key: Annotated[str, Field(min_length=1, max_length=512, pattern=r"^\S+$")]
    request_hash: Checksum
    attempt: PositiveInteger
    outcome: GatewayOutcome
    provider_key: LogicalKey
    requested_target: Annotated[str, Field(min_length=1, max_length=256)]
    actual_model: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    provider_request_id: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    response: PayloadReference | None = None
    schema_validation: Literal["valid", "invalid", "not_checked"] = "not_checked"
    validated_contract: OutputContractReference | None = None
    usage: TokenUsage
    cost: CallCost
    sent_at: AwareDatetime | None = None
    received_at: AwareDatetime | None = None
    cancelled_late: bool = Field(default=False, strict=True)
    evidence_ids: tuple[UUID, ...] = Field(default=(), max_length=16)
    error: GatewayError | None = None

    @model_validator(mode="after")
    def validate_receipt_knowledge(self) -> Self:
        for evidence_id in self.evidence_ids:
            non_nil_uuid(evidence_id, "evidence_id")
        if self.received_at is not None:
            if self.sent_at is None or self.received_at < self.sent_at:
                raise ValueError("received timestamp requires an earlier sent timestamp")
        if self.outcome == "completed":
            if (
                self.response is None
                or self.schema_validation != "valid"
                or self.validated_contract is None
                or self.error is not None
                or self.sent_at is None
                or self.received_at is None
                or self.cancelled_late
            ):
                raise ValueError("completed gateway result requires a validated, timely response")
        elif self.outcome == "unknown":
            if self.error is None or self.error.category != "outcome_unknown":
                raise ValueError("unknown outcome requires an explicit unknown error")
            if self.schema_validation == "valid":
                raise ValueError("unknown outcome cannot expose a validated decision")
        elif self.error is None:
            raise ValueError("failed or cancelled receipt requires an error")
        return self


class ToolCallRequest(FrozenContract):
    schema_version: GatewaySchemaVersion = 1
    operation_id: UUID
    request_hash: Checksum
    context: GatewayExecutionContext
    tool: AssetVersionContract
    connector: AssetVersionContract
    environment: AssetVersionContract
    target: PayloadReference
    parameters: PayloadReference
    effect: Literal["read", "write"]
    approval_id: UUID | None = None
    approval_subject_digest: Checksum | None = None
    deadline: AwareDatetime

    @model_validator(mode="after")
    def validate_tool_shape(self) -> Self:
        non_nil_uuid(self.operation_id, "operation_id")
        for name, kind in (
            ("tool", "tool"),
            ("connector", "connector"),
            ("environment", "connector_environment"),
        ):
            reference = getattr(self, name)
            if reference.kind != kind or reference.scope.tenant_id != self.context.scope.tenant_id:
                raise ValueError("tool references must have matching kinds and tenant descriptors")
        if self.approval_id is not None:
            non_nil_uuid(self.approval_id, "approval_id")
        if (self.approval_id is None) != (self.approval_subject_digest is None):
            raise ValueError("approval reference and subject digest must be supplied together")
        # A reference is descriptive; the later gateway must independently verify the approval.
        if self.effect == "write" and self.approval_id is None:
            raise ValueError("write request must describe an approval reference")
        return self


class ToolCallReceipt(FrozenContract):
    schema_version: GatewaySchemaVersion = 1
    operation_id: UUID
    request_hash: Checksum
    outcome: GatewayOutcome
    effect: Literal["read", "write", "unknown"]
    result: PayloadReference | None = None
    server_request_id: Annotated[str, Field(min_length=1, max_length=256)] | None = None
    supports_idempotency: bool = Field(strict=True)
    supports_receipt_query: bool = Field(strict=True)
    evidence_ids: tuple[UUID, ...] = Field(default=(), max_length=16)
    error: GatewayError | None = None

    @model_validator(mode="after")
    def validate_receipt_shape(self) -> Self:
        non_nil_uuid(self.operation_id, "operation_id")
        for evidence_id in self.evidence_ids:
            non_nil_uuid(evidence_id, "evidence_id")
        if self.outcome == "completed":
            if self.result is None or self.server_request_id is None or self.error is not None:
                raise ValueError("completed tool result requires result and server receipt")
            if self.effect == "unknown":
                raise ValueError("completed tool receipt must describe its observed effect")
        elif self.outcome == "unknown":
            if self.error is None or self.error.category != "outcome_unknown":
                raise ValueError("unknown tool outcome requires an explicit unknown error")
        elif self.error is None:
            raise ValueError("failed or cancelled tool receipt requires an error")
        return self
