"""Actual private target file and authenticated HTTP through the Dispatcher factory.

Registry/IAM/environment algorithms use explicit memory stores. This is not a
PostgreSQL, OIDC, model, full Worker deployment or evaluation acceptance test.
"""

import json
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSnapshot
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_dispatcher import factory
from gridcrew_persistence.evaluation_task_start import SqlEvaluationTaskStartQualification
from gridcrew_persistence.formal_task_start import SqlAssembledTaskStartQualification
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_tool_gateway.document_connector import ConnectorReadError
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
from sqlalchemy.ext.asyncio import create_async_engine

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_service_journals import JournalCase

pytestmark = pytest.mark.integration


async def test_default_dispatcher_can_read_authenticated_source_without_business_requests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    documents = DocumentStore(tmp_path / "source", create=True)
    case = JournalCase()
    journals = JournalStore(documents, case.f.scope.to_payload())
    monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "fixture-only")
    engine = create_async_engine("postgresql+asyncpg://fixture:fixture@127.0.0.1:1/fixture")
    try:
        with running_server(documents, "fixture-only", journals=journals) as server:
            await case.bind(f"http://127.0.0.1:{server.server_port}")
            path = tmp_path / "targets.json"
            path.write_text(json.dumps({"targets": [case.target.payload()]}))
            path.chmod(0o600)

            def environments(
                *args: object,
            ) -> ConnectorEnvironmentService:
                catalog = cast(ConnectorTargetCatalog, args[3])
                assert catalog.get(case.f.scope, case.target.target_key) == case.target
                case.f.service._targets = catalog
                return case.f.service

            # Actual application services over named fixture data stores; Gateway,
            # target loading and credential resolution retain production code.
            monkeypatch.setattr(factory, "RegistryService", lambda *args: case.f.registry)
            monkeypatch.setattr(factory, "ConnectorEnvironmentService", environments)
            settings = generated_settings().model_copy(
                update={"connector_target_manifest_path": path}
            )
            gate = factory.task_start_qualification(settings, engine, case.f.service._authorization)
            assert isinstance(gate, SqlAssembledTaskStartQualification)
            assert isinstance(gate.evaluation, SqlEvaluationTaskStartQualification)
            reader = gate.evaluation._journal_admission
            assert isinstance(reader, GatewayEvaluationJournalReader)
            observed = await reader._gateway.read_window(case.subject, case.request)
            assert len(observed.pages) == 1 and observed.pages[0].page.complete
            assert observed.pages[0].page.instance_id == UUID(journals._identity)
            assert not documents.attempts()
            writes = case.f.rows.writes
            monkeypatch.delenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN")
            with pytest.raises(ConnectorReadError, match=r"^credential_unavailable$"):
                await reader._gateway.read_window(case.subject, case.request)
            assert not documents.attempts() and case.f.rows.writes == writes
            monkeypatch.setenv("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN", "fixture-only")
            case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
            with pytest.raises(AuthorizationDenied):
                await reader._gateway.read_window(case.subject, case.request)
            assert not documents.attempts() and case.f.rows.writes == writes
    finally:
        await engine.dispose()
