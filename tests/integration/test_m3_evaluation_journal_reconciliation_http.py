"""Actual HTTP/journal bytes and historical algorithms; SQL/SDK/blob/employee remain ports."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from gridcrew_application import AuthorizationDenied, policy_checksum
from gridcrew_application.evaluation_journal_reconciliation import _receipt_match
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.service_journals import JournalPageInput, ServiceJournalPage
from gridcrew_persistence.evaluation_journal_requests import SqlEvaluationJournalRequests
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_testing.m3_publications import PublicationStore

from tests.fixtures.m3_evaluation_journal_reconciliation import ReconciliationFixture
from tests.fixtures.m3_evaluation_publication_contents import EvaluationPublicationFixture
from tests.integration.test_m3_evaluation_journal_closings_http import fixture
from tests.integration.test_m3_publication_protocol import OwnedService

pytestmark = pytest.mark.integration


async def test_real_publication_sends_match_the_independent_original_service_receipts(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from gridcrew_tool_gateway import document_publications as gateway

    real_http = gateway._http

    class RecordingHTTP:
        fail_after_write = False

        def __init__(self) -> None:
            self.phases: list[str] = []

        async def __call__(
            self, permit: Any, credential: str, method: str, path: str, **kwargs: Any
        ) -> Any:
            self.phases.append(
                "preview" if path.endswith("/preview") else "lookup" if method == "GET" else "write"
            )
            return await real_http(permit, credential, method, path, **kwargs)

    documents = DocumentStore(tmp_path / "actual-service", create=True)
    with running_server(
        documents, "fixture-only", publications=PublicationStore(documents)
    ) as server:
        transport = RecordingHTTP()
        owned = OwnedService(documents, server)
        x = await EvaluationPublicationFixture.create(
            monkeypatch, tmp_path, transport=transport, origin=owned.origin
        )
        journals = JournalStore(
            documents, x.f.request.decision.inputs.context.scope.model_dump(mode="json")
        )
        observed = ServiceJournalPage.model_validate(
            journals.snapshot(
                assembly_bytes(
                    JournalPageInput(request_key="actual.reconcile.original").model_dump(
                        mode="json"
                    )
                )
            )
        )
        before = tuple(transport.phases)
        requests = await SqlEvaluationJournalRequests(x.reader).read(x.subject, x.native)
        assert before == tuple(transport.phases) == ("preview", "lookup", "write")
        assert len(observed.publication_entries) == len(requests.requests) == 3
        assert [
            _receipt_match(x.native.task_id, request, entry)
            for request, entry in zip(requests.requests, observed.publication_entries, strict=True)
        ] == ["exact_receipt_match", "response_status_match", "exact_receipt_match"]
        assert owned.counts() == (1, 1) and requests.assessment == "not_scored"


async def test_actual_archived_http_source_is_read_with_current_whole_scope_permission(
    tmp_path: Path,
) -> None:
    async with fixture(tmp_path) as (f, case):
        f.documents.read("unknown.original.failed", "missing", 1)
        receipt = await f.closing.collect(f.subject, f.identity, "historical-http-read")
        x = await ReconciliationFixture.attach(f)
        # Replace only the environment metadata port with the actual enrolled
        # Registry/environment service. Historical reads perform no HTTP or secret load.
        x.store._environments = case.f.service
        f.denied_actions.add("connector:test")
        grant = case.f.snapshot.grants[0]
        actions = tuple(a for a in grant.actions if a != "connector:test")
        grant = replace(
            grant,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        )
        case.f.snapshot = replace(case.f.snapshot, grants=(grant,))
        before = case.credentials.calls, len(f.documents.attempts())
        result = await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
        assert len(result.entries) == 1 and result.entries[0].verification == "unattributed"
        assert before == (case.credentials.calls, len(f.documents.attempts()))
        assert result.zero_effects_verification == "not_established"


async def test_owner_only_source_access_cannot_export_a_whole_organization_journal(
    tmp_path: Path,
) -> None:
    async with fixture(tmp_path) as (f, case):
        x = await ReconciliationFixture.attach(f)
        x.store._environments = case.f.service
        x.store._authorization = case.f.service._authorization
        grant = case.f.snapshot.grants[0]
        conditions = {"resource_owner": "actor"}
        grant = replace(
            grant,
            conditions=conditions,
            checksum=policy_checksum(effect="allow", actions=grant.actions, conditions=conditions),
        )
        case.f.snapshot = replace(case.f.snapshot, grants=(grant,))
        # Its owner may read the enrolled version, but complete unrelated journal
        # entries need a separate whole-scope decision with no inferred owner.
        await case.f.service.get_version(f.subject, case.request.environment)
        with pytest.raises(AuthorizationDenied):
            await x.store.authorize_sources(f.subject, x.environments.opening)


async def test_default_worker_factory_uses_only_historical_read_adapters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_config import Environment, Settings
    from gridcrew_persistence.evaluation_journal_sources import SqlEvaluationJournalSources
    from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
    from gridcrew_worker_agent.evaluation_journal_reconciliation import (
        evaluation_journal_reconciliation,
    )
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
    service = evaluation_journal_reconciliation(settings, engine, cast(Client, SimpleNamespace()))
    assert isinstance(service._requests, SqlEvaluationJournalRequests)
    assert isinstance(service._captured._store, SqlEvaluationJournalSources)
    assert isinstance(service._native._native, TemporalEvaluationHistoryReader)
    await engine.dispose()
