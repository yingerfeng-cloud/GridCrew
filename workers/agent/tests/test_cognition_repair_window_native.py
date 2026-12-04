"""Actual 90/180 SDK retry and Replay; SQL, HTTP replies and account proofs are doubles.

The first synthetic response takes 21 real seconds. Its structural repair must
defer before claim and reuse that response on native attempt two, without sending
the original input again. This does not claim a real provider or acceptance run.
"""

from temporalio import workflow

with workflow.unsafe.imports_passed_through():
    import asyncio
    from datetime import timedelta
    from pathlib import Path
    from unittest.mock import AsyncMock
    from uuid import uuid4

    import httpx
    import pytest
    from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
    from gridcrew_contracts.cognition import CognitiveStepResult
    from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
    from gridcrew_contracts.model_execution import ModelActivityAdmission
    from gridcrew_contracts.model_repairs import REPAIR_KIND
    from gridcrew_model_gateway.http_transport import HttpModelTransport
    from gridcrew_temporal_workflows import DATA_CONVERTER
    from gridcrew_temporal_workflows.model_execution import (
        COGNITIVE_ACTIVITY_NAME,
        COGNITIVE_TASK_QUEUE,
        MODEL_ADMISSION_QUERY,
    )
    from gridcrew_worker_agent.cognition import CognitiveActivities
    from temporalio.common import RetryPolicy
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from tests.fixtures.m3_cognition_journal import SoftwareCognitionJournal
    from tests.fixtures.m3_model_repairs import RepairFixture
    from workers.agent.tests.test_cognition_native import (
        BUILD,
        QUEUE,
        NativeRepairModels,
    )


@workflow.defn(name="GridCrewSoftwareCognitiveRepairWindowWorkflow")
class RepairWindowWorkflow:
    @workflow.run
    async def run(self, request: ModelCallRequest) -> CognitiveStepResult:
        self._request = request
        result = await workflow.execute_activity(
            COGNITIVE_ACTIVITY_NAME,
            request,
            result_type=CognitiveStepResult,
            activity_id="cognitive-step",
            task_queue=COGNITIVE_TASK_QUEUE,
            start_to_close_timeout=timedelta(seconds=90),
            schedule_to_close_timeout=timedelta(seconds=180),
            heartbeat_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(maximum_attempts=2),
            cancellation_type=workflow.ActivityCancellationType.WAIT_CANCELLATION_COMPLETED,
        )
        return CognitiveStepResult.model_validate(result)

    @workflow.query(name=MODEL_ADMISSION_QUERY)
    def admission(self) -> ModelActivityAdmission:
        return ModelActivityAdmission(
            phase="model_step",
            inputs=ModelCallInputs.model_validate(
                self._request.model_dump(
                    exclude={"call_key", "request_hash", "budget_reservation_id"}
                )
            ),
            activity_id="cognitive-step",
            workflow_build_id=BUILD,
            cancel_requested=False,
        )


async def test_real_native_retry_repairs_slow_received_response_without_resending_original(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f = RepairFixture(monkeypatch)
    first_received = asyncio.Event()

    async def slow_reply(request: httpx.Request) -> httpx.Response:
        response = await f.reply(request)
        if f.posts == 1:
            await asyncio.sleep(21)
            first_received.set()
        return response

    f.sender._transport = HttpModelTransport(transport=httpx.MockTransport(slow_reply))
    cache = await asyncio.to_thread(Path(".tools/temporal-test-server").resolve)
    try:
        async with await WorkflowEnvironment.start_time_skipping(
            data_converter=DATA_CONVERTER, download_dest_dir=str(cache)
        ) as env:
            models = NativeRepairModels(env.client, f, False)
            handler = CognitiveActivities(
                BoundedCognitiveRuntime(models, f.producer, repairs=models),
                journal=SoftwareCognitionJournal(),
            )
            # SDK clocks must be compared with the same wall-clock progression.
            with env.auto_time_skipping_disabled():
                async with (
                    Worker(
                        env.client,
                        task_queue=QUEUE,
                        workflows=[RepairWindowWorkflow],
                        build_id=BUILD,
                    ),
                    Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[handler.step]),
                ):
                    handle = await env.client.start_workflow(
                        RepairWindowWorkflow.run,
                        f.prepared.request,
                        id="software-native-repair-window-" + uuid4().hex,
                        task_queue=QUEUE,
                    )
                    result = await asyncio.wait_for(handle.result(), timeout=55)
                    assert first_received.is_set()
                    assert result.decision is not None
                    assert result.decision.result == "checked_candidate"
                    assert result.invocation.repair_source is not None
                    assert models.attempts == [1, 2] and models.repair_attempts == [1, 2]
                    assert f.posts == 2 and f.call.attempt_count == 2
                    assert len(f.payloads[0]["messages"]) == 2
                    assert len(f.payloads[1]["messages"]) == 3
                    assert f.payloads[0]["messages"] == f.payloads[1]["messages"][:2]
                    assert (
                        len([e for e in f.evidence.values() if e.source_kind == REPAIR_KIND]) == 1
                    )
                    assert result.invocation.repair_source.receipt_id == f.receipts[0].id
                    history = await handle.fetch_history()
            raw = history.to_json()
            assert "not_an_agent_decision" not in raw and "goal_summary" not in raw
            await asyncio.to_thread(
                (tmp_path / "cognition-repair-window-history.json").write_text, raw
            )
            forbidden = AsyncMock(side_effect=AssertionError("Replay cannot request models"))
            monkeypatch.setattr(f.gateway, "invoke", forbidden)
            monkeypatch.setattr(f.gateway, "repair", forbidden)
            await Replayer(
                workflows=[RepairWindowWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            forbidden.assert_not_awaited()
            assert f.posts == 2
    finally:
        await f.http.aclose()
