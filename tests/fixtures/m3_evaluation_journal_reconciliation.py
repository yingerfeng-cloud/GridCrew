"""Actual M1/Run/query/IAM algorithms; SQL/native/environment/request inventories are ports."""

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from gridcrew_application import AuthorizationSubject
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_journal_reconciliation import (
    EvaluationJournalReconciliationService,
)
from gridcrew_application.evaluation_journal_sources import EvaluationJournalCapturedSourceService
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_journal_reconciliation import (
    EvaluationCaseJournalRequests,
    HistoricalJournalRequest,
)
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpeningDocument
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_persistence.evaluation_journal_sources import SqlEvaluationJournalSources
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture


class OriginalEnvironmentPort:
    def __init__(self, opening: EvaluationJournalOpeningDocument) -> None:
        self.opening = opening
        self.writing: list[bool] = []

    async def get_version(
        self,
        subject: AuthorizationSubject,
        reference: AssetVersionContract,
        *,
        writing: bool = False,
    ) -> Any:
        self.writing.append(writing)
        observation = next(
            o for o in self.opening.observations if reference in o.covered_environments
        )
        assert subject.tenant_id == reference.scope.tenant_id
        return SimpleNamespace(
            snapshot=SimpleNamespace(
                definition=SimpleNamespace(
                    connector=SimpleNamespace(reference=observation.request.connector),
                    target=SimpleNamespace(
                        scope=observation.page().scope,
                        endpoint_allowlist=("http://127.0.0.1:18888",),
                    ),
                )
            )
        )


class ClosedRequestPort:
    def __init__(self) -> None:
        self.requests: dict[UUID, tuple[HistoricalJournalRequest, ...]] = {}
        self.calls = 0
        self.after_read: Any = None
        self.unregistered = 0

    async def read(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseJournalRequests:
        self.calls += 1
        if self.after_read:
            self.after_read(self.calls, native)
        return EvaluationCaseJournalRequests(
            run_id=native.run_id,
            run_checksum=native.run_checksum,
            round_number=native.round_number,
            case_id=native.case_id,
            task_id=native.task_id,
            native_source_checksum=native_model_source_checksum(native),
            sql_source_checksum="a" * 64,
            content_source_checksum="b" * 64,
            requests=self.requests.get(native.task_id, ()),
            tool_registration_ids=(),
            unverified_registration_ids=(),
            unregistered_native_activities=self.unregistered,
        )


@dataclass
class ReconciliationFixture:
    f: ClosingFixture
    store: SqlEvaluationJournalSources
    sources: EvaluationJournalCapturedSourceService
    requests: ClosedRequestPort
    service: EvaluationJournalReconciliationService
    environments: OriginalEnvironmentPort

    @classmethod
    async def attach(cls, f: ClosingFixture) -> "ReconciliationFixture":
        record = await f.query_service._read(f.subject, f.identity)
        pin = record.snapshot.journal_opening
        assert pin is not None
        opening = await f.closing._archives.read(
            f.subject,
            record.snapshot.scope,
            JournalArchiveReference(
                artifact=pin.artifact,
                upload_evidence_id=pin.upload_evidence_id,
                uploaded_by=pin.captured_by,
                size_bytes=pin.size_bytes,
            ),
            EvaluationJournalOpeningDocument,
        )
        environments = OriginalEnvironmentPort(opening)
        store = SqlEvaluationJournalSources(
            cast(async_sessionmaker[AsyncSession], f),
            f.actual_authorization,
            cast(ConnectorEnvironmentService, environments),
        )
        sources = EvaluationJournalCapturedSourceService(
            f.query_service, f.boundaries, f.closing._archives, store
        )
        requests = ClosedRequestPort()
        service = EvaluationJournalReconciliationService(
            sources, f.boundaries._native, requests, f.actual_authorization
        )
        return cls(f, store, sources, requests, service, environments)
