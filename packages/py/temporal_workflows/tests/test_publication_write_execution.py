"""Extra Tool-queue fence in isolation; the underlying parent/child proof is a double."""

from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.task_agent import TaskAgentNativeAttempt, task_step_request_checksum
from gridcrew_temporal_workflows import publication_write_execution as module
from gridcrew_temporal_workflows.constants import TASK_CONTROL_TASK_QUEUE, TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentStepVerifier
from temporalio import activity
from temporalio.client import Client

from tests.fixtures.m3_approved_execution import approved_step


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "no_activity",
        "control_queue",
        "local",
        "no_approval",
        "skill",
        "cancel",
        "shutdown",
        "post_cancel",
    ],
)
async def test_publication_write_requires_an_actual_remote_Tool_step_even_with_approval(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f, _, initial, _ = await approved_step(monkeypatch)
    request = initial.model_copy(
        update={"step": initial.step.model_copy(update={"capability": f.d.tool})}
    )
    binding = f.frame.parent
    info = SimpleNamespace(is_local=False, task_queue=TASK_TOOL_TASK_QUEUE)
    cancelled = False
    monkeypatch.setattr(activity, "in_activity", lambda: change != "no_activity")
    monkeypatch.setattr(activity, "info", lambda: info)
    monkeypatch.setattr(activity, "is_cancelled", lambda: cancelled or change == "cancel")
    monkeypatch.setattr(activity, "is_worker_shutdown", lambda: change == "shutdown")
    if change == "control_queue":
        info.task_queue = TASK_CONTROL_TASK_QUEUE
    elif change == "local":
        info.is_local = True
    elif change == "no_approval":
        request = request.model_copy(update={"approval": None})
    elif change == "skill":
        request = initial

    async def verify(*_: object) -> None:
        nonlocal cancelled
        if change == "post_cancel":
            cancelled = True

    observed = TaskAgentNativeAttempt(
        binding=binding,
        activity_id="explicit-step-double",
        attempt=1,
        request_checksum=task_step_request_checksum(request),
    )
    verifier = module.TemporalTaskPublicationWriteVerifier(cast(Client, SimpleNamespace()))
    verifier.steps = cast(
        TemporalTaskAgentStepVerifier,
        SimpleNamespace(
            verify=AsyncMock(side_effect=verify), native_attempt=AsyncMock(return_value=observed)
        ),
    )
    if change == "none":
        await verifier.verify(binding, request)
        assert await verifier.native_attempt(binding, request) == observed
    else:
        with pytest.raises(ModelExecutionProofRejected):
            await verifier.verify(binding, request)
