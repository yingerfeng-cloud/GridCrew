"""Deployment identity includes the helper actually running the read DAG."""

from pathlib import Path

import pytest
from gridcrew_domain.assembly import AssetKind
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog

BINDING = "gridcrew.m2.file_verify.workflow.v1"
SOURCES = (
    "task.py",
    "task_agent.py",
    "task_agent_reads.py",
    "task_agent_execution.py",
    "model_execution.py",
    "approval.py",
    "constants.py",
    "activity_policy.py",
    "continuation.py",
)


def package(directory: Path) -> Path:
    # These are source-hash ports, never executable Workflow acceptance evidence.
    for name in SOURCES:
        (directory / name).write_bytes(("original source " + name).encode())
    return directory


def test_changed_read_helper_invalidates_the_registered_workflow_digest(tmp_path: Path) -> None:
    source = package(tmp_path)
    before = packaged_deployment_catalog(source).lookup(AssetKind.WORKFLOW, BINDING)
    (source / "task_agent_reads.py").write_bytes(b"different read admission and scheduling code")
    after = packaged_deployment_catalog(source).lookup(AssetKind.WORKFLOW, BINDING)

    assert after.implementation_digest != before.implementation_digest
    assert after.input_schema_checksum == before.input_schema_checksum
    assert after.output_schema_checksum == before.output_schema_checksum
    assert after.workflow_type == before.workflow_type
    assert after.workflow_build_id == before.workflow_build_id
    assert after.workflow_contract_version == before.workflow_contract_version


def test_missing_read_helper_cannot_advertise_a_deployed_workflow(tmp_path: Path) -> None:
    source = package(tmp_path)
    (source / "task_agent_reads.py").unlink()

    with pytest.raises(FileNotFoundError):
        packaged_deployment_catalog(source)
