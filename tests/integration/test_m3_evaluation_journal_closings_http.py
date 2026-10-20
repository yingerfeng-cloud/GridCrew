"""Actual controlled HTTP/SQLite, source IAM, M1 and closing producer.

Native SDK, employee/deployment, SQL/blob remain explicit ports; not real provider,
cohort, database or scoring acceptance.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSnapshot,
    AuthorizationSubject,
    ScopeType,
)
from gridcrew_application.evaluation_journals import EvaluationJournalOpeningService
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadInput
from gridcrew_contracts.evaluation_journal_closings import (
    EvaluationJournalClosingDocument,
    EvaluationJournalClosingSource,
)
from gridcrew_contracts.service_journals import JournalDiagnosticRequest
from gridcrew_domain.assembly import AssetScope
from gridcrew_persistence.models import ArtifactEvidenceLink, Evidence
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_tool_gateway.document_connector import ConnectorReadError, ReadOnlyDocumentGateway
from gridcrew_tool_gateway.evaluation_journal_closings import GatewayEvaluationJournalWindows
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
from gridcrew_tool_gateway.service_journals import JournalWindowObservation

from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture
from tests.fixtures.m3_evaluation_journals import bind_fixture_run_sources, opening_artifacts
from tests.fixtures.m3_service_journals import JournalCase

pytestmark = pytest.mark.integration


@asynccontextmanager
async def fixture(root: Path) -> AsyncIterator[tuple[ClosingFixture, JournalCase]]:
    f = ClosingFixture()
    s = AssetScopeContract(
        tenant_id=f.subject.tenant_id,
        organization_id=f.workspace.organization_id,
        workspace_id=f.workspace.id,
    )
    case = JournalCase(AssetScope(s.tenant_id, s.organization_id))
    case.allow(ScopeType.ORGANIZATION)
    f.documents = DocumentStore(root / "source", create=True)
    journals = JournalStore(f.documents, case.f.scope.to_payload())
    with running_server(f.documents, "fixture-only", journals=journals) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        bind_fixture_run_sources(f, (case.request.environment,), case.subject)
        f.allowed_principals = {f.subject.principal_id}
        f.artifacts, f.m1, f.archive_blobs = opening_artifacts(s, f.actual_authorization)
        admission = GatewayEvaluationJournalReader(case.gateway, case.f.service)
        f.writer._journals = EvaluationJournalOpeningService(admission, f.artifacts)
        receipt = await f.writer.create(f.subject, f.request_run, "actual-http-closing")
        f.identity = receipt.run_id
        f.attach(admission, GatewayEvaluationJournalWindows(case.gateway))
        yield f, case


async def test_actual_org_source_failure_is_retained_and_replay_never_resamples(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with fixture(tmp_path) as (f, case):
        with pytest.raises(ConnectorReadError):
            await ReadOnlyDocumentGateway(case.authority, case.credentials).read_document(
                f.subject,
                ConnectorDiagnosticReadRequest(
                    operation_key="unassigned.actual.failed",
                    connector=case.request.connector,
                    environment=case.request.environment,
                    input=DocumentReadInput(
                        document_key="missing", document_version=1, expected_checksum="a" * 64
                    ),
                ),
            )
        calls = 0
        original = case.gateway.read_window

        async def counted(
            subject: AuthorizationSubject, request: JournalDiagnosticRequest
        ) -> JournalWindowObservation:
            nonlocal calls
            calls += 1
            return await original(subject, request)

        monkeypatch.setattr(case.gateway, "read_window", counted)
        receipt = await f.closing.collect(f.subject, f.identity, "actual-http-window")
        record = await f.query_service._read(f.subject, f.identity)
        top = await f.closing._archives.read(
            f.subject, record.snapshot.scope, receipt.manifest, EvaluationJournalClosingDocument
        )
        source = await f.closing._archives.read(
            f.subject, record.snapshot.scope, top.sources[0], EvaluationJournalClosingSource
        )
        assert source.document_through == 1 and source.opening.source_scope.workspace_id is None
        page = await f.closing._read_page(
            f.subject, record, receipt.collection_id, 0, 0, source.pages[0]
        )
        assert page.page().document_entries[0].status == 404
        assert page.page().document_entries[0].request_key == "unassigned.actual.failed"
        again = await f.closing.collect(f.subject, f.identity, "actual-http-window")
        assert again == receipt and calls == 1
        assert len(f.documents.attempts()) == 1 and top.assessment == "not_scored"


async def test_actual_source_revocation_after_http_discards_closing_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with fixture(tmp_path) as (f, case):
        original = case.gateway.read_window

        async def revoke(
            subject: AuthorizationSubject, request: JournalDiagnosticRequest
        ) -> JournalWindowObservation:
            result = await original(subject, request)
            case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
            return result

        monkeypatch.setattr(case.gateway, "read_window", revoke)
        with pytest.raises(AuthorizationDenied):
            await f.closing.collect(f.subject, f.identity, "revoked-actual-source")
        assert not f.rows.get(ArtifactEvidenceLink) and not f.rows.get(Evidence)
        assert len(f.m1.uploads) > 1


async def test_default_worker_composes_real_native_gateway_m1_and_atomic_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from gridcrew_config import Environment, Settings
    from gridcrew_persistence.evaluation_journal_closings import SqlEvaluationJournalClosings
    from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
    from gridcrew_worker_agent.evaluation_journal_closings import evaluation_journal_closings
    from pydantic import SecretStr
    from sqlalchemy.ext.asyncio import create_async_engine
    from temporalio.client import Client

    monkeypatch.setattr(
        "gridcrew_worker_agent.evaluation_sources.S3ObjectStore", lambda _: SimpleNamespace()
    )
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://fixture:fixture@127.0.0.1:5432/fixture"),
        s3_access_key=SecretStr("test-access"),
        s3_secret_key=SecretStr("test-secret"),
    )
    engine = create_async_engine(settings.database_url.get_secret_value())
    result = evaluation_journal_closings(settings, engine, cast(Client, SimpleNamespace()))
    assert isinstance(result._store, SqlEvaluationJournalClosings)
    assert isinstance(result._native._native._native, TemporalEvaluationHistoryReader)
    assert isinstance(result._windows, GatewayEvaluationJournalWindows)
    from gridcrew_tool_gateway.evaluation_journal_fences import GatewayEvaluationJournalFences
    from gridcrew_tool_gateway.service_fences import ExclusiveSourceFenceGateway

    assert isinstance(result._fences, GatewayEvaluationJournalFences)
    assert isinstance(result._fences._gateway, ExclusiveSourceFenceGateway)
    await engine.dispose()
