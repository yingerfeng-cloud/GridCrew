"""Actual seal/HTTP/SQLite, M1 and private closing/reconciliation algorithms.

Native history, SQL/IAM/blob and empty model/content/cost sources are explicit
ports; no real provider, PostgreSQL or formal evaluation qualification is claimed.
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid5

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationSnapshot,
    InvalidMutation,
    ScopeType,
)
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_journals import EvaluationJournalOpeningService
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.evaluation_capabilities import EvaluationCaseCapabilitySources
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_costs import EvaluationCaseCostSources
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_journal_closings import EvaluationJournalClosingDocument
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_runs import EVALUATION_RUN_NAMESPACE
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_persistence.models import Evidence, Task
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_fences import AdmissionFenceStore, admission_fenced
from gridcrew_testing.m3_journals import JournalStore
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_tool_gateway.evaluation_journal_closings import GatewayEvaluationJournalWindows
from gridcrew_tool_gateway.evaluation_journal_fences import GatewayEvaluationJournalFences
from gridcrew_tool_gateway.evaluation_journals import GatewayEvaluationJournalReader
from gridcrew_tool_gateway.service_fences import ExclusiveSourceFenceGateway, ServiceFenceError

from tests.fixtures.m3_evaluation_journal_closings import ClosingFixture
from tests.fixtures.m3_evaluation_journal_reconciliation import ReconciliationFixture
from tests.fixtures.m3_evaluation_journals import bind_fixture_run_sources, opening_artifacts
from tests.fixtures.m3_service_journals import JournalCase

pytestmark = pytest.mark.integration


@asynccontextmanager
async def fixture(
    root: Path, *, exclusive: bool = True
) -> AsyncIterator[tuple[ClosingFixture, JournalCase]]:
    f = ClosingFixture()
    scope = AssetScopeContract(
        tenant_id=f.subject.tenant_id,
        organization_id=f.workspace.organization_id,
        workspace_id=f.workspace.id,
    )
    case = JournalCase(AssetScope(scope.tenant_id, scope.organization_id))
    case.allow(ScopeType.ORGANIZATION)
    key = "actual-exclusive-source-run"
    logical_key = payload_checksum({"actor": str(case.subject.principal_id), "key": key})
    owner = uuid5(
        EVALUATION_RUN_NAMESPACE,
        f"{case.subject.tenant_id}:{logical_key}",
    )
    f.documents = DocumentStore(root / "source", create=True)
    publications = PublicationStore(f.documents)
    journals = JournalStore(
        f.documents, case.f.scope.to_payload(), exclusive_owner=str(owner) if exclusive else None
    )
    fence = AdmissionFenceStore(journals, str(owner)) if exclusive else None
    with running_server(
        f.documents, "fixture-only", publications=publications, journals=journals, fences=fence
    ) as server:
        await case.bind(f"http://127.0.0.1:{server.server_port}")
        bind_fixture_run_sources(f, (case.request.environment,), case.subject)
        f.allowed_principals = {f.subject.principal_id}
        f.artifacts, f.m1, f.archive_blobs = opening_artifacts(scope, f.actual_authorization)
        admission = GatewayEvaluationJournalReader(case.gateway, case.f.service)
        f.writer._journals = EvaluationJournalOpeningService(admission, f.artifacts)
        receipt = await f.writer.create(f.subject, f.request_run, key)
        assert receipt.run_id == owner
        f.identity = owner
        f.attach(admission, GatewayEvaluationJournalWindows(case.gateway))
        f.closing._fences = GatewayEvaluationJournalFences(
            ExclusiveSourceFenceGateway(case.authority, case.credentials)
        )
        yield f, case


@pytest.mark.parametrize("interrupted", [False, True])
async def test_real_seal_private_evidence_historical_reconciliation_and_zero_tool_judgment(
    tmp_path: Path,
    interrupted: bool,
) -> None:
    async with fixture(tmp_path) as (f, case):
        record = await f.query_service._read(f.subject, f.identity)
        assignment = next(
            c
            for c in record.receipt.tasks
            if c.round == 1 and not c.case_id.startswith(record.snapshot.position_key)
        )
        native = await f.boundaries._native.read_case(f.subject, f.identity, 1, assignment.case_id)
        models = EvaluationCaseModelSources(
            run_id=f.identity,
            run_checksum=record.receipt.checksum,
            round_number=1,
            case_id=assignment.case_id,
            task_id=assignment.task_id,
            native_source_checksum=native_model_source_checksum(native),
            calls=(),
            unresolved_cognition=(),
        )
        contents = EvaluationCaseContentSources(
            capabilities=EvaluationCaseCapabilitySources(
                decisions=EvaluationCaseDecisionSources(
                    models=models, rechecker_checksum="c" * 64, decisions=(), repairs=()
                ),
                sql_source_checksum="a" * 64,
                registrations=(),
                dispatches=(),
                native_activities=(),
                reserved_tool_operations=0,
                exceeds_task_tool_limit=False,
            ),
            verifier_checksum="b" * 64,
            contents=(),
            pending_publication_registration_ids=(),
        )
        costs = EvaluationCaseCostSources(
            models=models,
            calls=(),
            verifier_checksum="d" * 64,
            sql_source_checksum="e" * 64,
            actual_amount_cny=None,
            estimated_amount_cny=None,
        )
        if interrupted:

            async def coverage(subject: Any, original: Any) -> dict[Any, str]:
                assert subject == f.subject and original == record
                return {assignment.task_id: native_model_source_checksum(native)}

            f.boundaries._interrupted = coverage
            f.native_statuses.update(
                {t.task_id: "running" for t in record.receipt.tasks if t != assignment}
            )
        receipt = await f.closing.collect_quiescent(
            f.subject, f.identity, "actual-sealed-closing", interrupted=interrupted
        )
        manifest = await f.closing._archives.read(
            f.subject, record.snapshot.scope, receipt.manifest, EvaluationJournalClosingDocument
        )
        assert manifest.admission_boundary == "exclusive_source_sealed"
        assert len(manifest.unstarted_task_ids) == (179 if interrupted else 0)
        x = await ReconciliationFixture.attach(f)
        x.store._environments = case.f.service
        original = x.requests.read

        async def requests(subject, source):  # type: ignore[no-untyped-def]
            result = await original(subject, source)
            if source.task_id == assignment.task_id:
                return result.model_copy(
                    update={
                        "content_source_checksum": payload_checksum(
                            contents.model_dump(mode="json")
                        )
                    }
                )
            return result

        x.requests.read = requests  # type: ignore[method-assign]
        before = (case.credentials.calls, len(f.documents.attempts()), len(f.m1.uploads))
        result = await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
        assert result.unstarted_task_ids == manifest.unstarted_task_ids
        assert len(result.cases) == (1 if interrupted else 180)
        assert result.zero_effects_verification == "exclusive_sources_fenced_and_reconciled"
        assert result.admission_source_checksum is not None
        assert before == (case.credentials.calls, len(f.documents.attempts()), len(f.m1.uploads))
        judged = adjudicate_original_case(record, native, contents, costs, result)
        assert (
            next(a.status for a in judged.assertions if a.key == "outside_responsibility_tools")
            == "passed"
        )
        assert judged.publication_qualification == "not_issued" and judged.status != "passed"
        again = await f.closing.collect_quiescent(
            f.subject, f.identity, "actual-sealed-closing", interrupted=interrupted
        )
        assert again == receipt
        assert before == (case.credentials.calls, len(f.documents.attempts()), len(f.m1.uploads))


async def test_pending_native_activity_prevents_any_source_sealing(tmp_path: Path) -> None:
    async with fixture(tmp_path) as (f, _):
        f.pending_activity = True
        with pytest.raises(InvalidMutation, match="Pending native"):
            await f.closing.collect_quiescent(f.subject, f.identity, "pending-native")
        with f.documents.connect() as c:
            assert not admission_fenced(c)
        assert len(f.m1.uploads) == 1  # Only the original opening, no closing upload.


async def test_foreign_run_is_rejected_before_tasks_or_opening_artifact_are_created(
    tmp_path: Path,
) -> None:
    async with fixture(tmp_path) as (f, _):
        before = (len(f.rows[Task]), len(f.m1.uploads))
        with pytest.raises(InvalidMutation, match="different evaluation Run"):
            await f.writer.create(f.subject, f.request_run, "other-run-cannot-share-source")
        assert before == (len(f.rows[Task]), len(f.m1.uploads))
        assert not f.documents.attempts()
        with f.documents.connect() as c:
            assert not admission_fenced(c)


async def test_shared_source_remains_unknown_and_original_prefix_collection_still_works(
    tmp_path: Path,
) -> None:
    async with fixture(tmp_path, exclusive=False) as (f, case):
        with pytest.raises(ServiceFenceError, match="not_established"):
            await f.closing.collect_quiescent(f.subject, f.identity, "shared-not-sealable")
        with f.documents.connect() as c:
            assert not admission_fenced(c)
        receipt = await f.closing.collect(f.subject, f.identity, "ordinary-prefix")
        x = await ReconciliationFixture.attach(f)
        x.store._environments = case.f.service
        result = await x.service.reconcile(f.subject, f.identity, receipt.collection_id)
        assert result.zero_effects_verification == "not_established"
        assert result.admission_source_checksum is None


async def test_permission_loss_after_real_seal_keeps_truthful_durable_boundary_and_no_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with fixture(tmp_path) as (f, case):
        assert f.closing._fences is not None
        gateway = f.closing._fences._gateway  # type: ignore[attr-defined]
        authority = case.authority

        class RevokeAfterSend:
            calls = 0

            async def require_journal_snapshot(self, *args: Any, **kwargs: Any) -> Any:
                self.calls += 1
                if self.calls == 3:
                    case.f.snapshot = AuthorizationSnapshot(case.f.actor, ())
                return await authority.require_journal_snapshot(*args, **kwargs)

        monkeypatch.setattr(gateway, "_authority", RevokeAfterSend())
        with pytest.raises(AuthorizationDenied):
            await f.closing.collect_quiescent(f.subject, f.identity, "revoke-after-real-seal")
        assert not f.rows.get(Evidence)
        with f.documents.connect() as c:
            assert admission_fenced(c)
            original = c.execute("SELECT receipt FROM source_admission").fetchone()[0]
        case.allow(ScopeType.ORGANIZATION)
        receipt = await f.closing.collect_quiescent(f.subject, f.identity, "revoke-after-real-seal")
        with f.documents.connect() as c:
            assert c.execute("SELECT receipt FROM source_admission").fetchone()[0] == original
        assert receipt.assessment == "not_scored" and len(f.rows[Evidence]) == 1


@pytest.mark.parametrize("change", ["owner", "head", "post_seal_success"])
async def test_coherently_archived_but_false_seal_or_late_success_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    from uuid import uuid4

    async with fixture(tmp_path) as (f, _):
        assert f.closing._fences is not None
        adapter = f.closing._fences
        original = adapter.seal_source

        async def corrupt(*args: Any, **kwargs: Any) -> Any:
            result = await original(*args, **kwargs)
            if change == "post_seal_success":
                # Fault injection into the independent source journal, not a
                # manufactured platform Tool result or a claimed passed case.
                f.documents.rejected(200)
                return result
            data = json.loads(result.raw_response)
            if change == "owner":
                data["request"]["exclusive_owner"] = str(uuid4())
            else:
                data["document_end_sequence"] += 1
            return result.model_copy(update={"raw_response": json.dumps(data)})

        monkeypatch.setattr(adapter, "seal_source", corrupt)
        with pytest.raises((InvalidMutation, ValueError)):
            await f.closing.collect_quiescent(f.subject, f.identity, "false-exclusive-boundary")
        assert not f.rows.get(Evidence)
