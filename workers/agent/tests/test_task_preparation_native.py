"""Actual prepare Activity -> Task native admission; SQL/IAM/storage and model are doubles.

The synthetic model port deliberately returns unresolved, so this cannot be mistaken
for completed Task, provider, database, funding or egress acceptance.
"""

import asyncio
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationService
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_persistence import SqlTaskActivityStore, SqlTaskCompensationStore
from gridcrew_persistence.models import WorkflowExecutionChain, WorkflowExecutionRun
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
)
from gridcrew_temporal_workflows.constants import TASK_WORKFLOW_BUILD
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
    TemporalModelExecutionVerifier,
)
from gridcrew_worker_tool.task_activities import TaskControlActivities
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_task_preparation import TaskPreparationFixture


class NativeFacts(TaskPreparationFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Freeze the built-in logical contract before hashing the original inputs.
        super().__init__(monkeypatch, workflow_build_id=TASK_WORKFLOW_BUILD)

    async def get(self, cls: type[Any], key: Any) -> Any:
        if cls in {WorkflowExecutionChain, WorkflowExecutionRun}:
            # Explicit dispatcher-acknowledgement double, bound to the actual SDK run.
            info = activity.info()
            assert info.workflow_id and info.workflow_run_id
            self.chain.namespace = info.workflow_namespace or info.namespace
            self.chain.workflow_id = info.workflow_id
            self.chain.current_run_id = self.run.run_id = info.workflow_run_id
            self.chain.task_queue = TASK_WORKFLOW_TASK_QUEUE
        return await super().get(cls, key)


class UnresolvedModelDouble:
    def __init__(self, client: Client, facts: NativeFacts) -> None:
        self.client, self.f = client, facts
        self.calls = 0

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def step(self, inputs: ModelCallInputs) -> CognitiveStepResult:
        activity.heartbeat()
        c = self.f.chain
        await TemporalModelExecutionVerifier(self.client).verify_inputs(
            ModelExecutionBinding(
                namespace=c.namespace,
                workflow_id=c.workflow_id,
                run_id=c.current_run_id,
                run_generation=c.current_generation,
                workflow_type=c.workflow_type,
                workflow_task_queue=c.task_queue,
                workflow_build_id=c.worker_build_id,
            ),
            inputs,
        )
        assert inputs.context.input_digest == self.f.task.input_digest
        assert inputs.input_references == (self.f.manifest.goal_input, *self.f.manifest.sources)
        self.calls += 1
        return CognitiveStepResult(
            invocation=ModelInvocationReference(
                call_id=uuid4(),
                request_hash=model_request_hash(inputs),
                state="unknown",
                reason_code="synthetic.model.unresolved",
            )
        )


@pytest.fixture
def temporal_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


@pytest.mark.parametrize("revoked", [False, True])
@pytest.mark.parametrize("factory_composed", [False, True])
async def test_registered_task_prepare_produces_exact_native_inputs_or_refuses_before_model(
    monkeypatch: pytest.MonkeyPatch,
    revoked: bool,
    temporal_cache: str,
    factory_composed: bool,
) -> None:
    f = NativeFacts(monkeypatch)
    f.denied = revoked
    if factory_composed:
        from gridcrew_worker_tool import factory

        # The real default factory supplies the controls, Task store and SQL preparer.
        # IAM/release/policy/Artifact service ports and SQL sessions remain explicit doubles.
        monkeypatch.setattr(factory, "async_sessionmaker", lambda *a, **k: f)
        monkeypatch.setattr(factory, "AuthorizationService", lambda *a, **k: f)
        monkeypatch.setattr(factory, "ExecutionFactService", lambda *a, **k: f)
        monkeypatch.setattr(factory, "RuntimePolicyService", lambda *a, **k: f)
        monkeypatch.setattr(factory, "ArtifactService", lambda *a, **k: f)
        monkeypatch.setattr(factory, "S3ObjectStore", lambda *a, **k: object())
        controls = factory.task_control_activities(generated_settings(), cast(AsyncEngine, None))
    else:
        store = SqlTaskActivityStore(
            cast(async_sessionmaker[AsyncSession], f),
            cast(AuthorizationService, f),
            agent_preparer=f.preparer,
        )
        controls = TaskControlActivities(store, cast(SqlTaskCompensationStore, None))
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=temporal_cache,
    ) as env:
        models = UnresolvedModelDouble(env.client, f)
        async with (
            Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[DigitalEmployeeTaskWorkflow],
                build_id="software-task-prepare-sdk-v1",
            ),
            Worker(
                env.client, task_queue=TASK_CONTROL_TASK_QUEUE, activities=[controls.prepare_task]
            ),
            Worker(
                env.client,
                task_queue=COGNITIVE_TASK_QUEUE,
                activities=[models.step],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
        ):
            handle = await env.client.start_workflow(
                DigitalEmployeeTaskWorkflow.run,
                f.request,
                id="prepare-task-" + uuid4().hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(handle.result(), timeout=12)
            assert models.calls == (0 if revoked else 1)
            assert len(f.operations) == (0 if revoked else 1)
            history = await handle.fetch_history()
        before = (models.calls, len(f.operations), len(f.events))
        await Replayer(
            workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert (models.calls, len(f.operations), len(f.events)) == before
