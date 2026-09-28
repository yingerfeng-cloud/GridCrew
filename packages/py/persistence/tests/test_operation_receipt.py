"""Pure negative receipt validation; synthetic values never prove a real delivery."""

from __future__ import annotations

from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import ResourceConflict
from gridcrew_contracts import InspectTaskArtifactResult, TaskWorkflowInput
from gridcrew_persistence.models import ActivityOperation
from gridcrew_persistence.task_activities import _digest, _verified_operation_result


@pytest.mark.parametrize("invalid", ["missing", "digest", "schema", "task", "operation"])
def test_unverifiable_applied_receipt_is_rejected_before_object_io(invalid: str) -> None:
    task_id, operation_id = uuid4(), uuid4()
    request = TaskWorkflowInput(
        tenant_id=uuid4(), task_id=task_id, correlation_id="negative-receipt", trace_id="a" * 32
    )
    result = InspectTaskArtifactResult(
        task_id=task_id,
        source_artifact_id=uuid4(),
        source_artifact_version=1,
        source_checksum="a" * 64,
        output_artifact_id=uuid4(),
        output_artifact_version=1,
        output_checksum="b" * 64,
        evidence_id=uuid4(),
        byte_count=1,
        content_summary={"test": "negative-only"},
        operation_id=operation_id,
    )
    receipt = cast(dict[str, object], result.model_dump(mode="json"))
    operation = ActivityOperation(
        tenant_id=request.tenant_id,
        operation_id=operation_id,
        task_id=task_id,
        operation_type="inspect_artifact",
        target_type="artifact_version",
        target_id=uuid4(),
        request_hash="c" * 64,
        state="applied",
        first_run_id=str(uuid4()),
        external_receipt=receipt,
        result_digest=_digest(receipt),
        attempt_count=1,
    )
    if invalid == "missing":
        operation.external_receipt = None
    elif invalid == "digest":
        operation.result_digest = "0" * 64
    elif invalid == "schema":
        operation.external_receipt = {"task_id": str(task_id)}
        operation.result_digest = _digest(operation.external_receipt)
    elif invalid == "task":
        receipt["task_id"] = str(uuid4())
        operation.result_digest = _digest(receipt)
    else:
        receipt["operation_id"] = str(uuid4())
        operation.result_digest = _digest(receipt)
    with pytest.raises(ResourceConflict):
        _verified_operation_result(operation, request)
    assert operation.state == "applied"  # validator never fabricates compensation/success
