"""Prepare semantic inputs inside the current cognitive Activity, before any provider I/O."""

from typing import Protocol

from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest


class ModelCallPreparer(Protocol):
    async def prepare(self, inputs: ModelCallInputs) -> ModelCallRequest: ...
