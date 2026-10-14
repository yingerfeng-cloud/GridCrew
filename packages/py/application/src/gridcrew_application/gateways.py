"""M3 pure gateway ports and bounded structured-output validation."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Protocol

from gridcrew_contracts.assembly import FrozenContract, OutputContractReference
from gridcrew_contracts.gateways import (
    ModelCallReceipt,
    ModelCallRequest,
    ToolCallReceipt,
    ToolCallRequest,
)
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from pydantic import ValidationError


class ModelGateway(Protocol):
    async def invoke(self, request: ModelCallRequest) -> ModelCallReceipt: ...


class ToolGateway(Protocol):
    async def invoke(self, request: ToolCallRequest) -> ToolCallReceipt: ...


class StructuredOutputError(ValueError):
    """Carries only a bounded reason, not the provider response or Pydantic input."""

    def __init__(self, reason_code: str) -> None:
        self.reason_code = reason_code
        super().__init__(reason_code)


@dataclass(frozen=True, slots=True)
class ValidatedOutput[OutputT: FrozenContract]:
    value: OutputT
    response_checksum: str
    contract: OutputContractReference


class StructuredOutputValidator[OutputT: FrozenContract]:
    """Checks bytes/JSON/types only; produces no authorization or execution decision."""

    def __init__(
        self,
        output_type: type[OutputT],
        *,
        schema_key: str,
        schema_version: int = 1,
        max_bytes: int = 65536,
        max_depth: int = 16,
        max_nodes: int = 4096,
    ) -> None:
        if output_type.model_config.get("extra") != "forbid" or not output_type.model_config.get(
            "frozen"
        ):
            raise ValueError("structured output contract must be frozen and reject extra fields")
        if any(type(value) is not int or value < 1 for value in (max_bytes, max_depth, max_nodes)):
            raise ValueError("structured output limits must be positive integers")
        self._output_type = output_type
        self._max_bytes = max_bytes
        self._max_depth = max_depth
        self._max_nodes = max_nodes
        schema_bytes = json.dumps(
            output_type.model_json_schema(),
            sort_keys=True,
            ensure_ascii=False,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        self.contract = OutputContractReference(
            schema_key=schema_key,
            schema_version=schema_version,
            checksum=hashlib.sha256(schema_bytes).hexdigest(),
        )
        self._schema_bytes = schema_bytes

    @property
    def schema_bytes(self) -> bytes:
        """The exact immutable deployment schema used to derive this contract reference."""
        return self._schema_bytes

    def validate(self, response: str | bytes) -> ValidatedOutput[OutputT]:
        try:
            value = decode_json(
                response,
                max_bytes=self._max_bytes,
                max_depth=self._max_depth,
                max_nodes=self._max_nodes,
            )
        except JsonShapeError as error:
            raise StructuredOutputError(str(error)) from None
        if not isinstance(value, dict):
            raise StructuredOutputError("object_required")
        canonical = json.dumps(
            value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        )
        try:
            parsed = self._output_type.model_validate_json(canonical, strict=True)
        except ValidationError:
            raise StructuredOutputError("schema_validation") from None
        raw = response.encode("utf-8") if isinstance(response, str) else response
        return ValidatedOutput(parsed, hashlib.sha256(raw).hexdigest(), self.contract)
