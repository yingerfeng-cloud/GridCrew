"""Explicit in-memory return port for tests of the host/SDK, never SQL acceptance."""

from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest


class SoftwareCognitionJournal:
    def __init__(self) -> None:
        self.records: list[
            tuple[
                ModelCallInputs | ModelCallRequest, ModelCallRequest, CognitiveStepResult, str, int
            ]
        ] = []

    async def record(
        self,
        request: ModelCallInputs | ModelCallRequest,
        funded_request: ModelCallRequest,
        result: CognitiveStepResult,
        *,
        activity_id: str,
        activity_attempt: int,
    ) -> None:
        self.records.append((request, funded_request, result, activity_id, activity_attempt))
