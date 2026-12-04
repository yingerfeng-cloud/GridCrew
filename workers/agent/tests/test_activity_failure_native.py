"""Real host/Temporal failure paths; explicit SQL/model/journal software ports."""

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import pytest
from gridcrew_dispatcher.employee_publication import TemporalPublicationWorkflowClient
from gridcrew_dispatcher.evaluation import TemporalEvaluationWorkflowClient
from gridcrew_persistence.employee_publication_dispatch import SqlPublicationWorkflowIntents
from gridcrew_persistence.evaluation_result_models import EvaluationResult
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.employee_publication import EmployeePublicationWorkflow
from gridcrew_temporal_workflows.employee_publication_execution import (
    TemporalPublicationWorkflowVerifier,
)
from gridcrew_temporal_workflows.evaluation import EvaluationWorkflow
from gridcrew_temporal_workflows.evaluation_execution import TemporalEvaluationWorkflowVerifier
from gridcrew_worker_agent.employee_publication import EmployeePublicationActivities
from gridcrew_worker_agent.evaluation import EvaluationActivities
from temporalio import activity
from temporalio.api.history.v1 import HistoryEvent
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_employee_publications import PublicationFixture
from tests.fixtures.m3_evaluation_workflow import WorkflowFixture

SERVER = str(Path(".tools/temporal-test-server/temporal-test-server-sdk-python-1.30.0").absolute())
PRIVATE = "synthetic-m3-native-private-failure-value"


def check_raw(events: Sequence[HistoryEvent], *, component: str) -> None:
    failed = [
        event.activity_task_failed_event_attributes
        for event in events
        if event.HasField("activity_task_failed_event_attributes")
    ]
    assert len(failed) == 1
    source = failed[0].failure
    assert source.application_failure_info.type == f"GridCrew{component}ActivityFailed"
    assert not source.HasField("cause") and not source.application_failure_info.details.payloads
    assert events[-1].HasField("workflow_execution_failed_event_attributes")
    assert all(
        PRIVATE.encode() not in event.SerializeToString(deterministic=True) for event in events
    )


@pytest.mark.parametrize("phase", ["observe", "close", "save"])
async def test_native_evaluation_terminal_error_keeps_three_attempts_and_no_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    phase: Literal["observe", "close", "save"],
) -> None:
    source = await WorkflowFixture.create(tmp_path)
    source.native_references_ready()
    attempts: list[int] = []

    async def fail(*args: Any, **kwargs: Any) -> Any:
        attempts.append(activity.info().attempt)
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(source.service, phase, fail)
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=SERVER
    ) as env:
        handlers = EvaluationActivities(
            source.intents, TemporalEvaluationWorkflowVerifier(env.client), source.service
        )
        # Queue names are read from the actual production Workflow/activity contracts.
        from gridcrew_contracts.evaluation_workflow import (
            EVALUATION_QUEUE,
            EVALUATION_WORKFLOW_QUEUE,
            evaluation_workflow_id,
        )

        async with (
            Worker(
                env.client, task_queue=EVALUATION_WORKFLOW_QUEUE, workflows=[EvaluationWorkflow]
            ),
            Worker(
                env.client,
                task_queue=EVALUATION_QUEUE,
                activities=[handlers.observe, handlers.close, handlers.save],
            ),
        ):
            original = await TemporalEvaluationWorkflowClient(env.client).start_or_find(
                source.intent
            )
            handle = env.client.get_workflow_handle(
                evaluation_workflow_id(
                    source.intent.reference.tenant_id, source.intent.reference.run_id
                ),
                run_id=original.first_run_id,
            )
            async with env.time_skipping_unlocked():  # type: ignore[attr-defined]
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=60)
            history = await handle.fetch_history()
            assert attempts == [1, 2, 3] and not source.f.x.f.rows.get(EvaluationResult)
            check_raw(history.events, component="Evaluation")
            before = tuple(event.SerializeToString(deterministic=True) for event in history.events)
            await Replayer(
                workflows=[EvaluationWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert attempts == [1, 2, 3]
            assert before == tuple(
                event.SerializeToString(deterministic=True) for event in history.events
            )


@pytest.mark.parametrize("permanent", [False, True])
async def test_native_publication_terminal_error_preserves_retry_flag_and_no_publication(
    monkeypatch: pytest.MonkeyPatch,
    permanent: bool,
) -> None:
    source = PublicationFixture(monkeypatch, passed=True)
    operation = await source.prepare()
    stored = await source.store.get(source.subject.tenant_id, operation.reference.operation_id)
    assert stored is not None
    attempts: list[int] = []

    async def fail(*args: Any) -> Any:
        attempts.append(activity.info().attempt)
        if permanent:
            raise ApplicationError(PRIVATE, {"api_key": PRIVATE}, type=PRIVATE, non_retryable=True)
        raise RuntimeError(PRIVATE)

    monkeypatch.setattr(source.service, "execute", fail)
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=SERVER
    ) as env:
        from gridcrew_contracts.employee_publications import (
            PUBLICATION_QUEUE,
            PUBLICATION_WORKFLOW_QUEUE,
            publication_workflow_id,
        )

        handlers = EmployeePublicationActivities(
            SqlPublicationWorkflowIntents(source.sessions, source.store),
            TemporalPublicationWorkflowVerifier(env.client),
            source.service,
        )
        async with (
            Worker(
                env.client,
                task_queue=PUBLICATION_WORKFLOW_QUEUE,
                workflows=[EmployeePublicationWorkflow],
            ),
            Worker(env.client, task_queue=PUBLICATION_QUEUE, activities=[handlers.publish]),
        ):
            original = await TemporalPublicationWorkflowClient(env.client).start_or_find(stored)
            handle = env.client.get_workflow_handle(
                publication_workflow_id(
                    operation.reference.tenant_id, operation.reference.operation_id
                ),
                run_id=original.first_run_id,
            )
            async with env.time_skipping_unlocked():  # type: ignore[attr-defined]
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=45)
            history = await handle.fetch_history()
            expected = [1] if permanent else [1, 2, 3]
            assert attempts == expected
            check_raw(history.events, component="Publication")
            assert source.count("employee_release_publications") == 0
            assert source.count("evaluation_gate_decisions") == 0
            before = tuple(event.SerializeToString(deterministic=True) for event in history.events)
            await Replayer(
                workflows=[EmployeePublicationWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert attempts == expected
            assert before == tuple(
                event.SerializeToString(deterministic=True) for event in history.events
            )
