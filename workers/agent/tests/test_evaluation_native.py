"""Actual native Workflow, transport, Activity provenance and result orchestration.

The 180 case histories, SQL/IAM/blobs and nonexclusive journal boundary are explicit
ports. This is a native technical test, never a real-model evaluation acceptance.
"""

import asyncio
import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application.evaluation_workflow import EvaluationWorkflowDispatchService
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_QUEUE,
    EVALUATION_WORKFLOW_QUEUE,
    EvaluationWorkflowProgress,
    EvaluationWorkflowResult,
    evaluation_workflow_id,
)
from gridcrew_dispatcher.evaluation import TemporalEvaluationWorkflowClient
from gridcrew_persistence.evaluation_result_models import EvaluationResult
from gridcrew_persistence.models import TemporalDispatchRecord
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.evaluation import EvaluationWorkflow
from gridcrew_temporal_workflows.evaluation_execution import TemporalEvaluationWorkflowVerifier
from gridcrew_temporal_workflows.evaluation_observation import TemporalEvaluationCollectionObserver
from gridcrew_worker_agent.evaluation import EvaluationActivities
from temporalio import activity
from temporalio.api.enums.v1 import EventType
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_evaluation_workflow import WorkflowFixture

CACHE = str(Path(".tools/temporal-test-server").absolute())
PRIVATE_FAILURE = "synthetic-m3-private-evaluation-response-loss"


@pytest.mark.parametrize("lost", ["none", "closing", "result", "continue"])
async def test_native_wait_source_capture_save_retry_and_strict_replay(
    tmp_path: Path, lost: str
) -> None:
    w = await WorkflowFixture.create(tmp_path)
    observations = 0
    observe = w.service.observe
    close = w.service.close
    save = w.service.save

    async def observe_then_ready(intent: Any) -> Any:
        nonlocal observations
        observations += 1
        if observations == 1:
            info = activity.info()
            await asyncio.to_thread(
                (tmp_path / "native-context.json").write_text,
                json.dumps(
                    {
                        "retry_policy_present": info.retry_policy is not None,
                        "workflow_namespace_present": info.workflow_namespace is not None,
                        "native_history_policy_still_required": True,
                    }
                ),
            )
        if lost == "continue" and 1 < observations <= 256:
            return EvaluationWorkflowProgress(reference=intent.reference, all_parents_closed=False)
        result = await observe(intent)
        w.native_references_ready()
        return result

    async def close_then_lose(intent: Any) -> Any:
        value = await close(intent)
        if lost == "closing" and activity.info().attempt == 1:
            raise RuntimeError(PRIVATE_FAILURE)
        return value

    async def save_then_lose(intent: Any, request: Any) -> Any:
        value = await save(intent, request)
        if lost == "result" and activity.info().attempt == 1:
            raise RuntimeError(PRIVATE_FAILURE)
        return value

    w.service.observe = observe_then_ready  # type: ignore[method-assign]
    w.service.close = close_then_lose  # type: ignore[method-assign]
    w.service.save = save_then_lose  # type: ignore[method-assign]
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=CACHE,
    ) as env:
        activities = EvaluationActivities(
            w.intents, TemporalEvaluationWorkflowVerifier(env.client), w.service
        )
        async with (
            Worker(
                env.client, task_queue=EVALUATION_WORKFLOW_QUEUE, workflows=[EvaluationWorkflow]
            ),
            Worker(
                env.client,
                task_queue=EVALUATION_QUEUE,
                activities=[activities.observe, activities.close, activities.save],
            ),
        ):
            native = TemporalEvaluationWorkflowClient(env.client)
            dispatch = EvaluationWorkflowDispatchService(w.intents, w.service.authority, native)
            started = await dispatch.run_once("native-dispatcher")
            assert (started.claimed, started.acknowledged) == (1, 1)
            original = await native.start_or_find(await w.intents.load(w.intent.reference))
            observer = TemporalEvaluationCollectionObserver(env.client)
            observed = await observer.observe(
                w.intent.reference, first_run_id=original.first_run_id
            )
            assert observed is not None and observed.status == "running" and observed.result is None
            handle = env.client.get_workflow_handle(
                evaluation_workflow_id(w.intent.reference.tenant_id, w.intent.reference.run_id),
                run_id=original.first_run_id,
                result_type=EvaluationWorkflowResult,
            )
            try:
                # Dispatcher returns a durable reference rather than the special
                # SDK test handle. Explicitly use the same test clock unlock.
                async with env.time_skipping_unlocked():  # type: ignore[attr-defined]
                    result = await handle.result()
            finally:
                description = await env.client.get_workflow_handle(handle.id).describe()
                history = await env.client.get_workflow_handle(
                    handle.id, run_id=description.run_id
                ).fetch_history()
                assert all(
                    PRIVATE_FAILURE.encode() not in event.SerializeToString(deterministic=True)
                    for event in history.events
                )
                await asyncio.to_thread(
                    (tmp_path / "native-history.json").write_text, history.to_json()
                )
            assert (
                result.reference == w.intent.reference
                and result.publication_qualification == "not_issued"
            )
            assert observations == (257 if lost == "continue" else 2)
            assert len(w.f.x.f.rows[EvaluationResult]) == 1
            assert w.f.x.f.rows[EvaluationResult][0].status == "unknown"
            assert original == await native.start_or_find(await w.intents.load(w.intent.reference))
            observed = await observer.observe(
                w.intent.reference, first_run_id=original.first_run_id
            )
            assert (
                observed is not None
                and observed.status == "completed"
                and observed.result == result
            )
            if lost != "continue":
                assert (
                    sum(e.event_type == EventType.EVENT_TYPE_TIMER_FIRED for e in history.events)
                    >= 1
                )
            else:
                first_history = await env.client.get_workflow_handle(
                    handle.id, run_id=original.first_run_id
                ).fetch_history()
                await asyncio.to_thread(
                    (tmp_path / "native-first-history.json").write_text, first_history.to_json()
                )
                assert any(
                    e.event_type == EventType.EVENT_TYPE_WORKFLOW_EXECUTION_CONTINUED_AS_NEW
                    for e in first_history.events
                )
                await Replayer(
                    workflows=[EvaluationWorkflow], data_converter=DATA_CONVERTER
                ).replay_workflow(first_history)
            assert all(
                r.status == "pending"
                for r in w.f.x.f.rows[TemporalDispatchRecord]
                if r.kind == "start"
            )
            if lost != "none":
                assert any(
                    e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
                    for e in history.events
                )
            await Replayer(
                workflows=[EvaluationWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)


async def test_native_cancel_while_waiting_collects_no_sources_or_result(tmp_path: Path) -> None:
    w = await WorkflowFixture.create(tmp_path)
    entered = asyncio.Event()
    observe = w.service.observe

    async def observe_then_mark(intent: Any) -> Any:
        result = await observe(intent)
        entered.set()
        return result

    w.service.observe = observe_then_mark  # type: ignore[method-assign]
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=CACHE,
    ) as env:
        activities = EvaluationActivities(
            w.intents, TemporalEvaluationWorkflowVerifier(env.client), w.service
        )
        async with (
            Worker(
                env.client, task_queue=EVALUATION_WORKFLOW_QUEUE, workflows=[EvaluationWorkflow]
            ),
            Worker(
                env.client,
                task_queue=EVALUATION_QUEUE,
                activities=[activities.observe, activities.close, activities.save],
            ),
        ):
            started = await TemporalEvaluationWorkflowClient(env.client).start_or_find(w.intent)
            await asyncio.wait_for(entered.wait(), 30)
            handle = env.client.get_workflow_handle(
                evaluation_workflow_id(w.intent.reference.tenant_id, w.intent.reference.run_id),
                run_id=started.first_run_id,
            )
            await handle.cancel()
            with pytest.raises(WorkflowFailureError):
                await handle.result()
            assert w.closing_port.calls == 0 and not w.f.x.f.rows.get(EvaluationResult)


async def test_duplicate_native_identity_with_wrong_memo_is_rejected(tmp_path: Path) -> None:
    w = await WorkflowFixture.create(tmp_path)
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=CACHE,
    ) as env:
        await env.client.start_workflow(
            EvaluationWorkflow.run,
            w.intent.reference,
            id=evaluation_workflow_id(w.intent.reference.tenant_id, w.intent.reference.run_id),
            task_queue=EVALUATION_WORKFLOW_QUEUE,
            memo={"wrong": str(uuid4())},
        )
        with pytest.raises(ValueError, match="persisted source"):
            await TemporalEvaluationWorkflowClient(env.client).start_or_find(w.intent)
        with pytest.raises(ValueError, match="persisted source"):
            await TemporalEvaluationCollectionObserver(env.client).observe(
                w.intent.reference, first_run_id=None
            )
