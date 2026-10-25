"""Actual controlled journal HTTP -> M1 service archive -> fixed original readback.

Registry/environment/IAM algorithms are actual; SQL/blob/M1 IAM are explicit memory
ports. These are not PostgreSQL, provider runs, lifecycle or formal scoring proofs.
"""

from dataclasses import asdict
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
)
from gridcrew_application.evaluation_journals import EvaluationJournalOpeningService
from gridcrew_contracts.connector_environments import CreateConnectorEnvironmentRequest
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadInput
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpeningDocument
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_DISPATCH_KIND,
    EvaluationWorkflowReference,
    evaluation_command_id,
    evaluation_dispatch_id,
)
from gridcrew_contracts.service_journals import JournalDiagnosticRequest, JournalPageInput
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    Evidence,
    Task,
    TemporalDispatchRecord,
)
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_tool_gateway.document_connector import ReadOnlyDocumentGateway
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
from gridcrew_tool_gateway.service_journals import JournalHttpObservation

from tests.fixtures.m3_evaluation_journals import bind_fixture_run_sources, opening_artifacts
from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture
from tests.fixtures.m3_service_journals import JournalCase

pytestmark = pytest.mark.integration


async def test_real_opening_stays_fixed_after_business_read_without_another_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f = EvaluationRunSqlFixture()
    source = await f.authority.prepare(f.subject, f.request_run)
    snapshot = f.writer._snapshot(uuid4(), source)
    s = snapshot.scope
    case = JournalCase(AssetScope(s.tenant_id, s.organization_id, s.workspace_id))
    documents = DocumentStore(tmp_path / "source", create=True)
    documents.import_preparation(Path("tests/fixtures/m3_parallel/synthetic_dataset.json"))
    journals = JournalStore(documents, s.model_dump(mode="json"))
    calls = 0
    with running_server(documents, "fixture-only", journals=journals) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        original = case.gateway.read_page

        async def counted(
            subject: AuthorizationSubject, request: JournalDiagnosticRequest
        ) -> JournalHttpObservation:
            nonlocal calls
            calls += 1
            return await original(subject, request)

        monkeypatch.setattr(case.gateway, "read_page", counted)
        reader = GatewayEvaluationJournalReader(case.gateway, case.f.service)
        artifacts, store, blobs = opening_artifacts(s, cast(AuthorizationService, f))
        service = EvaluationJournalOpeningService(reader, artifacts)
        envs = (case.request.environment,)
        opening = await service.capture(case.subject, snapshot, envs)
        bound = snapshot.model_copy(update={"journal_opening": opening})
        assert opening.anchors[0].document_sequence == 0 and calls == 1
        version = store.versions[opening.artifact.artifact_id, opening.artifact.artifact_version]
        raw = blobs.data[version.object_key][0]
        archived = EvaluationJournalOpeningDocument.model_validate_json(raw)
        assert archived.observations[0].page().instance_id == opening.anchors[0].instance_id
        with documents.connect() as connection:
            checksum = connection.execute(
                "SELECT checksum FROM documents WHERE document_key='source.alpha' AND version=1"
            ).fetchone()[0]
        output = await ReadOnlyDocumentGateway(case.authority, case.credentials).read_document(
            case.subject,
            ConnectorDiagnosticReadRequest(
                operation_key="after.opening.actual.read",
                connector=case.request.connector,
                environment=case.request.environment,
                input=DocumentReadInput(
                    document_key="source.alpha", document_version=1, expected_checksum=checksum
                ),
            ),
        )
        await service.verify(case.subject, bound, envs)
        await reader.require_start(case.subject, bound, envs)
        assert calls == 1 and len(store.uploads) == 1
        closing = await case.gateway.read_window(
            case.subject,
            case.request.model_copy(
                update={
                    "input": JournalPageInput(
                        request_key="after.opening.actual.window",
                        expected_instance_id=opening.anchors[0].instance_id,
                        after_document_sequence=opening.anchors[0].document_sequence,
                        after_publication_sequence=opening.anchors[0].publication_sequence,
                    ),
                }
            ),
        )
        entry = closing.pages[0].page.document_entries[0]
        assert closing.pages[-1].page.complete and entry.receipt_id == output.receipt_id
        assert len(documents.attempts()) == 1 and calls == 2
        assert archived.observations[0].page().document_end_sequence == 0
        assert b"fixture-only" not in raw and b"127.0.0.1" not in raw


async def test_actual_same_service_aliases_have_one_opening_and_revocation_blocks_start(
    tmp_path: Path,
) -> None:
    f = EvaluationRunSqlFixture()
    source = await f.authority.prepare(f.subject, f.request_run)
    snapshot = f.writer._snapshot(uuid4(), source)
    s = snapshot.scope
    case = JournalCase(AssetScope(s.tenant_id, s.organization_id, s.workspace_id))
    documents = DocumentStore(tmp_path / "source", create=True)
    journals = JournalStore(documents, s.model_dump(mode="json"))
    with running_server(documents, "fixture-only", journals=journals) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        body = case.f.body()
        body["target_key"] = case.target.target_key
        body["metadata"]["business_key"] = "journal.source.alias"
        alias = await case.f.service.create_environment(
            case.subject,
            CreateConnectorEnvironmentRequest.model_validate(body),
            idempotency_key="journal.alias",
        )
        envs = (case.request.environment, alias.reference)
        reader = GatewayEvaluationJournalReader(case.gateway, case.f.service)
        artifacts, _store, _blobs = opening_artifacts(s, cast(AuthorizationService, f))
        service = EvaluationJournalOpeningService(reader, artifacts)
        opening = await service.capture(case.subject, snapshot, envs)
        assert len(opening.anchors) == 1 and set(opening.anchors[0].covered_environments) == set(
            envs
        )
        bound = snapshot.model_copy(update={"journal_opening": opening})
        await reader.require_start(case.subject, bound, envs)
        case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
        with pytest.raises(AuthorizationDenied):
            await reader.require_start(case.subject, bound, envs)
        assert not documents.attempts()


async def test_org_wide_source_requires_actual_whole_source_permission_before_archive(
    tmp_path: Path,
) -> None:
    f = EvaluationRunSqlFixture()
    source = await f.authority.prepare(f.subject, f.request_run)
    snapshot = f.writer._snapshot(uuid4(), source)
    s = snapshot.scope
    case = JournalCase(AssetScope(s.tenant_id, s.organization_id, s.workspace_id))
    documents = DocumentStore(tmp_path / "source", create=True)
    journals = JournalStore(documents, {**s.model_dump(mode="json"), "workspace_id": None})
    with running_server(documents, "fixture-only", journals=journals) as server:
        await case.bind(
            f"http://127.0.0.1:{server.server_port}",
            target_scope=AssetScope(s.tenant_id, s.organization_id),
        )
        reader = GatewayEvaluationJournalReader(case.gateway, case.f.service)
        artifacts, store, _blobs = opening_artifacts(s, cast(AuthorizationService, f))
        service = EvaluationJournalOpeningService(reader, artifacts)
        with pytest.raises(AuthorizationDenied):
            await service.capture(case.subject, snapshot, (case.request.environment,))
        assert not store.artifacts and not documents.attempts()
        from gridcrew_application import ScopeType

        case.allow(ScopeType.ORGANIZATION)
        opening = await service.capture(case.subject, snapshot, (case.request.environment,))
        assert opening.anchors[0].source_scope.workspace_id is None


async def test_actual_http_archive_precedes_all_180_task_intents_and_replay_keeps_original(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = EvaluationRunSqlFixture()
    s = f.history.receipt.snapshot.scope.model_copy(update={"workspace_id": f.workspace.id})
    case = JournalCase(AssetScope(s.tenant_id, s.organization_id))
    from gridcrew_application import ScopeType

    case.allow(ScopeType.ORGANIZATION)
    documents = DocumentStore(tmp_path / "source", create=True)
    journals = JournalStore(documents, case.f.scope.to_payload())
    with running_server(documents, "fixture-only", journals=journals) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        bind_fixture_run_sources(f, (case.request.environment,), case.subject)
        artifacts, m1, _blobs = opening_artifacts(s, cast(AuthorizationService, f))
        reader = GatewayEvaluationJournalReader(case.gateway, case.f.service)
        f.writer._journals = EvaluationJournalOpeningService(reader, artifacts)
        prior_get = f.get

        async def get(cls: type[Any], key: Any, *, populate_existing: bool = False) -> Any:
            # SQL read boundary projects only actual M1 service-produced records.
            if cls is Artifact and key in m1.artifacts:
                a = m1.artifacts[key]
                return Artifact(
                    id=a.id, tenant_id=a.tenant_id, workspace_id=a.workspace_id, status=a.status
                )
            if cls is ArtifactVersion and (key[1], key[2]) in m1.versions:
                return ArtifactVersion(tenant_id=key[0], **asdict(m1.versions[key[1], key[2]]))
            if cls is Evidence and key in m1.evidence:
                return Evidence(**asdict(m1.evidence[key]))
            return await prior_get(cls, key, populate_existing=populate_existing)

        monkeypatch.setattr(f, "get", get)
        reads = 0
        original = case.gateway.read_page

        async def before_dispatch(
            subject: AuthorizationSubject, request: JournalDiagnosticRequest
        ) -> JournalHttpObservation:
            nonlocal reads
            reads += 1
            assert not f.rows.get(Task) and not f.rows.get(TemporalDispatchRecord)
            return await original(subject, request)

        monkeypatch.setattr(case.gateway, "read_page", before_dispatch)
        receipt = await f.writer.create(f.subject, f.request_run, "actual-http-opening")
        snapshot = EvaluationRunSnapshot.model_validate(f.rows[EvaluationRun][0].snapshot)
        assert snapshot.journal_opening is not None
        assert len(receipt.tasks) == len(f.rows[Task]) == 180
        dispatches = f.rows[TemporalDispatchRecord]
        task_starts = [d for d in dispatches if d.kind == "start"]
        parents = [d for d in dispatches if d.kind == EVALUATION_DISPATCH_KIND]
        assert len(dispatches) == 181 and len(task_starts) == 180 and len(parents) == 1
        assert {d.target_id for d in task_starts} == {t.id for t in f.rows[Task]}
        assert all(str(d.target_id) == d.payload["task_id"] for d in task_starts)
        parent = parents[0]
        assert (
            parent.id,
            parent.target_id,
            parent.tenant_id,
            parent.command_id,
            parent.status,
        ) == (
            evaluation_dispatch_id(snapshot.run_id),
            snapshot.run_id,
            s.tenant_id,
            evaluation_command_id(snapshot.run_id),
            "pending",
        )
        assert parent.payload_hash == payload_checksum(parent.payload)
        assert EvaluationWorkflowReference.model_validate(parent.payload["reference"]) == (
            EvaluationWorkflowReference(
                tenant_id=s.tenant_id,
                run_id=snapshot.run_id,
                run_checksum=receipt.checksum,
                command_id=evaluation_command_id(snapshot.run_id),
            )
        )
        again = await f.writer.create(f.subject, f.request_run, "actual-http-opening")
        assert receipt == again and reads == 1 and len(m1.uploads) == 1
        assert len(f.rows[Task]) == 180 and len(f.rows[TemporalDispatchRecord]) == 181
        await reader.require_start(f.subject, snapshot, (case.request.environment,))
        assert reads == 1 and not documents.attempts()
