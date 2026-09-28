"""Approval staging reads real bytes but never publishes a deliverable."""

from __future__ import annotations

import hashlib
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation, ResourceConflict, ResourceNotFound
from gridcrew_contracts import TaskWorkflowInput
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import SqlTaskActivityStore
from gridcrew_persistence.task_activities import TaskInspectionSource
from gridcrew_worker_artifact.activities import ArtifactActivities
from temporalio import activity
from temporalio.exceptions import ApplicationError


class _FakeStore:
    def __init__(self, source: TaskInspectionSource) -> None:
        self.source = source

    async def load_inspection(self, *_: object, **__: object) -> TaskInspectionSource:
        return self.source


class _FakeObjectStore:
    def __init__(self, content: bytes) -> None:
        self.content = content
        self.put_calls = 0

    def get_bytes(self, _: str) -> bytes:
        return self.content

    def put_bytes(self, *_: object, **__: object) -> None:
        self.put_calls += 1


def _setup(
    monkeypatch: pytest.MonkeyPatch,
    *,
    content: bytes = b"alpha beta\n",
    approval_required: bool = True,
) -> tuple[ArtifactActivities, _FakeObjectStore, TaskWorkflowInput]:
    monkeypatch.setattr(
        activity,
        "info",
        lambda: SimpleNamespace(
            workflow_id="task-workflow",
            workflow_run_id="task-run",
            workflow_namespace="default",
            namespace="default",
        ),
    )
    monkeypatch.setattr(activity, "heartbeat", lambda _: None)
    tenant_id = uuid4()
    task_id = uuid4()
    source = TaskInspectionSource(
        operation_id=uuid4(),
        request_hash="a" * 64,
        tenant_id=tenant_id,
        task_id=task_id,
        organization_id=uuid4(),
        workspace_id=uuid4(),
        requester_principal_id=uuid4(),
        employee_principal_id=uuid4(),
        source_artifact_id=uuid4(),
        source_artifact_version=1,
        object_key="source.txt",
        checksum=hashlib.sha256(content).hexdigest(),
        size_bytes=len(content),
        media_type="text/plain",
        existing_result=None,
        approval_required=approval_required,
    )
    object_store = _FakeObjectStore(content)
    activities = ArtifactActivities(
        cast(S3ObjectStore, object_store),
        "test-artifact-worker",
        cast(SqlTaskActivityStore, _FakeStore(source)),
    )
    return (
        activities,
        object_store,
        TaskWorkflowInput(
            tenant_id=tenant_id,
            task_id=task_id,
            correlation_id="s3-stage",
            trace_id="a" * 32,
        ),
    )


async def test_stage_calculates_verifiable_result_without_writing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    activities, object_store, request = _setup(monkeypatch)
    result = await activities.stage_task_artifact(request)
    assert result.task_id == request.task_id
    assert result.byte_count == len(b"alpha beta\n")
    assert result.content_summary == {
        "kind": "text",
        "character_count": 11,
        "line_count": 1,
        "word_count": 2,
    }
    assert object_store.put_calls == 0


async def test_stage_rejects_nonapproval_and_corrupted_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    activities, _, request = _setup(monkeypatch, approval_required=False)
    with pytest.raises(ApplicationError, match="does not match"):
        await activities.stage_task_artifact(request)

    activities, object_store, request = _setup(monkeypatch)
    object_store.content = b"tampered"
    with pytest.raises(ApplicationError, match="stored bytes"):
        await activities.stage_task_artifact(request)
    assert object_store.put_calls == 0


async def test_immediate_delivery_rejects_approval_required_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    activities, object_store, request = _setup(monkeypatch)
    with pytest.raises(ApplicationError, match="cannot use immediate delivery"):
        await activities.inspect_task_artifact(request)
    assert object_store.put_calls == 0


@pytest.mark.parametrize(
    ("failure", "expected_type", "non_retryable"),
    [
        (InvalidMutation("stale input"), "GridCrewInvalidTaskFact", True),
        (ResourceConflict("stale operation"), "GridCrewInvalidTaskFact", True),
        (ResourceNotFound("missing version"), "GridCrewInvalidTaskFact", True),
        (
            RuntimeError("database temporarily unavailable"),
            "GridCrewTaskArtifactUnavailable",
            False,
        ),
    ],
)
async def test_artifact_stage_classifies_permanent_and_transient_failures(
    monkeypatch: pytest.MonkeyPatch,
    failure: Exception,
    expected_type: str,
    non_retryable: bool,
) -> None:
    activities, object_store, request = _setup(monkeypatch)

    async def fail_load(*_: object, **__: object) -> TaskInspectionSource:
        raise failure

    assert activities._task_store is not None
    monkeypatch.setattr(activities._task_store, "load_inspection", fail_load)
    with pytest.raises(ApplicationError) as raised:
        await activities.stage_task_artifact(request)
    assert raised.value.type == expected_type
    assert raised.value.non_retryable is non_retryable
    assert object_store.put_calls == 0
