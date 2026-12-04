"""Logical deployment identity and native physical observations remain independent."""

import pytest
from gridcrew_application import BUILTIN_TASK_WORKFLOW_BUILD
from gridcrew_temporal_workflows.constants import TASK_WORKFLOW_BUILD
from gridcrew_temporal_workflows.native_build import completed_worker_build
from temporalio.api.history.v1 import HistoryEvent


def test_native_Task_admission_matches_the_trusted_deployment_contract() -> None:
    assert TASK_WORKFLOW_BUILD == BUILTIN_TASK_WORKFLOW_BUILD


@pytest.mark.parametrize("build", ["sdk-build-before", "sdk-build-after"])
def test_actual_completed_stamp_can_differ_from_the_immutable_release(build: str) -> None:
    event = HistoryEvent(event_id=6)
    event.workflow_task_completed_event_attributes.worker_version.build_id = build
    assert completed_worker_build(event) == build != TASK_WORKFLOW_BUILD


@pytest.mark.parametrize("build", [None, "", "x" * 257, "build\nforged", "build\x7f"])
def test_missing_or_malformed_actual_stamps_cannot_be_replaced_with_the_release(
    build: str | None,
) -> None:
    event = HistoryEvent(event_id=6)
    if build is not None:
        event.workflow_task_completed_event_attributes.worker_version.build_id = build
    with pytest.raises(ValueError):
        completed_worker_build(event)
