"""Capture the actual bounded Activity return without granting any model send."""

from typing import Protocol

from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest


class CognitiveReturnJournal(Protocol):
    async def record(
        self,
        request: ModelCallInputs | ModelCallRequest,
        funded_request: ModelCallRequest,
        result: CognitiveStepResult,
        *,
        activity_id: str,
        activity_attempt: int,
    ) -> None: ...
