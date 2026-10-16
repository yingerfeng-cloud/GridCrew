"""Private normalized account statements; usage estimates are never an actual charge.

These are GridCrew reconciliation formats, not vendor billing response schemas.
Only a controlled account-statement producer may issue their protected Evidence.
"""

import hashlib
from decimal import Decimal, InvalidOperation, localcontext
from typing import Annotated, Literal, Self
from uuid import UUID, uuid5

from pydantic import AwareDatetime, Field, field_validator, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.model_targets import ModelTargetDescriptor

CHARGE_KIND = "model_account_charge_v1"
CHARGE_SOURCE = "gridcrew.model.account-charge.v1"
CHARGE_NAMESPACE = UUID("c5d95a69-02ee-5e3d-88d7-b3db67655009")
CnyCharge = Annotated[Decimal, Field(ge=0, max_digits=38, decimal_places=8, allow_inf_nan=False)]


class ModelBillingEntry(FrozenContract):
    entry_key: Checksum
    attempt: Annotated[int, Field(strict=True, ge=1, le=6)]
    target: ModelTargetDescriptor = Field(repr=False)
    send_checksum: Checksum
    receipt_id: UUID
    receipt_checksum: Checksum
    provider_request_id_checksum: Checksum
    charged_at: AwareDatetime
    amount_cny: CnyCharge

    @field_validator("amount_cny", mode="before")
    @classmethod
    def exact_money(cls, value: object) -> object:
        if not isinstance(value, (str, Decimal)):
            raise ValueError("account charge requires a decimal string or exact Decimal")
        try:
            return Decimal(value)
        except InvalidOperation:
            raise ValueError("account charge decimal string is invalid") from None

    @model_validator(mode="after")
    def receipt_identity(self) -> Self:
        non_nil_uuid(self.receipt_id, "receipt_id")
        return self


class ModelChargeStatement(FrozenContract):
    profile: Literal["gridcrew.model.normalized-account-statement.v1"] = (
        "gridcrew.model.normalized-account-statement.v1"
    )
    basis: Literal["confirmed_account_statement"]
    scope: AssetScopeContract
    task_id: UUID
    call_id: UUID
    operation_id: UUID
    reservation_id: UUID
    request_hash: Checksum
    currency: Literal["CNY"]
    confirmed_at: AwareDatetime
    entries: tuple[ModelBillingEntry, ...] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def exact_entries(self) -> Self:
        for name in ("task_id", "call_id", "operation_id", "reservation_id"):
            non_nil_uuid(getattr(self, name), name)
        if self.scope.organization_id is None or self.scope.workspace_id is None:
            raise ValueError("account statement needs the original concrete Task scope")
        if len({e.entry_key for e in self.entries}) != len(self.entries):
            raise ValueError("account statement entries must be unique")
        if any(e.charged_at > self.confirmed_at for e in self.entries):
            raise ValueError("statement cannot confirm a future charge")
        return self

    @property
    def amount_cny(self) -> Decimal:
        with localcontext() as precision:
            precision.prec = 50
            return sum((e.amount_cny for e in self.entries), start=Decimal("0"))


class ModelChargeDocument(FrozenContract):
    profile: Literal["gridcrew.model.account-charge.v1"] = "gridcrew.model.account-charge.v1"
    scope: AssetScopeContract
    task_id: UUID
    call_id: UUID
    operation_id: UUID
    reservation_id: UUID
    request_hash: Checksum
    kind: Literal["primary", "additional"]
    statement: PayloadReference
    statement_bytes: Annotated[int, Field(strict=True, ge=1, le=131072)]
    entry_keys: tuple[Checksum, ...] = Field(min_length=1, max_length=64)
    amount_cny: CnyCharge
    currency: Literal["CNY"]
    collector_principal_id: UUID
    confirmed_at: AwareDatetime

    @field_validator("amount_cny", mode="before")
    @classmethod
    def exact_money(cls, value: object) -> object:
        return ModelBillingEntry.exact_money(value)

    @model_validator(mode="after")
    def identity(self) -> Self:
        for name in (
            "task_id",
            "call_id",
            "operation_id",
            "reservation_id",
            "collector_principal_id",
        ):
            non_nil_uuid(getattr(self, name), name)
        if self.entry_keys != tuple(sorted(set(self.entry_keys))):
            raise ValueError("charge proof entry keys must be unique and canonically ordered")
        return self

    def evidence_id(self) -> UUID:
        # Exact proof bytes are immutable; duplicate entry accounting is checked
        # against all previous settlements under the original reservation lock.
        from gridcrew_contracts.employee_assembly import assembly_bytes

        checksum = hashlib.sha256(assembly_bytes(self.model_dump(mode="json"))).hexdigest()
        return uuid5(CHARGE_NAMESPACE, checksum)
