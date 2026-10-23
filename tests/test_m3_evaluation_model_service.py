"""Actual historical model reader behind explicit native and SQL infrastructure ports."""

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.evaluation_model_sources import EvaluationCaseModelSourceService
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture


class NativeDouble:
    def __init__(self, source: EvaluationCaseNativeSources, mode: str) -> None:
        self.source, self.mode, self.reads = source, mode, 0

    async def read_case(
        self, subject: AuthorizationSubject, run: UUID, round_number: int, case: str
    ) -> EvaluationCaseNativeSources:
        self.reads += 1
        assert (run, round_number, case) == (
            self.source.run_id,
            self.source.round_number,
            self.source.case_id,
        )
        result = self.source
        if self.mode == "running":
            result = result.model_copy(
                update={
                    "runs": (
                        result.runs[0].model_copy(update={"status": "running", "closed_at": None}),
                    )
                }
            )
        elif self.reads == 2:
            update: dict[str, object] = {"observed_at": datetime.now(UTC) + timedelta(seconds=1)}
            if self.mode == "changed":
                update["history_checksum"] = "b" * 64
            result = result.model_copy(update={"runs": (result.runs[0].model_copy(update=update),)})
        return result


@pytest.mark.parametrize("mode", ["same", "changed", "running"])
async def test_closed_case_checks_current_native_source_before_and_after_model_io(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    native = NativeDouble(f.native, mode)
    service = EvaluationCaseModelSourceService(
        cast(EvaluationCaseNativeSourceService, native), f.reader
    )
    if mode == "same":
        result = await service.read_case(f.collector, f.native.run_id, 1, f.native.case_id)
        assert result.assessment == "not_scored" and native.reads == 2
    else:
        before = f.blobs.reads
        with pytest.raises(InvalidMutation):
            await service.read_case(f.collector, f.native.run_id, 1, f.native.case_id)
        if mode == "running":
            assert before == f.blobs.reads and not f.queries


async def test_another_case_model_reader_result_cannot_be_returned_under_original_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    native = NativeDouble(f.native, "same")
    original = f.reader.read

    async def read(
        subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseModelSources:
        return (await original(subject, source)).model_copy(update={"run_id": uuid4()})

    monkeypatch.setattr(f.reader, "read", read)
    service = EvaluationCaseModelSourceService(
        cast(EvaluationCaseNativeSourceService, native), f.reader
    )
    with pytest.raises(InvalidMutation, match="another"):
        await service.read_case(f.collector, f.native.run_id, 1, f.native.case_id)


def test_worker_composes_actual_historical_readers_without_live_gateway_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application.tasks import TaskService
    from gridcrew_model_gateway.http_transport import encode_chat_payload
    from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
    from gridcrew_persistence.evaluation_approval_authorizations import (
        SqlEvaluationApprovalAuthorizations,
    )
    from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
    from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
    from gridcrew_worker_agent import evaluation_sources
    from sqlalchemy.ext.asyncio import AsyncEngine
    from temporalio.client import Client

    from scripts.generate_openapi import generated_settings

    def blobs(_: object) -> object:
        return object()

    monkeypatch.setattr(evaluation_sources, "S3ObjectStore", blobs)
    service = evaluation_sources.evaluation_model_sources(
        generated_settings(), cast(AsyncEngine, None), cast(Client, None)
    )
    assert isinstance(service._models, SqlEvaluationModelSources)
    assert isinstance(service._models._tasks, TaskService)
    assert isinstance(service._native._native, TemporalEvaluationHistoryReader)
    assert service._models._normalize is normalize_transport_receipt
    assert service._models._encode is encode_chat_payload
    approval_reader = service._native._approval_authorizations
    assert isinstance(approval_reader, SqlEvaluationApprovalAuthorizations)
    assert approval_reader._authorization is service._models._authorization
    assert approval_reader._tasks is service._models._tasks
    assert approval_reader._artifacts is service._models._artifacts
    assert approval_reader._blobs is service._models._blobs
