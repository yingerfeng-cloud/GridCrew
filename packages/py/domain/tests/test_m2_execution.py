from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from gridcrew_domain import (
    EmployeeReleaseSnapshot,
    ExecutionSequence,
    TaskIdentity,
    TaskRiskLevel,
)


def test_employee_release_snapshot_is_immutable_and_requires_a_real_digest() -> None:
    input_schema = {"type": "object"}
    snapshot = EmployeeReleaseSnapshot(
        id=uuid4(),
        tenant_id=uuid4(),
        employee_id=uuid4(),
        release_version=1,
        workflow_type="DigitalEmployeeTaskWorkflow",
        workflow_build_id="gridcrew-m2-file-verifier-v1",
        workflow_contract_version=1,
        input_schema=input_schema,
        output_schema={"type": "object"},
        dependency_manifest={"status": "not_applicable"},
        checksum="a" * 64,
        source_kind="acceptance_import",
    )

    input_schema["type"] = "changed"
    assert snapshot.input_schema["type"] == "object"
    with pytest.raises(TypeError):
        snapshot.input_schema["type"] = "changed"  # type: ignore[index]
    with pytest.raises(ValueError, match="SHA-256"):
        EmployeeReleaseSnapshot(
            id=uuid4(),
            tenant_id=uuid4(),
            employee_id=uuid4(),
            release_version=1,
            workflow_type="DigitalEmployeeTaskWorkflow",
            workflow_build_id="build",
            workflow_contract_version=1,
            input_schema={},
            output_schema={},
            dependency_manifest={},
            checksum="not-a-digest",
            source_kind="acceptance_import",
        )


def test_task_identity_rejects_placeholder_identifiers() -> None:
    with pytest.raises(ValueError, match="organization_id"):
        TaskIdentity(
            id=uuid4(),
            tenant_id=uuid4(),
            business_key="file-verification",
            organization_id=UUID(int=0),
            workspace_id=uuid4(),
            requester_principal_id=uuid4(),
            owner_principal_id=uuid4(),
            employee_release_id=uuid4(),
            risk_level=TaskRiskLevel.MEDIUM,
        )


def test_execution_sequence_orders_runs_before_events() -> None:
    before_continue_as_new = ExecutionSequence(1, 99, 99)
    after_continue_as_new = ExecutionSequence(2, 1, 100)

    assert after_continue_as_new.supersedes(before_continue_as_new)
    assert not before_continue_as_new.supersedes(after_continue_as_new)
    with pytest.raises(ValueError, match="start at 1"):
        ExecutionSequence(1, 0, 1)
