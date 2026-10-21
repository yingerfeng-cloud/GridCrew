"""Real local Temporal Schedule RPCs; SQL/IAM/publication are explicit software ports."""

import asyncio
import json
import os
from contextlib import AsyncExitStack, suppress
from datetime import timedelta
from pathlib import Path

import pytest
from gridcrew_application import TaskService
from gridcrew_application.formal_schedule_occurrences import (
    FormalScheduleOccurrence,
    FormalScheduleOccurrenceService,
)
from gridcrew_contracts import StartScheduleOccurrenceInput
from gridcrew_contracts.formal_schedules import ReviseFormalScheduleRequest
from gridcrew_dispatcher.schedule_client import TemporalScheduleClient
from gridcrew_dispatcher.schedule_dispatch import (
    ScheduleCreateDispatchService,
    ScheduleStateDispatchService,
)
from gridcrew_persistence.formal_schedule_occurrences import SqlFormalScheduleOccurrences
from gridcrew_persistence.formal_task_sources import read_formal_task_binding
from gridcrew_persistence.model_budget_models import ModelBudgetTaskBinding
from gridcrew_persistence.models import ScheduleOccurrence, Task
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
from sqlalchemy import select
from temporalio.api.enums.v1 import EventType
from temporalio.api.workflowservice.v1 import GetSystemInfoRequest
from temporalio.client import WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.test_m3_formal_schedule_controls import ControlFixture

pytestmark = pytest.mark.integration


def native_paths(tmp_path: Path) -> tuple[str, Path]:
    binary = os.environ.get("GRIDCREW_TEMPORAL_DEV_SERVER")
    assert binary and Path(binary).is_file(), "Requires the existing locked Temporal CLI"
    evidence = Path(os.environ.get("GRIDCREW_SCHEDULE_NATIVE_EVIDENCE", str(tmp_path)))
    evidence.mkdir(parents=True, exist_ok=True)
    assert not (evidence / "native-results.json").exists()
    return binary, evidence


async def test_real_schedule_retry_gray_and_explicit_revision_keep_original_tasks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary, evidence = native_paths(tmp_path)
    f = ControlFixture(monkeypatch)
    await f.activate()
    initial = await f.schedule_request()
    configured = await f.schedules.create(f.subject, initial, "real-local-schedule")
    schedule_id = configured.document.schedule_id
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER,
        dev_server_existing_path=binary,
        ip="127.0.0.1",
        ui=False,
        runtime=safe_temporal_runtime(),
        dev_server_log_format="json",
        dev_server_log_level="warn",
    ) as env:
        server = await env.client.workflow_service.get_system_info(GetSystemInfoRequest())
        assert server.server_version == "1.31.2"
        native_client = TemporalScheduleClient(env.client)
        creates = ScheduleCreateDispatchService(
            f.iam.authorization,
            f.control,
            native_client,
            batch_size=10,
            lease_duration=timedelta(seconds=30),
            formal=f.scope,
        )
        tasks = SqlTaskStore(f.sessions)
        schedules = SqlScheduleStore(f.sessions)
        states = ScheduleStateDispatchService(
            f.iam.authorization,
            f.control,
            schedules,
            tasks,
            native_client,
            environment="test",
            batch_size=10,
            lease_duration=timedelta(seconds=30),
            formal=f.scope,
        )
        occurrence_service = FormalScheduleOccurrenceService(
            f.formal,
            SqlFormalScheduleOccurrences(f.sessions, f.iam.authorization),
            TemporalScheduleOccurrenceVerifier(env.client),
        )
        results: asyncio.Queue[FormalScheduleOccurrence] = asyncio.Queue()
        attempts: list[FormalScheduleOccurrence] = []
        reads: list[int] = []
        requests: list[StartScheduleOccurrenceInput] = []
        original = occurrence_service.start

        async def lose_first_reply(
            request: StartScheduleOccurrenceInput,
            *,
            activity_id: str,
            trace_parent: str | None = None,
        ) -> FormalScheduleOccurrence:
            result = await original(request, activity_id=activity_id, trace_parent=trace_parent)
            attempts.append(result)
            reads.append(f.bytes.reads)
            requests.append(request)
            if len(attempts) == 1:
                f.denied_by_actor[f.scheduler] = {"task:create"}
                raise RuntimeError("Injected Activity reply loss after the actual Task commit")
            results.put_nowait(result)
            return result

        monkeypatch.setattr(occurrence_service, "start", lose_first_reply)
        activities = ScheduleControlActivities(
            schedules,
            tasks,
            TaskService(f.iam.authorization, tasks, environment="test"),
            env.client,
            formal=occurrence_service,
        )
        temporal_id = await occurrence_service.store.temporal_identity(
            f.subject.tenant_id, schedule_id
        )
        histories: list[str] = []
        created: list[FormalScheduleOccurrence] = []

        async def trigger(key: str) -> FormalScheduleOccurrence:
            current = await f.management.get_schedule(f.subject, schedule_id)
            await f.management.request_trigger(
                f.subject,
                schedule_id,
                expected_version=current.version,
                reason="合成原生触发验证",
                idempotency_key=key,
            )
            dispatched = await states.run_once("native-local-control")
            assert dispatched.acknowledged == 1, dispatched
            result = await asyncio.wait_for(results.get(), timeout=45)
            created.append(result)
            assert result.origin.trigger_kind == "manual"
            handle = env.client.get_workflow_handle(
                result.origin.workflow_id, run_id=result.origin.run_id
            )
            # The service callback precedes the Activity completion RPC. Observe
            # that actual server receipt before closing this owned test wrapper.
            async with asyncio.timeout(15):
                while True:
                    observed = await handle.fetch_history()
                    starts = {
                        e.event_id
                        for e in observed.events
                        if e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_SCHEDULED
                        and e.activity_task_scheduled_event_attributes.activity_id
                        == "start-formal-occurrence"
                    }
                    if any(
                        e.event_type == EventType.EVENT_TYPE_ACTIVITY_TASK_COMPLETED
                        and e.activity_task_completed_event_attributes.scheduled_event_id in starts
                        for e in observed.events
                    ):
                        break
                    await asyncio.sleep(0.1)
            await handle.terminate("Owned Schedule test wrapper cleanup; Task not executed")
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(handle.result(), timeout=15)
            history = await handle.fetch_history()
            name = f"native-revision-{result.origin.revision}-{len(created)}.json"
            await asyncio.to_thread((evidence / name).write_text, history.to_json())
            histories.append(name)
            await Replayer(workflows=[ScheduledEmployeeWorkflow]).replay_workflow(history)
            return result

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
            try:
                assert (await creates.run_once("native-local-create")).acknowledged == 1
                first = await trigger("native-first")
                assert len(attempts) == 2 and attempts[0] == attempts[1]
                assert reads[0] == reads[1]
                f.denied_by_actor[f.scheduler] = set()
                await f.governance.change(
                    f.subject,
                    f.employee,
                    "rollout",
                    await f.activation_request(spaces=(f.spaces[0],), left=False),
                    expected_version=2,
                    key="native-gray",
                )
                second = await trigger("native-old-revision-after-gray")
                assert second.task.id != first.task.id
                assert second.task.employee_release_id == first.task.employee_release_id
                next_task = await f.formal_request(key=initial.task.business_key)
                current = await f.management.get_schedule(f.subject, schedule_id)
                await f.schedules.revise(
                    f.subject,
                    schedule_id,
                    ReviseFormalScheduleRequest(
                        expected_version=current.version, spec=initial.spec, task=next_task
                    ),
                    "native-explicit-revision",
                )
                assert (await states.run_once("native-local-revision")).acknowledged == 1
                third = await trigger("native-new-revision")
                assert third.task.id not in {first.task.id, second.task.id}
                assert third.task.employee_release_id == next_task.employee_release_id
                assert third.origin.revision == 2
                async with f.sessions() as session:
                    occurrences = list((await session.scalars(select(ScheduleOccurrence))).all())
                    assert len(occurrences) == 3
                    rounds = []
                    for result in created:
                        task = await session.get(Task, result.task.id)
                        assert task is not None
                        await read_formal_task_binding(session, task)
                        budget = await session.get(
                            ModelBudgetTaskBinding, (f.subject.tenant_id, task.id)
                        )
                        assert budget is not None
                        rounds.append(budget.round_account_id)
                    assert len(set(rounds)) == 1
                await asyncio.to_thread(
                    (evidence / "native-results.json").write_text,
                    json.dumps(
                        {
                            "server_version": server.server_version,
                            "namespace": env.client.namespace,
                            "schedule_id": str(schedule_id),
                            "temporal_schedule_id": temporal_id,
                            "attempt_count": len(attempts),
                            "occurrence_count": len(created),
                            "strict_replay_histories": histories,
                            "origins": [c.origin.model_dump(mode="json") for c in created],
                            "tasks": [str(c.task.id) for c in created],
                            "database_iam_publication": "software ports",
                            "task_execution_model_postgresql_browser": "not exercised",
                        },
                        indent=2,
                    )
                    + "\n",
                )
            finally:
                for result in attempts:
                    with suppress(Exception):
                        handle = env.client.get_workflow_handle(
                            result.origin.workflow_id, run_id=result.origin.run_id
                        )
                        history = await handle.fetch_history()
                        await asyncio.to_thread(
                            (
                                evidence / (result.origin.run_id + "-cleanup-history.json")
                            ).write_text,
                            history.to_json(),
                        )
                        await handle.terminate("Owned native Schedule test cleanup")
                with suppress(Exception):
                    await env.client.get_schedule_handle(temporal_id).delete()
