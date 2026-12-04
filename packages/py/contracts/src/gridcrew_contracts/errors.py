"""Stable API error envelope."""

from typing import Any

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class ErrorBody(ContractModel):
    code: str = Field(pattern=r"^GC-[A-Z0-9-]+$")
    message: str
    details: dict[str, Any] = Field(default_factory=dict)
    correlation_id: str
    trace_id: str


class ErrorEnvelope(ContractModel):
    error: ErrorBody
