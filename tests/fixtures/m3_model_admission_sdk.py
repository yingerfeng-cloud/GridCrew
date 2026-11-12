"""Explicit SDK ports shared by verifier and Worker recovery tests, never live proof."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_contracts.gateways import ModelCallRequest
from gridcrew_contracts.model_execution import ModelActivityAdmission, ModelExecutionBinding
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
    TemporalModelExecutionVerifier,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus

from tests.fixtures.m3_model_call_inputs import inputs


class ModelAdmissionFixture:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        data = inputs().model_copy(update={"deadline": datetime.now(UTC) + timedelta(minutes=1)})
        self.request = ModelCallRequest(
            **data.model_dump(),
            call_key="software.call",
            request_hash="a" * 64,
            budget_reservation_id=uuid4(),
        )
        self.binding = ModelExecutionBinding(
            namespace="software",
            workflow_id="workflow",
            run_id="run",
            run_generation=1,
            workflow_type="software-model",
            workflow_task_queue="software.workflow",
            workflow_build_id="software-build",
        )
        self.info = SimpleNamespace(
            heartbeat_timeout=timedelta(seconds=10),
            start_to_close_timeout=timedelta(seconds=90),
            schedule_to_close_timeout=timedelta(seconds=180),
            retry_policy=SimpleNamespace(maximum_attempts=2),
            is_local=False,
            task_token=b"software-token",
            attempt=1,
            activity_type=COGNITIVE_ACTIVITY_NAME,
            task_queue=COGNITIVE_TASK_QUEUE,
            namespace="software",
            workflow_namespace="software",
            workflow_id="workflow",
            workflow_run_id="run",
            workflow_type="software-model",
            activity_id="cognitive-step",
        )
        self.cancelled, self.shutdown = False, False
        self.state = ModelActivityAdmission(
            phase="model_step",
            inputs=data,
            activity_id="cognitive-step",
            workflow_build_id="software-build",
            cancel_requested=False,
        )
        self.pending = SimpleNamespace(
            activity_id="cognitive-step",
            activity_type=SimpleNamespace(name=COGNITIVE_ACTIVITY_NAME),
            attempt=1,
            maximum_attempts=2,
            paused=False,
            state=PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
        )
        self.description = SimpleNamespace(
            namespace="software",
            id="workflow",
            run_id="run",
            workflow_type="software-model",
            task_queue="software.workflow",
            status=WorkflowExecutionStatus.RUNNING,
            raw_description=SimpleNamespace(pending_activities=[self.pending]),
        )
        self.events: list[str] = []
        self.failure: Exception | None = None
        self.proof = TemporalModelExecutionVerifier(cast(Client, self))
        self.namespace = "software"
        monkeypatch.setattr(activity, "in_activity", lambda: True)
        monkeypatch.setattr(activity, "info", lambda: cast(activity.Info, self.info))
        monkeypatch.setattr(activity, "is_cancelled", lambda: self.cancelled)
        monkeypatch.setattr(activity, "is_worker_shutdown", lambda: self.shutdown)

    def get_workflow_handle(self, identity: str, *, run_id: str) -> "ModelAdmissionFixture":
        assert identity == "workflow" and run_id == "run"
        return self

    async def query(self, *args: Any, **kwargs: Any) -> ModelActivityAdmission:
        self.events.append("query")
        if self.failure:
            raise self.failure
        return self.state

    async def describe(self, **_: Any) -> Any:
        self.events.append("describe")
        return self.description
