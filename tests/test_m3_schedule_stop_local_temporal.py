"""Actual owned Temporal control/Activity/Replay; SQL/IAM/publication are software ports."""

import asyncio
import json
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

import pytest
from gridcrew_application import TaskService
from gridcrew_application.formal_schedule_occurrences import FormalScheduleOccurrenceService
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_persistence.formal_schedule_occurrences import SqlFormalScheduleOccurrences
from gridcrew_persistence.model_budget_models import ModelBudgetTaskBinding
from gridcrew_persistence.models import ScheduleOccurrence, Task, TemporalDispatchRecord
from gridcrew_persistence.schedules import SqlScheduleStore
from gridcrew_persistence.tasks import SqlTaskStore
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
    ScheduledEmployeeWorkflow,
)
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from gridcrew_temporal_workflows.schedule_execution import TemporalScheduleOccurrenceVerifier
from gridcrew_worker_tool.schedule_activities import ScheduleControlActivities
from sqlalchemy import func, select
from temporalio.api.enums.v1 import EventType
from temporalio.api.workflowservice.v1 import GetSystemInfoRequest
from temporalio.client import ScheduleActionExecutionStartWorkflow, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.test_m3_formal_schedule_controls import ControlFixture
from tests.test_m3_formal_schedule_local_temporal import native_paths

pytestmark = pytest.mark.integration


async def test_real_unknown_trigger_pause_and_late_activity_leave_zero_new_task_facts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary, evidence_root = native_paths(tmp_path)
    evidence = evidence_root / "stop"
    evidence.mkdir()
    f = ControlFixture(monkeypatch)
    await f.activate()
    created = await f.schedules.create(f.subject, await f.schedule_request(), "native-stop-create")
    identity = created.document.schedule_id
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER,
        dev_server_existing_path=binary,
        ip="127.0.0.1",
        ui=False,
        runtime=safe_temporal_runtime(),
        dev_server_log_format="json",
        dev_server_log_level="warn",
    ) as env:
        version = await env.client.workflow_service.get_system_info(GetSystemInfoRequest())
        assert version.server_version == "1.31.2"
        native = TemporalScheduleClient(env.client)
        f.creates._client = f.states._client = native
        assert (await f.creates.run_once("native-stop-worker")).acknowledged == 1
        await f.management.request_state_control(
            f.subject,
            identity,
            operation="enable",
            expected_version=1,
            reason="合成原生启用",
            idempotency_key="native-stop-enable",
        )
        assert (await f.states.run_once("native-stop-worker")).acknowledged == 1
        trigger = await f.management.request_trigger(
            f.subject,
            identity,
            expected_version=2,
            reason="合成停止前原触发",
            idempotency_key="native-stop-trigger",
        )
        calls = 0
        original = native.trigger

        async def lose_reply(**args: Any) -> None:
            nonlocal calls
            calls += 1
            await original(**args)
            raise TimeoutError("Injected original native trigger acknowledgement loss")

        monkeypatch.setattr(native, "trigger", lose_reply)
        assert (await f.states.run_once("native-stop-worker")).outcome_unknown == 1
        stopped = await f.management.request_state_control(
            f.subject,
            identity,
            operation="pause",
            expected_version=2,
            reason="合成未决触发下立即停止",
            idempotency_key="native-stop-pause",
        )
        f.make_available(trigger.command_id)
        result = await f.states.run_once("native-stop-worker")
        assert result.acknowledged == 2 and calls == 1, result
        binding = await f.management.get_schedule(f.subject, identity)
        assert (binding.status, binding.version) == ("paused", 3)
        handle = env.client.get_schedule_handle(binding.temporal_schedule_id)
        assert (await handle.describe()).schedule.state.paused
        async with asyncio.timeout(15):
            while True:
                actions = (await handle.describe()).info.recent_actions
                if actions:
                    break
                await asyncio.sleep(0.1)
        action = actions[0].action
        assert isinstance(action, ScheduleActionExecutionStartWorkflow)
        workflow = env.client.get_workflow_handle(
            action.workflow_id, run_id=action.first_execution_run_id
        )
        schedules, tasks = SqlScheduleStore(f.sessions), SqlTaskStore(f.sessions)
        formal = FormalScheduleOccurrenceService(
            f.formal,
            SqlFormalScheduleOccurrences(f.sessions, f.iam.authorization),
            TemporalScheduleOccurrenceVerifier(env.client),
        )
        activities = ScheduleControlActivities(
            schedules,
            tasks,
            TaskService(f.iam.authorization, tasks, environment="test"),
            env.client,
            formal=formal,
        )
        async with f.sessions() as session:
            before = {
                model.__tablename__: await session.scalar(select(func.count()).select_from(model))
                for model in (Task, ScheduleOccurrence, ModelBudgetTaskBinding)
            }
        async with AsyncExitStack() as stack:
            await stack.enter_async_context(
                Worker(
                    env.client,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                    workflows=[ScheduledEmployeeWorkflow],
                )
            )
            await stack.enter_async_context(
                Worker(
                    env.client,
                    task_queue=TASK_CONTROL_TASK_QUEUE,
                    activities=[activities.start_occurrence, activities.check_task],
                )
            )
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(workflow.result(), timeout=30)
        history = await workflow.fetch_history()
        failures = [
            e for e in history.events if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_FAILED
        ]
        assert len(failures) == 1
        application = failures[
            0
        ].activity_task_failed_event_attributes.failure.application_failure_info
        assert application.type == "InvalidMutation" and application.non_retryable
        assert history.events[-1].event_type == EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED
        (evidence / "native-stopped-occurrence.json").write_text(history.to_json())
        await Replayer(workflows=[ScheduledEmployeeWorkflow]).replay_workflow(history)
        async with f.sessions() as session:
            counts = {
                model.__tablename__: await session.scalar(select(func.count()).select_from(model))
                for model in (Task, ScheduleOccurrence, ModelBudgetTaskBinding)
            }
            assert counts == before
            delta = {}
            for key, after in counts.items():
                prior = before[key]
                assert after is not None and prior is not None
                delta[key] = after - prior
            assert all(value == 0 for value in delta.values())
            originals = list(
                (
                    await session.scalars(
                        select(TemporalDispatchRecord).where(
                            TemporalDispatchRecord.command_id.in_(
                                (trigger.command_id, stopped.command_id)
                            ),
                        )
                    )
                ).all()
            )
            assert len(originals) == 2 and all(row.status == "acknowledged" for row in originals)
        (evidence / "native-results.json").write_text(
            json.dumps(
                {
                    "server_version": version.server_version,
                    "namespace": env.client.namespace,
                    "temporal_schedule_id": binding.temporal_schedule_id,
                    "workflow_id": action.workflow_id,
                    "run_id": action.first_execution_run_id,
                    "original_trigger_attempts": calls,
                    "trigger_command_id": str(trigger.command_id),
                    "stop_command_id": str(stopped.command_id),
                    "binding_status": binding.status,
                    "native_paused": True,
                    "activity_failure_type": application.type,
                    "strict_replays": 1,
                    "new_task_budget_occurrence_facts": delta,
                    "facts_before": before,
                    "facts_after": counts,
                    "sql_iam_publication_inputs": "software ports; no source permission withdrawn",
                    "task_model_postgresql_docker_browser_preview": "not exercised",
                },
                indent=2,
            )
            + "\n"
        )
        await handle.delete()
