"""Collect closed-case decision sources; nothing here grants execution or a passing score."""

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.agent_decisions import HistoricalAgentDecisionCheck
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService


class EvaluationDecisionSourceReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseDecisionSources: ...


@dataclass(frozen=True, slots=True)
class HistoricalDecisionAnalysis:
    """Internal checked parameters; never serialized as an execution witness or model text."""

    source: EvaluationCaseDecisionSources
    checks: Mapping[UUID, HistoricalAgentDecisionCheck] = field(repr=False)


class EvaluationDecisionAnalysisReader(EvaluationDecisionSourceReader, Protocol):
    async def read_with_checks(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> HistoricalDecisionAnalysis: ...


class EvaluationCaseDecisionSourceService:
    def __init__(
        self, native: EvaluationCaseNativeSourceService, decisions: EvaluationDecisionSourceReader
    ) -> None:
        self._native, self._decisions = native, decisions

    async def read_case(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> EvaluationCaseDecisionSources:
        try:
            async with asyncio.timeout(60):
                native = await self._native.read_case(subject, run_id, round_number, case_id)
                if native.runs[-1].status in {"running", "continued_as_new"}:
                    raise InvalidMutation("Decision sources require a closed native Task chain")
                checksum = native_model_source_checksum(native)
                result = await self._decisions.read(subject, native)
                m = result.models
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
                    raise InvalidMutation("Historical decisions belong to another native case")
                current = await self._native.read_case(subject, run_id, round_number, case_id)
                if native_model_source_checksum(current) != checksum:
                    raise InvalidMutation("Native sources changed during decision reads")
                return result
        except TimeoutError:
            raise InvalidMutation(
                "Historical decision collection exceeded its time bound"
            ) from None
