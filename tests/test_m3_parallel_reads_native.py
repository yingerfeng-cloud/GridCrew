"""Real SDK read-DAG/native proof probes; synthetic receipts, no model/PG/tool acceptance."""

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal
from uuid import uuid4

import pytest
from temporalio import activity, workflow
from temporalio.client import Client, WorkflowFailureError, WorkflowQueryFailedError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from gridcrew_contracts.assembly import AssetVersionContract, FrozenContract, PayloadReference
    from gridcrew_contracts.model_execution import (
        ModelExecutionBinding,
        ModelExecutionProofRejected,
    )
    from gridcrew_contracts.task_agent import (
        READ_EXECUTION_PROFILE,
        TaskAgentDecisionRequest,
        TaskAgentPlan,
        TaskAgentReceipt,
        TaskAgentStep,
        TaskAgentStepAdmission,
        TaskAgentStepRequest,
    )
    from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow
    from gridcrew_temporal_workflows.constants import (
        TASK_TOOL_TASK_QUEUE,
        TASK_WORKFLOW_BUILD,
        TASK_WORKFLOW_NAME,
        TASK_WORKFLOW_TASK_QUEUE,
    )
    from gridcrew_temporal_workflows.task_agent import (
        EXECUTE_STEP,
        STEP_ADMISSION_QUERY_V2,
        TaskAgentQueryState,
        _step_options,
    )
    from gridcrew_temporal_workflows.task_agent_execution import TemporalTaskAgentStepVerifier
    from gridcrew_temporal_workflows.task_agent_reads import execute_steps

    from tests.fixtures.m3_model_call_inputs import inputs
    from tests.fixtures.m3_task_plan import plan_request


class Probe(FrozenContract):
    decision: TaskAgentDecisionRequest
    plan: TaskAgentPlan
    parallel: bool = True
    scenario: Literal["overlap", "cancel", "fail", "tamper"] = "overlap"


@workflow.defn(name=TASK_WORKFLOW_NAME)
class ReadDAGProbe:
    @workflow.run
    async def run(self, request: Probe) -> tuple[str, ...]:
        self._phase = "executing_agent_capability"
        self._closing = False
        self._agent_query = TaskAgentQueryState()
        try:
            receipts = await execute_steps(
                request.decision,
                request.plan,
                None,
                request.decision.inputs.deadline,
                self._agent_query,
                allow_parallel=request.parallel,
                options=_step_options,
            )
            return tuple(receipts)
        finally:
            self._phase = "closed"
            self._closing = True

    @workflow.query(name=STEP_ADMISSION_QUERY_V2)
    def admission(self, activity_id: str) -> TaskAgentStepAdmission:
        # Exercise the production Task kernel's query, rather than a test copy.
        return DigitalEmployeeTaskWorkflow.agent_step_admission_v2(self, activity_id)  # type: ignore[arg-type]


class Steps:
    def __init__(self, client: Client, scenario: str, group: int) -> None:
        self.client, self.scenario, self.group = client, scenario, group
        self.active = self.maximum = 0
        self.started: list[str] = []
        self.finished: list[str] = []
        self.cancelled: list[str] = []
        self.dependencies: dict[str, tuple[str, ...]] = {}
        self.entered, self.release = asyncio.Event(), asyncio.Event()

    @activity.defn(name=EXECUTE_STEP)
    async def step(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id and info.workflow_type
        binding = ModelExecutionBinding(
            namespace=self.client.namespace,
            workflow_id=info.workflow_id,
            run_id=info.workflow_run_id,
            run_generation=request.decision.inputs.context.run_generation,
            workflow_type=info.workflow_type,
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id=TASK_WORKFLOW_BUILD,
        )
        verifier = TemporalTaskAgentStepVerifier(self.client)
        activity.heartbeat()
        await verifier.verify(binding, request)
        if self.scenario == "tamper":
            changed = request.model_copy(
                update={"step": request.step.model_copy(update={"step_key": "foreign"})}
            )
            with pytest.raises(ModelExecutionProofRejected):
                await verifier.verify(binding, changed)
            raise ApplicationError("Software forged-step probe rejected", non_retryable=True)
        key = request.step.step_key
        self.active += 1
        self.maximum = max(self.maximum, self.active)
        self.started.append(key)
        self.dependencies[key] = tuple(r.step_key for r in request.dependencies)
        if len(self.started) >= self.group:
            self.release.set()
            self.entered.set()
        try:
            await asyncio.wait_for(self.release.wait(), timeout=5)
            if self.scenario == "fail" and key == "r0":
                raise ApplicationError("Software one-branch failure", non_retryable=True)
            if self.scenario in {"cancel", "fail"}:
                while not activity.is_cancelled():
                    activity.heartbeat()
                    try:
                        await asyncio.wait_for(activity.wait_for_cancelled(), timeout=0.05)
                    except TimeoutError:
                        pass
                raise asyncio.CancelledError()
            await asyncio.sleep(0.01)
            # A fresh exact admission remains available despite concurrent sibling completion.
            await verifier.verify(binding, request)
            self.finished.append(key)
            return TaskAgentReceipt(
                execution_id=uuid4(),
                step_key=key,
                capability=request.step.capability,
                output=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="b" * 64),
                evidence_id=uuid4(),
                evidence_checksum="c" * 64,
                tool_operations=request.step.tool_operations,
            )
        except asyncio.CancelledError:
            self.cancelled.append(key)
            raise
        finally:
            self.active -= 1


def probe(
    *,
    size: int = 5,
    hint: bool = True,
    parallel: bool = True,
    scenario: Literal["overlap", "cancel", "fail", "tamper"] = "overlap",
    dag: bool = False,
) -> Probe:
    source = inputs().model_copy(update={"deadline": datetime.now(UTC) + timedelta(seconds=120)})
    decision = plan_request(source).model_copy(
        update={"read_execution_profile": READ_EXECUTION_PROFILE}
    )
    cap = AssetVersionContract(
        kind="skill", scope=source.context.scope, object_id=uuid4(), version=1, checksum="d" * 64
    )
    steps = tuple(
        TaskAgentStep(
            step_key=f"r{i}",
            capability=cap,
            tool_operations=0,
            depends_on=("r0",) if dag and i == 2 else ("r1", "r2") if dag and i == 3 else (),
        )
        for i in range(size)
    )
    assert decision.cognition.decision is not None
    plan = TaskAgentPlan(
        decision=decision.cognition.decision,
        disposition="execute",
        requires_approval=False,
        steps=steps,
        read_execution_profile=READ_EXECUTION_PROFILE if hint else None,
    )
    return Probe(decision=decision, plan=plan, parallel=parallel, scenario=scenario)


@pytest.fixture
def temporal_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


@pytest.mark.parametrize(
    "mode", ["four_bounded", "dag", "no_hint", "forced_serial", "cancel", "fail", "tamper"]
)
async def test_native_read_dag_keeps_exact_step_proofs_order_and_cancellation(
    mode: Literal["four_bounded", "dag", "no_hint", "forced_serial", "cancel", "fail", "tamper"],
    temporal_cache: str,
) -> None:
    scenario: Literal["overlap", "cancel", "fail", "tamper"] = "overlap"
    if mode == "cancel":
        scenario = "cancel"
    elif mode == "fail":
        scenario = "fail"
    elif mode == "tamper":
        scenario = "tamper"
    request = probe(
        size=4
        if mode == "dag"
        else 3
        if mode in {"cancel", "fail"}
        else 1
        if mode == "tamper"
        else 5,
        hint=mode != "no_hint",
        parallel=mode != "forced_serial",
        dag=mode == "dag",
        scenario=scenario,
    )
    group = (
        2
        if mode == "dag"
        else 3
        if mode in {"cancel", "fail"}
        else 1
        if mode in {"no_hint", "forced_serial", "tamper"}
        else 4
    )
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=temporal_cache,
    ) as env:
        steps = Steps(env.client, request.scenario, group)
        async with (
            Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[ReadDAGProbe],
                build_id=TASK_WORKFLOW_BUILD,
            ),
            Worker(
                env.client,
                task_queue=TASK_TOOL_TASK_QUEUE,
                activities=[steps.step],
                max_concurrent_activities=4,
            ),
        ):
            handle = await env.client.start_workflow(
                ReadDAGProbe.run,
                request,
                id="read-dag-" + uuid4().hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            if mode == "cancel":
                await asyncio.wait_for(steps.entered.wait(), timeout=10)
                with pytest.raises(WorkflowQueryFailedError):
                    await handle.query(STEP_ADMISSION_QUERY_V2, "not-an-active-step")
                await handle.cancel()
            if mode in {"cancel", "fail", "tamper"}:
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=20)
                assert steps.finished == [] and steps.active == 0
                if mode != "tamper":
                    assert len(steps.cancelled) == (3 if mode == "cancel" else 2)
                assert not (await handle.describe()).raw_description.pending_activities
            else:
                result = await asyncio.wait_for(handle.result(), timeout=20)
                assert result == tuple(f"r{i}" for i in range(len(request.plan.steps)))
                assert steps.maximum == group
                assert steps.active == 0 and len(steps.finished) == len(request.plan.steps)
                if mode == "dag":
                    assert steps.dependencies["r2"] == ("r0",)
                    assert steps.dependencies["r3"] == ("r1", "r2")
                count = len(steps.started)
                await Replayer(
                    workflows=[ReadDAGProbe], data_converter=DATA_CONVERTER
                ).replay_workflow(await handle.fetch_history())
                assert len(steps.started) == count
