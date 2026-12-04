"""Real original Task wait/Update/restart/resume/Replay; business infrastructure is doubled.

Opening and input command/acceptance use actual stores over explicit SQL/IAM/blob
doubles. Revision preparation, cognition, capability and delivery are bounded ports;
this is not real PostgreSQL, provider or full product acceptance.
"""

import asyncio
import os
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import OpenWorkflowExecution, WorkflowCloseReceipt
from gridcrew_contracts import (
    CommandProcessingResult,
    CompensateTaskResult,
    InputCommandMessage,
    InspectTaskArtifactResult,
    OpenInputRequestInput,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.cognition import CognitiveStepResult
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget, NativeRunRegistrationFact
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_checkpoint import TaskAgentCheckpointRequest
from gridcrew_contracts.task_agent_continuation import TaskAgentContinuation
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_contracts.task_agent_resume import TaskAgentResumeRequest
from gridcrew_persistence import SqlTemporalDispatchStore
from gridcrew_temporal_workflows import DATA_CONVERTER, DigitalEmployeeTaskWorkflow, task_agent
from gridcrew_temporal_workflows.constants import (
    TASK_ACCEPT_INPUT_ACTIVITY_NAME,
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_REGISTER_RUN_ACTIVITY_NAME,
    TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from gridcrew_temporal_workflows.history import verify_continuation_histories
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentCheckpointVerifier,
    TemporalTaskAgentInputOpenVerifier,
    TemporalTaskAgentRestoreVerifier,
    TemporalTaskAgentResumeVerifier,
)
from gridcrew_worker_tool.task_runs import TaskRunActivities
from temporalio import activity, workflow
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

with workflow.unsafe.imports_passed_through():
    from gridcrew_persistence.models import (
        InputRequest,
        WorkflowExecutionChain,
        WorkflowExecutionRun,
    )

    from tests.fixtures.m3_task_input_opening import InputOpeningFixture
    from tests.fixtures.m3_task_plan import plan_request

BUILD = "gridcrew-m2-file-verifier-v1"


@pytest.fixture
def wait_temporal_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


class WaitPorts:
    def __init__(self, client: Client, source: InputOpeningFixture, early: bool) -> None:
        self.client, self.f, self.early = client, source, early
        self.opened, self.release_response = asyncio.Event(), asyncio.Event()
        self.inputs: list[ModelCallInputs] = []
        self.resume_frames: list[TaskAgentResumeRequest] = []
        self.steps = self.deliveries = self.records = self.cleanups = 0
        self.tamper = False

    @activity.defn(name=TASK_PREPARE_ACTIVITY_NAME)
    async def prepare(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        activity.heartbeat()
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id
        f = self.f
        chain, run = f.rows[WorkflowExecutionChain][0], f.rows[WorkflowExecutionRun][0]
        chain.namespace, chain.workflow_id, chain.current_run_id = (
            info.namespace,
            info.workflow_id,
            info.workflow_run_id,
        )
        chain.worker_build_id = run.worker_build_id = BUILD
        run.run_id = info.workflow_run_id
        f.binding = ModelExecutionBinding(
            namespace=info.namespace,
            workflow_id=info.workflow_id,
            run_id=info.workflow_run_id,
            run_generation=1,
            workflow_type=info.workflow_type or "",
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id=BUILD,
        )
        f.opener._native = TemporalTaskAgentInputOpenVerifier(self.client)
        bootstrap = TaskAgentBootstrap(
            inputs=f.decision.inputs,
            capabilities=tuple(
                n.descriptor.reference
                for n in f.d.m.release.dependency_manifest.nodes
                if n.descriptor.reference.kind in {"skill", "tool"}
            ),
        )
        return PrepareTaskActivityResult(
            task_id=f.task.id,
            input_digest=f.task.input_digest,
            employee_release_checksum=f.decision.inputs.context.release.checksum,
            input_count=2,
            requester_principal_id=f.subject.principal_id,
            agent=bootstrap,
        )

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def model(self, inputs: ModelCallInputs) -> CognitiveStepResult:
        activity.heartbeat()
        self.inputs.append(inputs)
        return (
            self.f.decision.cognition
            if inputs.context.input_revision == 1
            else plan_request(inputs).cognition
        )

    @activity.defn(name=task_agent.LOAD_PLAN)
    async def plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        activity.heartbeat()
        if request.inputs.context.input_revision == 1:
            # The native Workflow selects the read protocol; keep the fixture's
            # expected source exact for every other field before binding it.
            assert request.model_copy(
                update={"read_execution_profile": None}
            ) == self.f.decision.model_copy(update={"read_execution_profile": None})
            self.f.decision = request
            self.f.open_request = self.f.open_request.model_copy(update={"decision": request})
            return self.f.plan
        assert request.cognition.decision is not None
        return self.f.plan.model_copy(
            update={
                "decision": request.cognition.decision,
                "disposition": "execute",
                "input_requirements": None,
            }
        )

    @activity.defn(name=task_agent.OPEN_INPUT)
    async def open(self, request: TaskAgentInputOpenRequest) -> OpenInputRequestInput:
        activity.heartbeat()
        result = await self.f.opener.open(request)
        self.opened.set()
        if self.early:
            await asyncio.wait_for(self.release_response.wait(), timeout=8)
        return result

    @activity.defn(name=TASK_ACCEPT_INPUT_ACTIVITY_NAME)
    async def accept(self, request: InputCommandMessage) -> CommandProcessingResult:
        activity.heartbeat()
        return await self.f.acceptance.accept(
            request, workflow_id=self.f.binding.workflow_id, run_id=self.f.binding.run_id
        )

    @activity.defn(name=TASK_TIMEOUT_INPUT_ACTIVITY_NAME)
    async def timeout(self, request: OpenInputRequestInput) -> OpenInputRequestInput:
        activity.heartbeat()
        return await self.f.acceptance.timeout(
            request, workflow_id=self.f.binding.workflow_id, run_id=self.f.binding.run_id
        )

    @activity.defn(name=task_agent.RESUME_INPUT)
    async def resume(self, request: TaskAgentResumeRequest) -> TaskAgentBootstrap:
        activity.heartbeat()
        if self.tamper:
            request = request.model_copy(
                update={"request": request.request.model_copy(update={"trace_id": "b" * 32})}
            )
        await TemporalTaskAgentResumeVerifier(self.client).verify(self.f.binding, request)
        self.resume_frames.append(request)
        old, c = request.previous, request.previous.inputs.context
        inputs = ModelCallInputs.model_validate(
            {
                **old.inputs.model_dump(),
                "context": {
                    **c.model_dump(),
                    "input_revision": c.input_revision + 1,
                    "input_digest": request.revision.input_digest,
                    "logical_step": f"input-plan-{c.input_revision + 1}",
                },
                "deadline": request.deadline,
            }
        )
        result = old.model_copy(
            update={
                "inputs": inputs,
                "max_automatic_seconds": (request.remaining_microseconds + 999_999) // 1_000_000,
            }
        )
        request.validate_bootstrap(result)
        return result

    @activity.defn(name=task_agent.EXECUTE_STEP)
    async def step(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        activity.heartbeat()
        assert request.decision.inputs.context.input_revision == 2
        self.steps += 1
        return TaskAgentReceipt(
            execution_id=uuid4(),
            step_key=request.step.step_key,
            capability=request.step.capability,
            output=self.f.artifact,
            evidence_id=uuid4(),
            evidence_checksum="e" * 64,
            tool_operations=request.step.tool_operations,
        )

    @activity.defn(name=task_agent.DELIVER)
    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        activity.heartbeat()
        self.deliveries += 1
        ref = self.f.artifact
        return InspectTaskArtifactResult(
            task_id=self.f.task.id,
            source_artifact_id=ref.artifact_id,
            source_artifact_version=ref.artifact_version,
            source_checksum=ref.checksum,
            output_artifact_id=uuid4(),
            output_artifact_version=1,
            output_checksum="f" * 64,
            evidence_id=uuid4(),
            byte_count=1,
            content_summary={"kind": "software-port-double"},
            operation_id=uuid4(),
        )

    @activity.defn(name=task_agent.RECORD_RESULT)
    async def record(self, request: RecordTaskResultInput) -> PrepareTaskActivityResult:
        activity.heartbeat()
        self.records += 1
        return PrepareTaskActivityResult(
            task_id=self.f.task.id,
            input_digest=self.inputs[-1].context.input_digest,
            employee_release_checksum=self.inputs[-1].context.release.checksum,
            input_count=2,
        )

    @activity.defn(name=task_agent.COMPENSATE)
    async def cleanup(self, request: TaskWorkflowInput) -> CompensateTaskResult:
        activity.heartbeat()
        self.cleanups += 1
        for row in self.f.rows.get(InputRequest, []):
            if row.close_reason is None:
                row.close_reason, row.closed_at = "cancelled", datetime.now(UTC)
        return CompensateTaskResult(
            task_id=request.task_id,
            original_operation_id=uuid4(),
            compensation_operation_id=uuid4(),
            outcome="no_delivery",
            output_artifact_id=None,
            evidence_id=None,
        )


class ContinuePorts(WaitPorts):
    """Preparation and SQL mirrors remain explicit ports; native proof uses the real SDK."""

    def __init__(
        self, client: Client, source: InputOpeningFixture, cancel_registration: bool
    ) -> None:
        super().__init__(client, source, True)
        self.checkpoints: list[TaskAgentCheckpointRequest] = []
        self.references: list[TaskAgentContinuation] = []
        self.registrations: list[tuple[OpenWorkflowExecution, WorkflowCloseReceipt]] = []
        self.restores: list[TaskWorkflowInput] = []
        self.restore_started, self.release_restore = asyncio.Event(), asyncio.Event()
        self.register_started = asyncio.Event()
        self.register_calls = 0
        self.cancel_registration = cancel_registration
        self.registration = TaskRunActivities(cast(SqlTemporalDispatchStore, self), client)

    @activity.defn(name=task_agent.CHECKPOINT)
    async def checkpoint(self, request: TaskAgentCheckpointRequest) -> TaskAgentContinuation:
        activity.heartbeat()
        await TemporalTaskAgentCheckpointVerifier(self.client).verify(self.f.binding, request)
        self.checkpoints.append(request)
        b = request.bootstrap
        # Explicit preparation-port receipt, not a claimed database preparation SHA.
        reference = TaskAgentContinuation(
            run_generation=request.request.run_generation + 1,
            parent_run_id=activity.info().workflow_run_id or "",
            preparation_operation_id=uuid4(),
            preparation_checksum="a" * 64,
            input_revision=b.inputs.context.input_revision,
            input_digest=b.inputs.context.input_digest,
            deadline=b.inputs.deadline,
        )
        self.references.append(reference)
        return reference

    @activity.defn(name=TASK_REGISTER_RUN_ACTIVITY_NAME)
    async def register(self, request: TaskWorkflowInput) -> None:
        activity.heartbeat()
        self.register_calls += 1
        self.register_started.set()
        if self.cancel_registration and self.register_calls == 1:
            while True:
                activity.heartbeat()
                await asyncio.sleep(0.02)
        await self.registration.register_continued_run(request)

    async def record_continuation(
        self,
        execution: OpenWorkflowExecution,
        receipt: WorkflowCloseReceipt,
        *,
        request: TaskWorkflowInput,
    ) -> None:
        assert request.agent_continuation == self.references[-1]
        self.registrations.append((execution, receipt))
        successor = receipt.continued_run
        assert successor is not None
        chain = self.f.rows[WorkflowExecutionChain][0]
        chain.current_generation, chain.current_run_id = (
            receipt.continued_generation,
            successor.run_id,
        )
        self.f.binding = self.f.binding.model_copy(
            update={"run_id": successor.run_id, "run_generation": receipt.continued_generation}
        )

    @activity.defn(name=task_agent.RESTORE)
    async def restore(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        activity.heartbeat()
        await TemporalTaskAgentRestoreVerifier(self.client).verify(self.f.binding, request)
        self.restores.append(request)
        self.restore_started.set()
        await asyncio.wait_for(self.release_restore.wait(), timeout=8)
        b = self.checkpoints[-1].bootstrap
        bootstrap = b.model_copy(
            update={
                "preparation_operation_id": uuid4(),
                "inputs": b.inputs.model_copy(
                    update={
                        "context": b.inputs.context.model_copy(
                            update={"run_generation": request.run_generation}
                        )
                    }
                ),
            }
        )
        return PrepareTaskActivityResult(
            task_id=request.task_id,
            input_digest=bootstrap.inputs.context.input_digest,
            employee_release_checksum=bootstrap.inputs.context.release.checksum,
            input_count=2,
            requester_principal_id=self.f.subject.principal_id,
            agent=bootstrap,
        )


@pytest.mark.integration
@pytest.mark.parametrize(
    "cancel_registration", [False, True], ids=["complete", "cancel-registration"]
)
async def test_Agent_native_ContinueAsNew_preserves_deadline_and_replays_both_runs(
    cancel_registration: bool,
) -> None:
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    inputs = f.decision.inputs.model_copy(
        update={
            "operation": "plan",
            "context": f.decision.inputs.context.model_copy(
                update={"purpose": "evaluation", "logical_step": "initial-plan"}
            ),
        }
    )
    f.decision = plan_request(inputs)
    assert f.decision.cognition.decision is not None
    f.plan = f.plan.model_copy(update={"decision": f.decision.cognition.decision})
    # The SDK's older time-skipping server omits Worker build stamps. The cached
    # CLI server supplies real native stamps; no database service or Docker is used.
    from scripts.prepare_m3_temporal_cli import prepare

    cli = await asyncio.to_thread(prepare, download=False)
    async with await WorkflowEnvironment.start_local(
        data_converter=DATA_CONVERTER,
        dev_server_existing_path=str(cli),
        ui=False,
    ) as env:
        p = ContinuePorts(env.client, f, cancel_registration)
        async with (
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    p.prepare,
                    p.plan,
                    p.open,
                    p.accept,
                    p.timeout,
                    p.resume,
                    p.checkpoint,
                    p.register,
                    p.restore,
                    p.record,
                    p.cleanup,
                ],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[p.model]),
            Worker(env.client, task_queue=TASK_TOOL_TASK_QUEUE, activities=[p.step]),
            Worker(env.client, task_queue=TASK_ARTIFACT_TASK_QUEUE, activities=[p.deliver]),
            Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[DigitalEmployeeTaskWorkflow],
                build_id="software-sdk-worker-distinct-v1",
            ),
        ):
            handle = await env.client.start_workflow(
                DigitalEmployeeTaskWorkflow.run,
                TaskWorkflowInput(
                    tenant_id=f.task.tenant_id,
                    task_id=f.task.id,
                    correlation_id=f.subject.correlation_id,
                    trace_id=f.subject.trace_id,
                ),
                id="input-continue-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            await asyncio.wait_for(p.opened.wait(), timeout=8)
            command = uuid4()
            await f.service.submit_input_revision(
                f.subject,
                task_id=f.task.id,
                round=1,
                command_id=command,
                agent_values=f.values(expected_size_bytes=f.d.m.sources[1].size_bytes),
                reason="Synthetic native continuation input",
            )
            # Reach the real 32-command threshold using distinct native Updates of
            # the same idempotent command while the opening response is held.
            await asyncio.gather(
                *(
                    handle.execute_update(
                        "provide_input",
                        InputCommandMessage(
                            tenant_id=f.task.tenant_id,
                            task_id=f.task.id,
                            command_id=command,
                            round=1,
                        ),
                        result_type=CommandProcessingResult,
                    )
                    for _ in range(32)
                )
            )
            p.release_response.set()
            if cancel_registration:
                await asyncio.wait_for(p.register_started.wait(), timeout=8)
                child_id = (await env.client.get_workflow_handle(handle.id).describe()).run_id
                await env.client.get_workflow_handle(handle.id, run_id=child_id).cancel()
                with pytest.raises(WorkflowFailureError):
                    await asyncio.wait_for(handle.result(), timeout=20)
                assert p.register_calls == 2 and len(p.registrations) == p.cleanups == 1
                assert not p.restores and len(p.inputs) == 1 and p.steps == p.deliveries == 0
            else:
                await asyncio.wait_for(p.restore_started.wait(), timeout=8)
                duplicate = await handle.execute_update(
                    "provide_input",
                    InputCommandMessage(
                        tenant_id=f.task.tenant_id, task_id=f.task.id, command_id=command, round=1
                    ),
                    result_type=CommandProcessingResult,
                )
                assert duplicate.phase == "completed" and duplicate.input_revision is not None
                assert duplicate.input_revision.input_digest == p.references[-1].input_digest
                assert not p.steps and len(p.inputs) == 1
                p.release_restore.set()
                result = await asyncio.wait_for(handle.result(), timeout=15)
                assert result.task_id == f.task.id
                assert len(p.registrations) == len(p.restores) == 1
                assert [i.context.run_generation for i in p.inputs] == [1, 2]
                assert [i.context.input_revision for i in p.inputs] == [1, 2]
                assert (
                    p.inputs[-1].deadline
                    == p.resume_frames[-1].deadline
                    == p.references[-1].deadline
                )
                assert p.steps == p.deliveries == p.records == 1
            parent_id = p.references[-1].parent_run_id
            child_id = p.registrations[-1][1].continued_run.run_id  # type: ignore[union-attr]
            parent = await env.client.get_workflow_handle(
                handle.id, run_id=parent_id
            ).fetch_history()
            child = await env.client.get_workflow_handle(handle.id, run_id=child_id).fetch_history()
            native_reader = TemporalEvaluationHistoryReader(env.client)
            c = p.inputs[0].context
            assert c.scope.organization_id is not None and c.scope.workspace_id is not None
            target = EvaluationNativeTarget(
                tenant_id=c.scope.tenant_id,
                task_id=c.owner_id,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
                execution_principal_id=c.actor_principal_id,
                namespace=env.client.namespace,
                workflow_id=handle.id,
                run_id=parent_id,
                run_generation=1,
                workflow_build_id=BUILD,
                input_digest=c.input_digest,
                release_checksum=c.release.checksum,
            )
            native_parent = await native_reader.read_run(target)
            # The child's input must come from the actual completed parent checkpoint.
            reference = native_parent.continued_agent_continuation
            assert reference is not None and reference == p.references[-1]
            native_child = await native_reader.read_run(
                target.model_copy(
                    update={
                        "run_id": child_id,
                        "run_generation": 2,
                        "parent_run_id": parent_id,
                        "input_digest": reference.input_digest,
                        "input_revision": reference.input_revision,
                    }
                )
            )
            assert native_parent.assessment == native_child.assessment == "not_scored"
            assert native_parent.target.workflow_build_id == BUILD
            assert native_child.target.workflow_build_id == BUILD
            assert native_parent.worker_build_ids == ("software-sdk-worker-distinct-v1",)
            assert native_child.worker_build_ids == ("software-sdk-worker-distinct-v1",)
            assert native_child.started_agent_continuation == reference
            assert native_parent.original_start_input is not None
            assert native_parent.original_start_input.projection_sequence is None
            assert native_parent.original_continued_input == native_child.original_start_input
            assert native_child.original_start_input is not None
            assert native_child.original_start_input.agent_continuation == reference
            assert native_child.original_start_input.projection_sequence is None
            registrations = [
                a
                for a in native_child.activities
                if a.activity_type == TASK_REGISTER_RUN_ACTIVITY_NAME
            ]
            assert registrations
            for registration in registrations:
                assert isinstance(registration.fact, NativeRunRegistrationFact)
                assert registration.fact.request == native_child.original_start_input
                assert registration.fact.result_is_none is (
                    True if registration.state == "completed" else None
                )
            assert (
                await env.client.get_workflow_handle(handle.id, run_id=parent_id).describe()
            ).status == WorkflowExecutionStatus.CONTINUED_AS_NEW
            verified = await verify_continuation_histories(
                parent,
                child,
                workflow_id=handle.id,
                parent_run_id=parent_id,
                run_id=child_id,
                tenant_id=f.task.tenant_id,
                task_id=f.task.id,
            )
            assert (
                verified.run_generation == 2
                and verified.request.agent_continuation == p.references[-1]
            )
            # The carried reference must equal the actual completed checkpoint Activity.
            altered = deepcopy(parent)
            for e in altered.events:
                if e.HasField("activity_task_completed_event_attributes"):
                    e.activity_task_completed_event_attributes.result.Clear()
            with pytest.raises((ValueError, TypeError)):
                await verify_continuation_histories(
                    altered,
                    child,
                    workflow_id=handle.id,
                    parent_run_id=parent_id,
                    run_id=child_id,
                    tenant_id=f.task.tenant_id,
                    task_id=f.task.id,
                )
        before = len(p.inputs), p.steps, p.deliveries, p.records, p.cleanups, len(p.restores)
        for history in (parent, child):
            await Replayer(
                workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
            ).replay_workflow(history)
            assert "value_json" not in history.to_json()
        assert before == (
            len(p.inputs),
            p.steps,
            p.deliveries,
            p.records,
            p.cleanups,
            len(p.restores),
        )
        destination = os.environ.get("GRIDCREW_M3_CAN_HISTORY_DIR")
        if destination:

            def save() -> None:
                directory = Path(destination)
                directory.mkdir(parents=True, exist_ok=True)
                case = "cancel_registration" if cancel_registration else "complete"
                for label, history in (("parent", parent), ("child", child)):
                    (directory / f"{case}_{label}.json").write_text(history.to_json())
                for label, source in (("parent", native_parent), ("child", native_child)):
                    (directory / f"{case}_{label}_source.json").write_text(
                        source.model_dump_json(indent=2) + "\n"
                    )

            await asyncio.to_thread(save)


@pytest.mark.parametrize(
    "mode",
    [
        "early",
        "restart",
        pytest.param("cancel", marks=pytest.mark.integration),
        "timeout",
        "tampered_resume",
    ],
)
async def test_original_Task_input_wait_update_resume_and_strict_replay(
    mode: str, wait_temporal_cache: str
) -> None:
    f = await InputOpeningFixture().initialize("expected_size_bytes")
    # Correct the structural fixture to the actual manifest purpose before scheduling.
    inputs = f.decision.inputs.model_copy(
        update={
            "operation": "plan",
            "context": f.decision.inputs.context.model_copy(
                update={"purpose": "evaluation", "logical_step": "initial-plan"}
            ),
        }
    )
    f.decision = plan_request(inputs)
    assert f.decision.cognition.decision is not None
    f.plan = f.plan.model_copy(update={"decision": f.decision.cognition.decision})
    if mode == "cancel":
        # Keep the early Activity-completion/cancel race, using the actual server.
        # The older SDK test server emitted ACTIVITY_UNKNOWN in the full regression.
        from scripts.prepare_m3_temporal_cli import prepare

        cli = await asyncio.to_thread(prepare, download=False)
        environment = await WorkflowEnvironment.start_local(
            data_converter=DATA_CONVERTER, dev_server_existing_path=str(cli), ui=False
        )
    else:
        environment = await WorkflowEnvironment.start_time_skipping(
            data_converter=DATA_CONVERTER, download_dest_dir=wait_temporal_cache
        )
    async with environment as env:
        p = WaitPorts(env.client, f, mode == "early")
        p.tamper = mode == "tampered_resume"
        async with (
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    p.prepare,
                    p.plan,
                    p.open,
                    p.accept,
                    p.timeout,
                    p.resume,
                    p.record,
                    p.cleanup,
                ],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(env.client, task_queue=COGNITIVE_TASK_QUEUE, activities=[p.model]),
            Worker(env.client, task_queue=TASK_TOOL_TASK_QUEUE, activities=[p.step]),
            Worker(env.client, task_queue=TASK_ARTIFACT_TASK_QUEUE, activities=[p.deliver]),
        ):
            worker = Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[DigitalEmployeeTaskWorkflow],
                build_id="software-sdk-worker-distinct-v1",
            )
            await worker.__aenter__()
            try:
                handle = await env.client.start_workflow(
                    DigitalEmployeeTaskWorkflow.run,
                    TaskWorkflowInput(
                        tenant_id=f.task.tenant_id,
                        task_id=f.task.id,
                        correlation_id=f.subject.correlation_id,
                        trace_id=f.subject.trace_id,
                    ),
                    id="input-wait-" + f.task.id.hex,
                    task_queue=TASK_WORKFLOW_TASK_QUEUE,
                )
                await asyncio.wait_for(p.opened.wait(), timeout=8)
                assert p.steps + p.deliveries == 0
                if mode == "restart":
                    await worker.__aexit__(None, None, None)
                    worker = Worker(
                        env.client,
                        task_queue=TASK_WORKFLOW_TASK_QUEUE,
                        workflows=[DigitalEmployeeTaskWorkflow],
                        build_id="software-sdk-worker-distinct-v1",
                    )
                    await worker.__aenter__()
                    await env.sleep(timedelta(hours=1))
                if mode in {"early", "restart", "tampered_resume"}:
                    identity = uuid4()
                    await f.service.submit_input_revision(
                        f.subject,
                        task_id=f.task.id,
                        round=1,
                        command_id=identity,
                        agent_values=f.values(expected_size_bytes=f.d.m.sources[1].size_bytes),
                        reason="Synthetic native wait input",
                    )
                    result = await handle.execute_update(
                        "provide_input",
                        InputCommandMessage(
                            tenant_id=f.task.tenant_id,
                            task_id=f.task.id,
                            command_id=identity,
                            round=1,
                        ),
                        result_type=CommandProcessingResult,
                    )
                    assert result.phase == "completed" and result.input_revision is not None
                    p.release_response.set()
                    if mode == "tampered_resume":
                        with pytest.raises(WorkflowFailureError):
                            await asyncio.wait_for(handle.result(), timeout=12)
                        assert not p.resume_frames and not p.steps and not p.deliveries
                        assert [i.context.input_revision for i in p.inputs] == [1]
                    else:
                        value = await asyncio.wait_for(handle.result(), timeout=12)
                        assert value.task_id == f.task.id
                        assert [i.context.input_revision for i in p.inputs] == [1, 2]
                        assert (
                            p.inputs[-1].context.input_digest == result.input_revision.input_digest
                        )
                        assert p.steps == p.deliveries == p.records == 1
                        assert len(p.resume_frames) == 1
                        assert p.resume_frames[0].remaining_microseconds < 300_000_000
                        if mode == "restart":
                            assert p.resume_frames[0].resumed_at - p.resume_frames[
                                0
                            ].paused_at > timedelta(minutes=50)
                else:
                    if mode == "cancel":
                        await handle.cancel()
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), timeout=12)
                    assert not p.resume_frames and not p.steps and not p.deliveries
                    assert p.cleanups == 1
                    if mode == "timeout":
                        assert f.request.close_reason == "timed_out"
                    else:
                        assert (await handle.describe()).status == WorkflowExecutionStatus.CANCELED
                history = await handle.fetch_history()
                c = p.inputs[0].context
                assert c.scope.organization_id is not None and c.scope.workspace_id is not None
                observed = await TemporalEvaluationHistoryReader(env.client).read_run(
                    EvaluationNativeTarget(
                        tenant_id=c.scope.tenant_id,
                        task_id=c.owner_id,
                        organization_id=c.scope.organization_id,
                        workspace_id=c.scope.workspace_id,
                        execution_principal_id=c.actor_principal_id,
                        namespace=env.client.namespace,
                        workflow_id=handle.id,
                        run_id=(await handle.describe()).run_id,
                        run_generation=1,
                        workflow_build_id=BUILD,
                        input_digest=c.input_digest,
                        release_checksum=c.release.checksum,
                    )
                )
                assert observed.assessment == "not_scored"
                from tests.fixtures.m3_evaluation_history import retain_native_task_source

                await retain_native_task_source(env.client, observed)
                assert observed.timing is not None
                assert not observed.timing.unresolved_wait_events
                assert len(observed.timing.human_waits) == 1
                if p.resume_frames:
                    wait = observed.timing.human_waits[0]
                    from gridcrew_temporal_workflows.evaluation_clock_events import NativeClocks

                    assert NativeClocks.matches(wait.start, p.resume_frames[0].paused_at)
                    assert NativeClocks.matches(wait.end, p.resume_frames[0].resumed_at)
            finally:
                await worker.__aexit__(None, None, None)
        before = len(p.inputs), p.steps, p.deliveries, p.records, p.cleanups
        await Replayer(
            workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert before == (len(p.inputs), p.steps, p.deliveries, p.records, p.cleanups)
        assert "value_json" not in history.to_json() and "arguments_json" not in history.to_json()
