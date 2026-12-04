"""Actual plan host/SDK retries and Replay over an explicitly failing SQL port."""

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    import asyncio
    from datetime import timedelta
    from pathlib import Path
    from typing import cast
    from uuid import uuid4

    import pytest
    from gridcrew_application import AuthorizationDenied
    from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentPlan
    from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
    from gridcrew_temporal_workflows import DATA_CONVERTER
    from gridcrew_temporal_workflows.constants import TASK_CONTROL_TASK_QUEUE
    from gridcrew_temporal_workflows.task_agent import LOAD_PLAN
    from gridcrew_worker_tool.task_agent_activities import TaskAgentPlanActivities
    from temporalio import activity
    from temporalio.client import WorkflowFailureError
    from temporalio.common import RetryPolicy
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
    from tests.fixtures.m3_task_plan import plan_request

SERVER = str(Path(".tools/temporal-test-server/temporal-test-server-sdk-python-1.30.0").absolute())
PRIVATE = "synthetic-private-native-plan-read-error"


@workflow.defn(name="M3PlanReadFailureProbe")
class PlanReadProbe:
    @workflow.run
    async def run(self, request: TaskAgentDecisionRequest) -> None:
        await workflow.execute_activity(
            LOAD_PLAN,
            request,
            task_queue=TASK_CONTROL_TASK_QUEUE,
            start_to_close_timeout=timedelta(seconds=15),
            schedule_to_close_timeout=timedelta(seconds=60),
            heartbeat_timeout=timedelta(seconds=5),
            retry_policy=RetryPolicy(
                initial_interval=timedelta(milliseconds=10),
                maximum_interval=timedelta(milliseconds=10),
                maximum_attempts=3,
            ),
        )


@pytest.mark.parametrize("permanent", [False, True])
async def test_actual_plan_host_native_failure_is_fixed_and_replays_without_another_call(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    permanent: bool,
) -> None:
    # The input references come from actual local software source producers.
    # No real model, DB, original runtime, IAM grant or provider is involved.
    f = AgentEvidenceFixture(monkeypatch)
    receipt = await f.capture_receipt()
    decision = await f.producer.record(f.prepared.request, f.call.id, receipt)
    from gridcrew_contracts.gateways import ModelCallInputs

    inputs = ModelCallInputs.model_validate(
        f.prepared.request.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
    )
    request = plan_request(inputs, decision.evidence, f.call.request_hash)
    attempts: list[int] = []
    started = asyncio.Event()

    class Port:
        async def read(
            self,
            value: TaskAgentDecisionRequest,
            *,
            native_activity_id: str | None = None,
        ) -> TaskAgentPlan:
            assert value == request and native_activity_id == activity.info().activity_id
            attempts.append(activity.info().attempt)
            started.set()
            if permanent:
                raise AuthorizationDenied(PRIVATE)
            raise RuntimeError(PRIVATE)

    handlers = TaskAgentPlanActivities(cast(SqlTaskAgentPlanReader, Port()))
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=SERVER
    ) as env:
        queue = "plan-read-probe-" + uuid4().hex
        async with (
            Worker(env.client, task_queue=queue, workflows=[PlanReadProbe]),
            Worker(env.client, task_queue=TASK_CONTROL_TASK_QUEUE, activities=[handlers.load_plan]),
        ):
            handle = await env.client.start_workflow(
                PlanReadProbe.run, request, id="plan-read-failure-" + uuid4().hex, task_queue=queue
            )
            await asyncio.wait_for(started.wait(), timeout=10)
            # The SDK result handle unlocks this clock once. Nesting an explicit
            # unlock raced failure completion and unbalanced the test server lock.
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(handle.result(), timeout=45)
            history = await handle.fetch_history()
            expected = [1] if permanent else [1, 2, 3]
            assert attempts == expected
            failures = [
                event.activity_task_failed_event_attributes.failure
                for event in history.events
                if event.HasField("activity_task_failed_event_attributes")
            ]
            assert len(failures) == 1 and not failures[0].HasField("cause")
            assert failures[0].application_failure_info.non_retryable is permanent
            raw = tuple(e.SerializeToString(deterministic=True) for e in history.events)
            assert all(PRIVATE.encode() not in value for value in raw)
            (tmp_path / f"plan-read-failure-{permanent}.json").write_text(history.to_json())
            await Replayer(
                workflows=[PlanReadProbe], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert attempts == expected and raw == tuple(
                e.SerializeToString(deterministic=True) for e in history.events
            )
