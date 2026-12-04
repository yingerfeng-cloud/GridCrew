"""Actual journal/M1/Run algorithms with named SQL/IAM/collector/blob test ports."""

import json
from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationService, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_application.evaluation_journals import (
    EvaluationJournalOpeningService,
    opening_snapshot_checksum,
)
from gridcrew_contracts.evaluation_journals import EvaluationJournalOpeningDocument
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.model_budget_models import ModelBudgetPool
from gridcrew_persistence.models import Task, TemporalDispatchRecord
from gridcrew_testing.m3_documents import DocumentStore
from gridcrew_testing.m3_journals import JournalStore
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_journals import (
    FixtureOpeningReader,
    OpeningM1Store,
    opening_artifacts,
)
from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture
from tests.fixtures.m3_file_results import MemoryBlobs


async def prepare(
    tmp_path: Path,
) -> tuple[
    EvaluationRunSqlFixture,
    EvaluationRunSnapshot,
    DocumentStore,
    FixtureOpeningReader,
    EvaluationJournalOpeningService,
    OpeningM1Store,
    MemoryBlobs,
]:
    f = EvaluationRunSqlFixture()
    source = await f.authority.prepare(f.subject, f.request_run)
    snapshot = f.writer._snapshot(uuid4(), source)
    documents = DocumentStore(tmp_path / "source", create=True)
    journals = JournalStore(documents, snapshot.scope.model_dump(mode="json"))
    reader = FixtureOpeningReader(journals)
    artifacts, store, blobs = opening_artifacts(snapshot.scope, cast(AuthorizationService, f))
    service = EvaluationJournalOpeningService(reader, artifacts)
    return f, snapshot, documents, reader, service, store, blobs


async def test_opening_archives_actual_source_heads_raw_bytes_and_m1_upload(tmp_path: Path) -> None:
    f, snapshot, documents, reader, service, store, blobs = await prepare(tmp_path)
    documents.read("prior.one", "missing", 1)
    documents.read("prior.two", "missing", 1)
    envs = f.suite.snapshot.definition.environments
    opening = await service.capture(f.subject, snapshot, envs)
    assert opening.snapshot_checksum == opening_snapshot_checksum(snapshot)
    assert opening.anchors[0].document_sequence == 2
    assert opening.anchors[0].publication_sequence == 0
    assert reader.reads == 1 and len(store.uploads) == 1
    assert len(documents.attempts()) == 2  # control capture adds no business operation
    version = store.versions[opening.artifact.artifact_id, opening.artifact.artifact_version]
    raw = blobs.data[version.object_key][0]
    document = EvaluationJournalOpeningDocument.model_validate_json(raw)
    page = document.observations[0].page()
    assert not page.complete and len(page.document_entries) == 1
    assert json.loads(document.observations[0].raw_response)["document_end_sequence"] == 2
    assert "assessment" not in json.loads(raw)
    bound = snapshot.model_copy(update={"journal_opening": opening})
    await service.verify(f.subject, bound, envs)
    assert reader.reads == 1 and len(store.uploads) == 1
    assert all(limit == 262144 for _, limit in blobs.reads)


@pytest.mark.parametrize(
    "action", ["artifact:create", "artifact:create_version", "artifact:download", "evidence:read"]
)
async def test_m1_permission_failure_never_creates_a_run_or_task(
    tmp_path: Path, action: str
) -> None:
    f, snapshot, _documents, _reader, service, _store, _blobs = await prepare(tmp_path)
    f.denied_actions.add(action)
    with pytest.raises(AuthorizationDenied):
        await service.capture(f.subject, snapshot, f.suite.snapshot.definition.environments)
    assert not f.rows.get(Task) and not f.rows.get(EvaluationRun)


@pytest.mark.parametrize(
    "change", ["bytes", "scope", "evidence", "anchor", "configuration", "creator", "coverage"]
)
async def test_readback_rejects_changed_archive_scope_evidence_or_original_binding(
    tmp_path: Path, change: str
) -> None:
    f, snapshot, _documents, _reader, service, store, blobs = await prepare(tmp_path)
    envs = f.suite.snapshot.definition.environments
    opening = await service.capture(f.subject, snapshot, envs)
    if change == "bytes":
        version = store.versions[opening.artifact.artifact_id, opening.artifact.artifact_version]
        blobs.data[version.object_key] = b"{}", version.media_type
    elif change == "scope":
        original = store.artifacts[opening.artifact.artifact_id]
        store.artifacts[original.id] = replace(original, workspace_id=uuid4())
    elif change == "evidence":
        e = store.evidence[opening.upload_evidence_id]
        store.evidence[e.id] = replace(e, verification_status="failed")
    elif change == "anchor":
        opening = opening.model_copy(
            update={"anchors": (opening.anchors[0].model_copy(update={"document_sequence": 1}),)}
        )
    elif change == "configuration":
        snapshot = snapshot.model_copy(update={"configuration_checksum": "a" * 64})
    elif change == "creator":
        opening = opening.model_copy(update={"captured_by": uuid4()})
    else:
        envs = (envs[0].model_copy(update={"version": 2}),)
    bound = snapshot.model_copy(update={"journal_opening": opening})
    with pytest.raises((InvalidMutation, ArtifactStorageUnavailable)):
        await service.verify(f.subject, bound, envs)


@pytest.mark.parametrize(
    "change",
    [
        "request_key",
        "lower",
        "limit",
        "echo",
        "duplicate_json",
        "foreign_scope",
        "duplicate_source",
    ],
)
async def test_opening_document_rejects_relabelled_nonopening_or_ambiguous_observations(
    tmp_path: Path, change: str
) -> None:
    f, snapshot, _documents, reader, _service, _store, _blobs = await prepare(tmp_path)
    document = await reader.read_opening(
        f.subject, snapshot, f.suite.snapshot.definition.environments
    )
    body = document.model_dump(mode="json")
    observation = body["observations"][0]
    if change == "request_key":
        observation["request"]["input"]["request_key"] = "another.run.opening"
    elif change == "lower":
        observation["request"]["input"]["after_document_sequence"] = 1
    elif change == "limit":
        observation["request"]["input"]["limit"] = 128
    elif change == "echo":
        raw = json.loads(observation["raw_response"])
        raw["request"]["request_key"] = "another.request"
        observation["raw_response"] = json.dumps(raw)
    elif change == "duplicate_json":
        observation["raw_response"] = observation["raw_response"].replace(
            "{", '{"profile":"other",', 1
        )
    elif change == "foreign_scope":
        raw = json.loads(observation["raw_response"])
        raw["scope"]["workspace_id"] = str(uuid4())
        observation["raw_response"] = json.dumps(raw)
    else:
        body["observations"].append(observation)
    with pytest.raises((ValidationError, ValueError)):
        EvaluationJournalOpeningDocument.model_validate(body)


async def test_new_run_requires_collector_before_any_task_or_dispatch_write() -> None:
    f = EvaluationRunSqlFixture()
    f.writer._journals = None
    with pytest.raises(InvalidMutation, match="collection is not configured"):
        await f.writer.create(f.subject, f.request_run, "no-collector")
    assert not f.rows.get(Task) and not f.rows.get(TemporalDispatchRecord)
    assert len(f.rows[ModelBudgetPool]) == 1


async def test_replay_reuses_original_boundary_and_does_not_read_current_heads() -> None:
    f = EvaluationRunSqlFixture()
    first = await f.writer.create(f.subject, f.request_run, "opening-stable")
    snapshot = EvaluationRunSnapshot.model_validate(f.rows[EvaluationRun][0].snapshot)
    assert snapshot.journal_opening is not None and f.journals.captures == 1
    second = await f.writer.create(f.subject, f.request_run, "opening-stable")
    assert first == second and f.journals.captures == 1 and f.journals.verifications == 2


@pytest.mark.parametrize("change", ["source", "revoke", "release", "m1_bytes", "cancel"])
async def test_failure_or_change_during_capture_leaves_no_180_task_assignment(change: str) -> None:
    import asyncio

    f = EvaluationRunSqlFixture()
    if change == "source":
        f.journals.fail = True
    else:

        def late_change() -> None:
            if change == "revoke":
                f.denied_actions.add("evaluation:run")
            elif change == "release":
                f.release_row.status = "revoked"
            elif change == "m1_bytes":
                from gridcrew_persistence.models import ArtifactVersion

                f.journals.rows[ArtifactVersion][0].checksum = "a" * 64
            else:
                raise asyncio.CancelledError

        f.journals.after_capture = late_change
    with pytest.raises((InvalidMutation, AuthorizationDenied, asyncio.CancelledError)):
        await f.writer.create(f.subject, f.request_run, "failed-opening")
    assert not f.rows.get(Task) and not f.rows.get(EvaluationRun)
    assert not f.rows.get(TemporalDispatchRecord)


async def test_archive_upload_is_retained_but_no_tasks_survive_run_transaction_failure() -> None:
    f = EvaluationRunSqlFixture()
    f.fail_at_flush = 3
    with pytest.raises(RuntimeError, match="transaction"):
        await f.writer.create(f.subject, f.request_run, "opening-rollback")
    assert not f.rows.get(Task) and f.journals.rows
    assert f.journals.captures == 1


async def test_source_permission_revoked_during_real_m1_readback_rejects_capture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    f, snapshot, _documents, reader, service, store, blobs = await prepare(tmp_path)
    original = blobs.get_bytes_bounded

    def revoke(key: str, maximum: int) -> bytes:
        payload = original(key, maximum)
        reader.denied = True
        return payload

    monkeypatch.setattr(blobs, "get_bytes_bounded", revoke)
    with pytest.raises(AuthorizationDenied):
        await service.capture(f.subject, snapshot, f.suite.snapshot.definition.environments)
    assert len(store.uploads) == 1 and not f.rows.get(Task)


def test_client_cannot_supply_a_journal_opening_or_claim_zero_business_requests() -> None:
    from gridcrew_contracts.evaluation_runs import StartEvaluationRun

    f = EvaluationRunSqlFixture()
    for field in ("journal_opening", "anchors", "collector_checksum", "tool_operations"):
        with pytest.raises(ValidationError):
            StartEvaluationRun.model_validate({**f.request_run.model_dump(mode="json"), field: 0})
