"""Actual cognition host/SDK fault probes over explicit runtime/journal software ports.

No model, SQL, IAM, provider, or product Task acceptance is claimed. The first beat
uses the SDK; the owned pulse then fails after the runtime begins. The complete
History is retained, including normal SDK Workflow/Activity failure wrappers.
"""

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    import asyncio
    from datetime import timedelta
    from pathlib import Path
    from typing import cast
    from uuid import UUID, uuid4

    import pytest
    from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
    from gridcrew_application import AuthorizationDenied
    from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
    from gridcrew_contracts.gateways import ModelCallRequest
    from gridcrew_temporal_workflows import DATA_CONVERTER
    from gridcrew_temporal_workflows.model_execution import (
        COGNITIVE_ACTIVITY_NAME,
        COGNITIVE_TASK_QUEUE,
    )
    from gridcrew_worker_agent.cognition import CognitiveActivities
    from temporalio import activity
    from temporalio.client import WorkflowFailureError
    from temporalio.common import RetryPolicy
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from tests.fixtures.m3_agent_decisions import DecisionFixture
    from tests.fixtures.m3_cognition_journal import SoftwareCognitionJournal

SERVER = str(Path(".tools/temporal-test-server/temporal-test-server-sdk-python-1.30.0").absolute())
PRIVATE_PULSE = "synthetic-private-cognition-native-pulse-error"
PRIVATE_MAIN = "synthetic-private-cognition-native-main-error"


@workflow.defn(name="M3CognitionFailureProbe")
class CognitionFailureProbe:
    @workflow.run
    async def run(self, request: ModelCallRequest) -> CognitiveStepResult:
        result = await workflow.execute_activity(
            COGNITIVE_ACTIVITY_NAME,
            request,
            result_type=CognitiveStepResult,
            task_queue=COGNITIVE_TASK_QUEUE,
            start_to_close_timeout=timedelta(seconds=90),
            schedule_to_close_timeout=timedelta(seconds=180),
            heartbeat_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(
                maximum_attempts=2,
                initial_interval=timedelta(milliseconds=10),
                maximum_interval=timedelta(milliseconds=10),
            ),
        )
        return CognitiveStepResult.model_validate(result)


@pytest.mark.parametrize("main_rejection", [False, True])
async def test_real_cognition_pulse_failure_preserves_primary_error_and_replays_without_io(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    main_rejection: bool,
) -> None:
    attempts: list[int] = []
    initial_beats: list[int] = []
    actual_pulses: list[int] = []
    started = asyncio.Event()
    active_pulse: asyncio.Event | None = None
    real_heartbeat = activity.heartbeat

    def beat(*details: object) -> None:
        if not activity.in_activity() or activity.info().activity_type != COGNITIVE_ACTIVITY_NAME:
            real_heartbeat(*details)
            return
        info = activity.info()
        assert details == ({"phase": "bounded_cognition", "attempt": info.attempt},)
        if active_pulse is None:
            initial_beats.append(info.attempt)
            real_heartbeat(*details)
            return
        actual_pulses.append(info.attempt)
        active_pulse.set()
        raise RuntimeError(PRIVATE_PULSE)

    class RuntimePort:
        async def run(self, request: ModelCallRequest) -> CognitiveStepResult:
            nonlocal active_pulse
            attempts.append(activity.info().attempt)
            pulse = asyncio.Event()
            active_pulse = pulse
            started.set()
            try:
                async with asyncio.timeout(5):
                    await pulse.wait()
                if main_rejection:
                    raise AuthorizationDenied(PRIVATE_MAIN)
                return CognitiveStepResult(
                    invocation=ModelInvocationReference(
                        call_id=UUID(int=3),
                        request_hash=request.request_hash,
                        state="unknown",
                        reason_code="model.reconciliation_required",
                    )
                )
            finally:
                active_pulse = None

    monkeypatch.setattr(activity, "heartbeat", beat)
    journal = SoftwareCognitionJournal()
    handler = CognitiveActivities(cast(BoundedCognitiveRuntime, RuntimePort()), journal=journal)
    request = DecisionFixture().m.request
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, test_server_existing_path=SERVER
    ) as env:
        queue = "cognition-failure-probe-" + uuid4().hex
        async with (
            Worker(env.client, task_queue=queue, workflows=[CognitionFailureProbe]),
            Worker(
                env.client,
                task_queue=COGNITIVE_TASK_QUEUE,
                activities=[handler.step],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
        ):
            handle = await env.client.start_workflow(
                CognitionFailureProbe.run,
                request,
                id="cognition-failure-" + uuid4().hex,
                task_queue=queue,
            )
            await asyncio.wait_for(started.wait(), timeout=10)
            # SDK handle.result owns the time-skipping unlock; do not unlock a
            # second time or advance over an Activity that has not started.
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(handle.result(), timeout=45)
            history = await handle.fetch_history()
            expected_attempts = [1] if main_rejection else [1, 2]
            assert attempts == initial_beats == actual_pulses == expected_attempts
            assert len(journal.records) == (0 if main_rejection else 2)
            scheduled = next(
                e.activity_task_scheduled_event_attributes
                for e in history.events
                if e.HasField("activity_task_scheduled_event_attributes")
            )
            for index, (original, funded, returned, activity_id, attempt) in enumerate(
                journal.records, start=1
            ):
                assert original == request and funded == request
                assert returned.invocation.state == "unknown" and returned.decision is None
                assert activity_id == scheduled.activity_id and attempt == index
            failures = [
                e.activity_task_failed_event_attributes.failure
                for e in history.events
                if e.HasField("activity_task_failed_event_attributes")
            ]
            assert len(failures) == 1
            failure = failures[0]
            assert failure.application_failure_info.type == "GridCrewCognitiveDependency"
            assert failure.application_failure_info.non_retryable is main_rejection
            assert not failure.HasField("cause")
            raw = tuple(e.SerializeToString(deterministic=True) for e in history.events)
            assert all(
                PRIVATE_PULSE.encode() not in entry and PRIVATE_MAIN.encode() not in entry
                for entry in raw
            )
            (tmp_path / f"cognition-failure-{main_rejection}.json").write_text(history.to_json())
            before = (
                tuple(attempts),
                tuple(initial_beats),
                tuple(actual_pulses),
                tuple(journal.records),
            )
            await Replayer(
                workflows=[CognitionFailureProbe], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert before == (
                tuple(attempts),
                tuple(initial_beats),
                tuple(actual_pulses),
                tuple(journal.records),
            )
            assert raw == tuple(e.SerializeToString(deterministic=True) for e in history.events)
