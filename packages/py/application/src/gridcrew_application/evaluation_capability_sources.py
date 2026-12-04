"""Closed native case collection; only historical facts, never commands or live permits."""

import asyncio
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService


class EvaluationCapabilitySourceReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseCapabilitySources: ...


class EvaluationCaseCapabilitySourceService:
    def __init__(
        self,
        native: EvaluationCaseNativeSourceService,
        capabilities: EvaluationCapabilitySourceReader,
    ) -> None:
        self._native, self._capabilities = native, capabilities

    async def read_case(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> EvaluationCaseCapabilitySources:
        try:
            async with asyncio.timeout(90):
                native = await self._native.read_case(subject, run_id, round_number, case_id)
                if native.runs[-1].status in {"running", "continued_as_new"}:
                    raise InvalidMutation("Capability sources require a closed native Task chain")
                checksum = native_model_source_checksum(native)
                result = await self._capabilities.read(subject, native)
                m = result.decisions.models
                if (
                    m.run_id,
                    m.run_checksum,
                    m.round_number,
                    m.case_id,
                    m.task_id,
                    m.native_source_checksum,
                ) != (
                    native.run_id,
                    native.run_checksum,
                    native.round_number,
                    native.case_id,
                    native.task_id,
                    checksum,
                ):
                    raise InvalidMutation("Capability sources belong to another native case")
                current = await self._native.read_case(subject, run_id, round_number, case_id)
                if native_model_source_checksum(current) != checksum:
                    raise InvalidMutation("Native sources changed during capability reads")
                return result
        except TimeoutError:
            raise InvalidMutation(
                "Historical capability collection exceeded its time bound"
            ) from None
