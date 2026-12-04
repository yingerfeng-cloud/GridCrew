"""Actual persisted request/Release binding; explicit read-only SQL fixture."""

from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_persistence.models import EmployeeRelease, InputRequest, Task

from tests.fixtures.m3_task_input_values import InputValueFixture


@pytest.mark.parametrize(
    "change",
    [
        "missing_task",
        "missing_request",
        "request_task",
        "request_baseline",
        "request_schema",
        "task_scope",
        "missing_release",
        "release_bytes",
        "release_state",
        "release_source",
        "release_version",
        "capability_outside",
    ],
)
async def test_a_server_descriptor_still_requires_actual_request_and_immutable_release(
    change: str,
) -> None:
    f = await InputValueFixture().initialize("expected_size_bytes")
    schema = f.schema
    if change == "missing_task":
        f.rows[Task] = []
    elif change == "missing_request":
        f.rows[InputRequest] = []
    elif change == "request_task":
        f.request.task_id = uuid4()
    elif change == "request_baseline":
        f.request.baseline_input_digest = "f" * 64
    elif change == "request_schema":
        f.request.schema = {**f.request.schema, "input_revision": 2}
    elif change == "task_scope":
        f.task.workspace_id = uuid4()
    elif change == "missing_release":
        f.rows[EmployeeRelease] = []
    elif change == "release_bytes":
        f.rows[EmployeeRelease][0].checksum = "f" * 64
    elif change == "release_state":
        f.rows[EmployeeRelease][0].status = "revoked"
    elif change == "release_source":
        f.rows[EmployeeRelease][0].source_kind = "acceptance_import"
    elif change == "release_version":
        f.rows[EmployeeRelease][0].release_version += 1
    else:
        requirement = schema.requirements[0]
        schema = schema.model_copy(
            update={
                "requirements": (
                    requirement.model_copy(
                        update={
                            "capability": requirement.capability.model_copy(
                                update={"object_id": uuid4()}
                            )
                        }
                    ),
                )
            }
        )
        f.request.schema = schema.model_dump(mode="json")
    reads = f.d.registry.get_version.await_count
    with pytest.raises((InvalidMutation, ResourceNotFound)):
        await f.validator.validate(f.subject, f.target, schema, f.values(expected_size_bytes=7))
    assert f.d.registry.get_version.await_count == reads


@pytest.mark.parametrize("change", ["task_scope", "release_state"])
async def test_task_release_is_read_again_after_artifact_io(change: str) -> None:
    f = await InputValueFixture().initialize("artifact")

    async def changed(*args: Any) -> object:
        value = await f.d.download(*args)
        if change == "task_scope":
            f.task.workspace_id = uuid4()
        else:
            f.rows[EmployeeRelease][0].status = "revoked"
        return value

    f.d.artifacts.download.side_effect = changed
    with pytest.raises(InvalidMutation):
        await f.validator.validate(
            f.subject, f.target, f.schema, f.values(artifact=f.artifact.model_dump(mode="json"))
        )
