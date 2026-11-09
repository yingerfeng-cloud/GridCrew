"""Real native Activity/Graph/retry/Replay with explicit SQL/token/service and HTTP doubles."""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from temporalio import activity, workflow
from temporalio.client import Client, WorkflowFailureError
from temporalio.common import RetryPolicy
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from datetime import timedelta

    from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
    from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
    from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
    from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
    from gridcrew_contracts.model_execution import ModelActivityAdmission, ModelExecutionBinding
    from gridcrew_persistence.model_execution import SqlTaskExecutionProof
    from gridcrew_temporal_workflows import DATA_CONVERTER
    from gridcrew_temporal_workflows.model_execution import (
        COGNITIVE_ACTIVITY_NAME,
        COGNITIVE_TASK_QUEUE,
        MODEL_ADMISSION_QUERY,
        TemporalModelExecutionVerifier,
    )
    from gridcrew_worker_agent.cognition import CognitiveActivities

    from tests.fixtures.m3_cognition_journal import SoftwareCognitionJournal
    from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture
    from tests.fixtures.m3_model_repairs import RepairFixture

QUEUE = "gridcrew.software.cognitive.workflow"
BUILD = "gridcrew.software.cognitive-host-v1"


@pytest.fixture
def temporal_test_server_cache() -> str:
    cache = Path(".tools/temporal-test-server").resolve()
    cache.mkdir(parents=True, exist_ok=True)
    return str(cache)


@workflow.defn(name="GridCrewSoftwareCognitiveHostWorkflow")
class CognitiveProbeWorkflow:
    @workflow.run
    async def run(self, request: ModelCallInputs | ModelCallRequest) -> CognitiveStepResult:
        self._request = request
        result = await workflow.execute_activity(
            COGNITIVE_ACTIVITY_NAME,
            request,
            result_type=CognitiveStepResult,
            activity_id="cognitive-step",
            task_queue=COGNITIVE_TASK_QUEUE,
            start_to_close_timeout=timedelta(seconds=30),
            schedule_to_close_timeout=timedelta(seconds=60),
            heartbeat_timeout=timedelta(seconds=10),
            retry_policy=RetryPolicy(maximum_attempts=2, initial_interval=timedelta(seconds=10)),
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


class NativeModels:
    def __init__(self, client: Client, fixture: CognitiveInvocationFixture) -> None:
        self.client, self.fixture = client, fixture
        self.retry_once = False
        self.persisted = asyncio.Event()
        self.reconstruct = False
        self.reconstructed_send: AsyncMock | None = None
        self.attempts: list[int] = []

    async def invoke(self, request: ModelCallRequest) -> ModelInvocationReference:
        info, f = activity.info(), self.fixture
        assert info.workflow_id and info.workflow_run_id and info.workflow_type
        self.attempts.append(info.attempt)
        f.chain.namespace, f.chain.workflow_id = self.client.namespace, info.workflow_id
        f.chain.current_run_id, f.run.run_id = info.workflow_run_id, info.workflow_run_id
        f.chain.workflow_type, f.chain.task_queue = info.workflow_type, QUEUE
        f.chain.worker_build_id, f.run.worker_build_id = BUILD, BUILD
        verifier = TemporalModelExecutionVerifier(self.client)
        f.producer._execution = SqlTaskExecutionProof(verifier)
        f.d.checker._native = verifier
        await verifier.verify(
            ModelExecutionBinding(
                namespace=self.client.namespace,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
                run_generation=1,
                workflow_type=info.workflow_type,
                workflow_task_queue=QUEUE,
                workflow_build_id=BUILD,
            ),
            request,
        )
        gateway = f.gateway
        if self.reconstruct:
            gateway, inventory, send = f.restarted_reader()
            assert not inventory.calls_enabled and not inventory.authorized_configuration
            assert inventory.binding_id != f.prepared.target.credential_binding_id
            self.reconstructed_send = send
        fact = await gateway.invoke(request)
        self.persisted.set()
        if self.retry_once and info.attempt == 1:
            raise RuntimeError("private synthetic failure after persisted model response")
        return fact


class NativePreparation:
    """Explicit funding double, with real SDK input proof and no fabricated preflight UUID."""

    def __init__(self, client: Client, fixture: CognitiveInvocationFixture) -> None:
        self.client, self.fixture, self.checks = client, fixture, 0

    async def prepare(self, inputs: ModelCallInputs) -> ModelCallRequest:
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id and info.workflow_type
        await TemporalModelExecutionVerifier(self.client).verify_inputs(
            ModelExecutionBinding(
                namespace=self.client.namespace,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
                run_generation=1,
                workflow_type=info.workflow_type,
                workflow_task_queue=QUEUE,
                workflow_build_id=BUILD,
            ),
            inputs,
        )
        self.checks += 1
        return self.fixture.prepared.request


@pytest.mark.parametrize("unfunded", [False, True])
async def test_native_cognitive_retry_reuses_response_and_replay_performs_no_gateway_io(
    monkeypatch: pytest.MonkeyPatch,
    temporal_test_server_cache: str,
    unfunded: bool,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=temporal_test_server_cache,
    ) as env:
        models = NativeModels(env.client, f)
        models.retry_once = True
        preparation = NativePreparation(env.client, f)
        host = CognitiveActivities(
            BoundedCognitiveRuntime(models, f.producer),
            preparation,
            journal=SoftwareCognitionJournal(),
        )
        async with (
            Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[CognitiveProbeWorkflow],
                build_id=BUILD,
            ),
            Worker(
                env.client,
                task_queue=COGNITIVE_TASK_QUEUE,
                activities=[host.step],
                max_concurrent_activities=2,
                max_heartbeat_throttle_interval=timedelta(milliseconds=50),
            ),
        ):
            handle = await env.client.start_workflow(
                CognitiveProbeWorkflow.run,
                ModelCallInputs.model_validate(
                    f.prepared.request.model_dump(
                        exclude={"call_key", "request_hash", "budget_reservation_id"}
                    )
                )
                if unfunded
                else f.prepared.request,
                id="cognitive-" + uuid4().hex,
                task_queue=QUEUE,
            )
            result = await asyncio.wait_for(handle.result(), timeout=10)
            assert result.decision is not None and result.decision.result == "checked_candidate"
            assert models.attempts == [1, 2] and f.posts == 1 and f.call.attempt_count == 1
            history = await handle.fetch_history()
            text = history.to_json()
            assert "private synthetic failure" not in text and "goal_summary" not in text
            assert preparation.checks == (2 if unfunded else 0)
            if unfunded:
                assert "budget_reservation_id" not in text
        before = (f.posts, len(f.receipts), len(f.evidence))
        await Replayer(
            workflows=[CognitiveProbeWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert (f.posts, len(f.receipts), len(f.evidence)) == before
    await f.http.aclose()


@pytest.mark.integration
async def test_native_worker_replacement_reuses_response_with_no_current_model_credentials(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Real server/SDK Worker replacement; SQL/counter/HTTP are still explicit doubles."""
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    f = CognitiveInvocationFixture(monkeypatch)
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER,
        dev_server_existing_path=str(cli),
        dev_server_database_filename=str(tmp_path / "temporal.sqlite"),
        namespace="m3-reuse-" + uuid4().hex,
        ip="127.0.0.1",
        ui=False,
    ) as env:
        first = NativeModels(env.client, f)
        first.retry_once = True
        original = CognitiveActivities(
            BoundedCognitiveRuntime(first, f.producer), journal=SoftwareCognitionJournal()
        )
        async with (
            Worker(
                env.client,
                task_queue=QUEUE,
                workflows=[CognitiveProbeWorkflow],
                build_id=BUILD,
            ),
            Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[original.step]),
        ):
            handle = await env.client.start_workflow(
                CognitiveProbeWorkflow.run,
                f.prepared.request,
                id="cognitive-replace-" + uuid4().hex,
                task_queue=QUEUE,
            )
            await asyncio.wait_for(first.persisted.wait(), timeout=5)
        # The original SDK Workers have shut down. Services/pollers are new instances;
        # facts intentionally remain in explicit SQL/blob doubles, not a native PG claim.
        replacement = NativeModels(env.client, f)
        replacement.reconstruct = True
        restarted = CognitiveActivities(
            BoundedCognitiveRuntime(replacement, f.producer), journal=SoftwareCognitionJournal()
        )
        async with (
            Worker(
                env.client, task_queue=QUEUE, workflows=[CognitiveProbeWorkflow], build_id=BUILD
            ),
            Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[restarted.step]),
        ):
            result = await asyncio.wait_for(handle.result(), timeout=25)
            assert result.decision is not None and result.decision.result == "checked_candidate"
            assert first.attempts == [1] and replacement.attempts == [2]
            assert f.posts == 1 and f.call.attempt_count == 1 and len(f.receipts) == 1
            assert replacement.reconstructed_send is not None
            replacement.reconstructed_send.assert_not_awaited()
            history = await handle.fetch_history()
        before = f.posts, len(f.receipts), len(f.evidence)
        await Replayer(
            workflows=[CognitiveProbeWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert (f.posts, len(f.receipts), len(f.evidence)) == before
    await f.http.aclose()


async def test_native_cancellation_retains_unknown_send_without_decision_or_second_request(
    monkeypatch: pytest.MonkeyPatch,
    temporal_test_server_cache: str,
) -> None:
    import httpx

    f = CognitiveInvocationFixture(monkeypatch)
    started = asyncio.Event()

    async def wait_reply(_: httpx.Request) -> httpx.Response:
        f.posts += 1
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("cancelled HTTP exchange cannot return a response")

    f.sender._transport._transport = httpx.MockTransport(wait_reply)  # type: ignore[attr-defined]
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=temporal_test_server_cache,
    ) as env:
        models = NativeModels(env.client, f)
        host = CognitiveActivities(
            BoundedCognitiveRuntime(models, f.producer), journal=SoftwareCognitionJournal()
        )
        async with (
            Worker(
                env.client, task_queue=QUEUE, workflows=[CognitiveProbeWorkflow], build_id=BUILD
            ),
            Worker(
                env.client,
                task_queue=COGNITIVE_TASK_QUEUE,
                activities=[host.step],
                max_heartbeat_throttle_interval=timedelta(milliseconds=50),
            ),
        ):
            handle = await env.client.start_workflow(
                CognitiveProbeWorkflow.run,
                f.prepared.request,
                id="cognitive-cancel-" + uuid4().hex,
                task_queue=QUEUE,
            )
            await asyncio.wait_for(started.wait(), timeout=5)
            await handle.cancel()
            with pytest.raises(WorkflowFailureError):
                await asyncio.wait_for(handle.result(), timeout=10)
            assert f.posts == 1 and f.call.state == "unknown" and len(f.receipts) == 1
            assert not any(
                row.source_kind == "agent_decision_validation_v1" for row in f.evidence.values()
            )
    await f.http.aclose()


class NativeRepairModels(NativeModels):
    def __init__(self, client: Client, fixture: RepairFixture, fail_after_repair: bool) -> None:
        super().__init__(client, fixture)
        self.fail_after_repair = fail_after_repair
        self.repair_attempts: list[int] = []

    async def invoke(self, request: ModelCallRequest) -> ModelInvocationReference:
        self.fixture.execution._native = TemporalModelExecutionVerifier(self.client)
        return await super().invoke(request)

    async def repair(
        self,
        request: ModelCallRequest,
        original: ModelInvocationReference,
        source: AgentDecisionEvidenceReference,
    ) -> ModelInvocationReference | None:
        self.repair_attempts.append(activity.info().attempt)
        result = await self.fixture.gateway.repair(request, original, source)
        if self.fail_after_repair and activity.info().attempt == 1:
            raise RuntimeError("software failure after committed repair response")
        return result


@pytest.mark.parametrize("fail_after_repair", [False, True])
async def test_native_structured_repair_retry_and_replay_keep_original_lineage(
    monkeypatch: pytest.MonkeyPatch,
    temporal_test_server_cache: str,
    fail_after_repair: bool,
    tmp_path: Path,
) -> None:
    from workers.agent.tests.test_cognition_repair_window_native import RepairWindowWorkflow

    f = RepairFixture(monkeypatch)
    try:
        async with await WorkflowEnvironment.start_time_skipping(
            data_converter=DATA_CONVERTER,
            download_dest_dir=temporal_test_server_cache,
        ) as env:
            models = NativeRepairModels(env.client, f, fail_after_repair)
            host = CognitiveActivities(
                BoundedCognitiveRuntime(models, f.producer, repairs=models),
                journal=SoftwareCognitionJournal(),
            )
            with env.auto_time_skipping_disabled():
                async with (
                    Worker(
                        env.client,
                        task_queue=QUEUE,
                        workflows=[RepairWindowWorkflow],
                        build_id=BUILD,
                    ),
                    Worker(
                        env.client,
                        task_queue=COGNITIVE_TASK_QUEUE,
                        activities=[host.step],
                    ),
                ):
                    handle = await env.client.start_workflow(
                        RepairWindowWorkflow.run,
                        f.prepared.request,
                        id=f"software-structural-repair-{uuid4()}",
                        task_queue=QUEUE,
                    )
                    result = await asyncio.wait_for(handle.result(), timeout=30)
                    assert result.decision is not None
                    assert result.decision.result == "checked_candidate"
                    assert result.invocation.repair_source is not None
                    assert result.invocation.repair_source.result == "invalid"
                    assert models.attempts == ([1, 2] if fail_after_repair else [1])
                    assert (
                        models.repair_attempts == [1] and f.posts == 2 and f.call.attempt_count == 2
                    )
                    assert f.native_checks == 0 and f.d.native_calls == 0
                    history = await handle.fetch_history()
            raw = history.to_json()
            assert "not_an_agent_decision" not in raw and "goal_summary" not in raw
            await asyncio.to_thread(
                (tmp_path / f"native-repair-v2-{int(fail_after_repair)}.json").write_text, raw
            )
            forbidden = AsyncMock(side_effect=AssertionError("Replay must never request models"))
            monkeypatch.setattr(f.gateway, "invoke", forbidden)
            monkeypatch.setattr(f.gateway, "repair", forbidden)
            await Replayer(
                workflows=[RepairWindowWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            forbidden.assert_not_awaited()
            assert f.posts == 2
    finally:
        await f.http.aclose()


async def test_original_short_native_probe_cannot_authorize_a_new_model_send(
    monkeypatch: pytest.MonkeyPatch,
    temporal_test_server_cache: str,
    tmp_path: Path,
) -> None:
    """The original 30/60 Workflow and its Replay commands stay unchanged."""
    f = RepairFixture(monkeypatch)
    try:
        async with await WorkflowEnvironment.start_time_skipping(
            data_converter=DATA_CONVERTER,
            download_dest_dir=temporal_test_server_cache,
        ) as env:
            models = NativeRepairModels(env.client, f, False)
            handler = CognitiveActivities(
                BoundedCognitiveRuntime(models, f.producer, repairs=models),
                journal=SoftwareCognitionJournal(),
            )
            with env.auto_time_skipping_disabled():
                async with (
                    Worker(
                        env.client,
                        task_queue=QUEUE,
                        workflows=[CognitiveProbeWorkflow],
                        build_id=BUILD,
                    ),
                    Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[handler.step]),
                ):
                    handle = await env.client.start_workflow(
                        CognitiveProbeWorkflow.run,
                        f.prepared.request,
                        id="software-short-native-send-refused-" + uuid4().hex,
                        task_queue=QUEUE,
                    )
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), timeout=10)
                    assert f.posts == 0 and not f.receipts
                    assert models.attempts == [1] and not models.repair_attempts
                    history = await handle.fetch_history()
            await asyncio.to_thread(
                (tmp_path / "short-native-send-refused-history.json").write_text,
                history.to_json(),
            )
            forbidden = AsyncMock(side_effect=AssertionError("Replay cannot request models"))
            monkeypatch.setattr(f.gateway, "invoke", forbidden)
            monkeypatch.setattr(f.gateway, "repair", forbidden)
            await Replayer(
                workflows=[CognitiveProbeWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            forbidden.assert_not_awaited()
    finally:
        await f.http.aclose()
