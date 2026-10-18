"""Actual Gateway HTTP plus plan/Registry/environment/M1/approval preparation code.

SQL, identity records, model source, native proof and object storage are explicit
ports. No real model, PostgreSQL, human decision or publication write is claimed.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_contracts.task_agent_approval import TaskAgentApprovalDocument
from gridcrew_contracts.task_publication_previews import PREVIEW_EVIDENCE_KIND
from gridcrew_persistence.models import ArtifactEvidenceLink
from gridcrew_testing.m3_documents import DocumentStore, running_server
from gridcrew_testing.m3_publications import PublicationStore

from tests.fixtures.m3_publication_previews import PreviewFixture
from tests.integration.test_m3_publication_protocol import OwnedService

pytestmark = pytest.mark.integration


@pytest.fixture
def service(tmp_path: Path) -> Iterator[OwnedService]:
    store = DocumentStore(tmp_path / "actual-preview-service", create=True)
    with running_server(store, "fixture-only", publications=PublicationStore(store)) as server:
        yield OwnedService(store, server)


async def test_real_preview_is_uploaded_then_consumed_by_original_approval_preparer_without_writes(
    monkeypatch: pytest.MonkeyPatch,
    service: OwnedService,
) -> None:
    f = await PreviewFixture.create(monkeypatch, service.origin)
    reference = await f.executor.execute(f.request)
    assert [r["phase"] for r in service.journal()] == ["preview"]
    assert service.counts() == (0, 0)
    assert f.target.scope.workspace_id is None
    private = f.base.evidence[reference.evidence_id]
    assert private.source_kind == PREVIEW_EVIDENCE_KIND
    assert private.workspace_id == f.base.task.workspace_id
    prepared = await f.approvals.prepare(f.base.request)
    document = TaskAgentApprovalDocument.model_validate(
        f.base.subject_operations[prepared.operation_id].external_receipt
    )
    assert document.subject.steps[1].preview == reference
    assert len(f.metadata.uploads) == len(f.database.rows[ArtifactEvidenceLink]) == 3
    # A fresh executor over the same durable ports reads the captured bytes;
    # it cannot use an Activity retry or a projection gap to send another GET.
    assert (
        await type(f.executor)(f.store, f.evidence, f.credentials).execute(f.request) == reference
    )
    assert len(service.journal()) == f.credential_calls == 1
    assert service.counts() == (0, 0)


async def test_real_transport_never_runs_after_credential_time_revocation(
    monkeypatch: pytest.MonkeyPatch,
    service: OwnedService,
) -> None:
    f = await PreviewFixture.create(monkeypatch, service.origin)
    f.credential_revoke = True
    with pytest.raises(AuthorizationDenied):
        await f.executor.execute(f.request)
    assert not service.journal() and service.counts() == (0, 0)
    assert f.base.subject_operations[f.request.operation_id].attempt_count == 0


async def test_actual_preview_retains_fixed_source_when_environment_is_revised(
    monkeypatch: pytest.MonkeyPatch,
    service: OwnedService,
) -> None:
    from dataclasses import replace

    f = await PreviewFixture.create(monkeypatch, service.origin)
    reference = await f.executor.execute(f.request)
    f.environments.objects[f.environment.object.id] = replace(
        f.environment.object, status="disabled"
    )
    with pytest.raises(InvalidMutation):
        await f.approvals.prepare(f.base.request)
    assert reference.evidence_id in f.base.evidence
    assert len(service.journal()) == 1 and service.counts() == (0, 0)
