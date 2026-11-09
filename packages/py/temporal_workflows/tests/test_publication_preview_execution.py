"""Adversarial SDK doubles; actual Task/HTTP execution is tested with the pinned CLI."""

from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_temporal_workflows.constants import TASK_CONTROL_TASK_QUEUE, TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.publication_preview_execution import (
    TemporalTaskPublicationPreviewVerifier,
)
from gridcrew_temporal_workflows.task_agent import (
    PUBLICATION_PREVIEW,
    PUBLICATION_PREVIEW_ADMISSION_QUERY,
)
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus

from packages.py.temporal_workflows.tests.test_task_agent_execution import Fixture
from tests.fixtures.m3_publication_previews import PreviewFixture


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "checksum",
        "deadline",
        "generation",
        "build",
        "cancel",
        "post_cancel",
        "queue",
        "attempt",
        "maximum_attempts",
        "type",
        "pause",
        "retry_cap",
        "local",
        "closed",
    ],
)
async def test_preview_requires_exact_pending_single_attempt_Tool_Activity(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    source = await PreviewFixture.create(monkeypatch)
    request = source.request
    f = Fixture(monkeypatch)
    f.query_name = PUBLICATION_PREVIEW_ADMISSION_QUERY
    f.info.activity_type = f.pending.activity_type.name = PUBLICATION_PREVIEW
    f.info.task_queue = TASK_TOOL_TASK_QUEUE
    f.info.heartbeat_timeout = timedelta(seconds=10)
    f.info.start_to_close_timeout = timedelta(seconds=60)
    f.info.schedule_to_close_timeout = timedelta(seconds=180)
    f.info.retry_policy.maximum_attempts = f.pending.maximum_attempts = 1
    f.state = f.state.model_copy(
        update={
            "request_checksum": request.checksum,
            "deadline": request.opening.decision.inputs.deadline,
        }
    )
    verifier = TemporalTaskPublicationPreviewVerifier(cast(Client, f))
    if change == "checksum":
        f.state = f.state.model_copy(update={"request_checksum": "a" * 64})
    elif change == "deadline":
        f.state = f.state.model_copy(update={"deadline": datetime.now(UTC) - timedelta(seconds=1)})
    elif change == "generation":
        f.state = f.state.model_copy(update={"run_generation": 2})
    elif change == "build":
        f.state = f.state.model_copy(update={"workflow_build_id": "another-build"})
    elif change == "cancel":
        f.cancelled = True
    elif change == "post_cancel":
        f.cancel_on_describe = True
    elif change == "queue":
        f.info.task_queue = TASK_CONTROL_TASK_QUEUE
    elif change == "attempt":
        f.info.attempt = f.pending.attempt = 2
    elif change == "maximum_attempts":
        f.pending.maximum_attempts = 3
    elif change == "type":
        f.pending.activity_type.name = "wrong.activity"
    elif change == "pause":
        f.pending.state = PendingActivityState.PENDING_ACTIVITY_STATE_SCHEDULED
    elif change == "retry_cap":
        f.info.retry_policy.maximum_attempts = 3
    elif change == "local":
        f.info.is_local = True
    elif change == "closed":
        f.description.status = WorkflowExecutionStatus.COMPLETED
    if change == "none":
        attempt = await verifier.native_attempt(f.binding, request)
        assert attempt.request_checksum == request.checksum and attempt.attempt == 1
    else:
        with pytest.raises(ModelExecutionProofRejected):
            await verifier.native_attempt(f.binding, request)
