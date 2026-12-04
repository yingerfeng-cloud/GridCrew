"""Closed-Task model source collection; private reads do not score or execute a case."""

import asyncio
from typing import Protocol
from uuid import UUID

from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService


def native_model_source_checksum(source: EvaluationCaseNativeSources) -> str:
    value = source.model_dump(mode="json")
    for run in value["runs"]:
        # Collection time can differ; immutable event times and all actual facts remain.
        run.pop("observed_at")
    return payload_checksum(value)


class EvaluationModelSourceReader(Protocol):
    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseModelSources: ...


class EvaluationCaseModelSourceService:
    def __init__(
        self, native: EvaluationCaseNativeSourceService, models: EvaluationModelSourceReader
    ) -> None:
        self._native, self._models = native, models

    async def read_case(
        self, subject: AuthorizationSubject, run_id: UUID, round_number: int, case_id: str
    ) -> EvaluationCaseModelSources:
        try:
            async with asyncio.timeout(60):
                native = await self._native.read_case(subject, run_id, round_number, case_id)
                if native.runs[-1].status in {"running", "continued_as_new"}:
                    raise InvalidMutation(
                        "Model scoring sources require a closed native Task chain"
                    )
                original = native_model_source_checksum(native)
                result = await self._models.read(subject, native)
                if (
                    result.run_id,
                    result.run_checksum,
                    result.round_number,
                    result.case_id,
                    result.task_id,
                    result.native_source_checksum,
                ) != (
                    native.run_id,
                    native.run_checksum,
                    native.round_number,
                    native.case_id,
                    native.task_id,
                    original,
                ):
                    raise InvalidMutation("Historical model source belongs to another native case")
                current = await self._native.read_case(subject, run_id, round_number, case_id)
                if native_model_source_checksum(current) != original:
                    raise InvalidMutation("Native sources changed during historical model reads")
                return result
        except TimeoutError:
            raise InvalidMutation("Historical model collection exceeded its time bound") from None
