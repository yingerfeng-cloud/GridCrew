"""Actual Task kernel/cognition/Skill/Tool code with explicit SQL/IAM/storage/HTTP doubles.

This is native SDK orchestration coverage, not a real Task/API/model acceptance run.
"""

import asyncio
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import httpx
import pytest
from gridcrew_agent_runtime.cognition import BoundedCognitiveRuntime
from gridcrew_application import (
    ArtifactService,
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    policy_checksum,
)
from gridcrew_application.agent_decisions import CheckedAgentDecision
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.nested_tools import NestedToolResolver
from gridcrew_contracts import (
    CompensateTaskResult,
    InspectTaskArtifactResult,
    PrepareTaskActivityResult,
    RecordTaskResultInput,
    TaskWorkflowInput,
)
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import FrozenContract, PayloadReference
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
    NativeCognitionFact,
    NativeCompensationFact,
)
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import (
    FileInspectionInput,
    FileInspectionOutput,
    FileVerificationOutput,
)
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentNestedToolRequest,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_contracts.task_agent_cognition import TaskAgentCognition
from gridcrew_contracts.task_agent_plan_read import TaskAgentPlanRead
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability.activity import ActivityTelemetry
from gridcrew_observability.model import ModelTelemetry
from gridcrew_observability.privacy import PrivacySpanExporter
from gridcrew_persistence import decision_reading
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_registrations import SqlCapabilityRegistrations
from gridcrew_persistence.decision_reading import decision_reader
from gridcrew_persistence.model_execution import SqlTaskExecutionProof
from gridcrew_persistence.nested_tool_calls import SqlNestedToolCalls
from gridcrew_persistence.task_agent_cognition import SqlTaskAgentCognitionJournal
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_persistence.task_agent_steps import SqlTaskAgentStepReader
from gridcrew_temporal_workflows import (
    DATA_CONVERTER,
    TASK_CONTROL_TASK_QUEUE,
    TASK_PREPARE_ACTIVITY_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
    DigitalEmployeeTaskWorkflow,
    task_agent,
)
from gridcrew_temporal_workflows.activity_observation import ActivityObservationInterceptor
from gridcrew_temporal_workflows.constants import TASK_ARTIFACT_TASK_QUEUE, TASK_TOOL_TASK_QUEUE
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from gridcrew_temporal_workflows.model_execution import (
    COGNITIVE_ACTIVITY_NAME,
    COGNITIVE_TASK_QUEUE,
    TemporalModelExecutionVerifier,
)
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentDeliveryVerifier,
    TemporalTaskAgentPlanVerifier,
    TemporalTaskAgentStepVerifier,
)
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from gridcrew_tool_gateway.platform_tools import (
    DiagnosticSkillGateway,
    DiagnosticSkillTools,
    FileInspectionGateway,
    PlatformSkillPermit,
    PlatformToolPermit,
)
from gridcrew_worker_agent.cognition import CognitiveActivities
from gridcrew_worker_agent.model_telemetry import ObservedModelTransport
from gridcrew_worker_artifact.task_delivery import TaskAgentDeliveryActivities
from gridcrew_worker_tool.task_agent_activities import TaskAgentPlanActivities
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import Tracer
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from temporalio import activity
from temporalio.client import Client, WorkflowExecutionStatus, WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_capability_registrations import RegistrationFixture
from tests.fixtures.m3_cognition_journal import SoftwareCognitionJournal
from tests.fixtures.m3_cognitive_composition import closed_composition, closed_read_assets
from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture

BUILD = "gridcrew-m2-file-verifier-v1"
NativeObservation = tuple[
    Tracer,
    ActivityObservationInterceptor,
    InMemorySpanExporter,
    InMemoryMetricReader,
    ModelTelemetry,
]


def _write_native_links(path: Path, links: list[dict[str, Any]]) -> None:
    # A fresh per-case artifact never replaces retained historical failure evidence.
    with path.open("x", encoding="utf-8") as stream:
        json.dump(links, stream, indent=2)


class TaskModels:
    def __init__(self, client: Client, facts: CognitiveInvocationFixture) -> None:
        self.client, self.f = client, facts

    def binding(self) -> tuple[TemporalModelExecutionVerifier, ModelExecutionBinding]:
        f, info = self.f, activity.info()
        assert info.workflow_id and info.workflow_run_id and info.workflow_type
        f.chain.namespace, f.chain.workflow_id = self.client.namespace, info.workflow_id
        f.chain.current_run_id, f.run.run_id = info.workflow_run_id, info.workflow_run_id
        f.chain.workflow_type, f.chain.task_queue = info.workflow_type, TASK_WORKFLOW_TASK_QUEUE
        f.chain.worker_build_id = f.run.worker_build_id = BUILD
        verifier = TemporalModelExecutionVerifier(self.client)
        f.producer._execution = SqlTaskExecutionProof(verifier)
        f.d.checker._native = verifier
        return verifier, ModelExecutionBinding(
            namespace=self.client.namespace,
            workflow_id=info.workflow_id,
            run_id=info.workflow_run_id,
            run_generation=f.prepared.request.context.run_generation,
            workflow_type=info.workflow_type,
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id=BUILD,
        )

    async def prepare(self, inputs: ModelCallInputs) -> ModelCallRequest:
        verifier, binding = self.binding()
        await verifier.verify_inputs(binding, inputs)
        # Explicit funding/SQL double: return the fixture's original held reservation.
        return self.f.prepared.request

    async def invoke(self, request: ModelCallRequest) -> ModelInvocationReference:
        verifier, binding = self.binding()
        await verifier.verify(binding, request)
        return await self.f.gateway.invoke(request)


class LostCognitionReturn:
    """Explicit response-loss injector after the actual host's journal commit."""

    def __init__(self, host: CognitiveActivities) -> None:
        self.host = host
        self.returns: list[tuple[str, int, CognitiveStepResult]] = []

    @activity.defn(name=COGNITIVE_ACTIVITY_NAME)
    async def step(self, inputs: ModelCallInputs | ModelCallRequest) -> CognitiveStepResult:
        result = await self.host.step(inputs)
        info = activity.info()
        self.returns.append((info.activity_id, info.attempt, result))
        if info.attempt == 1:
            raise ApplicationError(
                "Synthetic response loss after the original cognition return was stored",
                type="SoftwareCognitionReturnLost",
            )
        return result


class TaskControlDouble:
    def __init__(self, facts: CognitiveInvocationFixture, mode: str) -> None:
        self.f, self.mode = facts, mode
        r = facts.prepared.request
        self.inputs = ModelCallInputs.model_validate(
            r.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        )
        self.bootstrap = TaskAgentBootstrap(
            inputs=self.inputs, capabilities=(facts.d.skill, facts.d.tool)
        )
        if mode == "budget":
            self.bootstrap = self.bootstrap.model_copy(update={"max_tool_operations": 1})
        if mode == "task_approval":
            self.bootstrap = self.bootstrap.model_copy(update={"require_approval": True})
        if mode == "prepared_scope":
            self.bootstrap = self.bootstrap.model_copy(
                update={
                    "inputs": self.inputs.model_copy(
                        update={"context": r.context.model_copy(update={"owner_id": uuid4()})}
                    )
                }
            )
        self.events: list[str] = []
        self.tool_calls = 0
        self.step_started = asyncio.Event()
        self.report: FileVerificationOutput | None = None
        self.checked: CheckedAgentDecision | None = None
        self.outputs: dict[Any, FileVerificationOutput] = {}
        self.plan_control: TaskAgentPlanActivities | None = None
        self.step_reader: SqlTaskAgentStepReader | None = None
        self.registration_store: RegistrationFixture | None = None
        self.attempt_verifier: TemporalTaskAgentStepVerifier | None = None
        self.delivery_verifier: TemporalTaskAgentDeliveryVerifier | None = None
        self.prepared = PrepareTaskActivityResult(
            task_id=r.context.owner_id,
            input_digest=r.context.input_digest,
            employee_release_checksum=r.context.release.checksum,
            input_count=len(r.input_references),
            requester_principal_id=None
            if mode == "missing_input"
            else r.context.actor_principal_id,
            agent=self.bootstrap,
        )
        self.tools = FileInspectionGateway(self, cast(ArtifactService, facts.d.artifacts))
        self.skills = DiagnosticSkillGateway(self, cast(DiagnosticSkillTools, self))

    async def validate(
        self, request: ModelCallRequest, invocation: ModelInvocationReference
    ) -> AgentDecisionEvidenceReference:
        assert invocation.receipt_id is not None
        recorded = await self.f.producer.record(request, invocation.call_id, invocation.receipt_id)
        self.checked = recorded.checked
        return recorded.evidence

    async def require_diagnostic_tool(
        self, subject: AuthorizationSubject, tool: Any, digest: str
    ) -> PlatformToolPermit:
        self.tool_calls += 1
        assert subject == self.f.d.subject and tool == self.f.d.tool
        return PlatformToolPermit(
            self.f.grant.context, self.f.d.records[tool.object_id].descriptor(), digest
        )

    async def require_diagnostic_skill(
        self, subject: AuthorizationSubject, skill: Any, digest: str
    ) -> PlatformSkillPermit:
        assert subject == self.f.d.subject and skill == self.f.d.skill
        return PlatformSkillPermit(
            self.f.grant.context,
            self.f.d.records[skill.object_id].descriptor(),
            (asset_reference_from_contract(self.f.d.tool),),
            digest,
        )

    def actor_matches(self, subject: AuthorizationSubject) -> bool:
        return subject == self.f.d.subject

    def bound_reference(self, binding: str):  # type: ignore[no-untyped-def]
        assert binding == "gridcrew.m3.artifact.inspect.tool.v1"
        return asset_reference_from_contract(self.f.d.tool)

    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutput:
        return await self.tools.inspect_file(self.f.d.subject, self.f.d.tool, request)

    @activity.defn(name=TASK_PREPARE_ACTIVITY_NAME)
    async def prepare(self, request: TaskWorkflowInput) -> PrepareTaskActivityResult:
        self.events.append("prepare")
        activity.heartbeat()
        assert request.task_id == self.prepared.task_id
        return self.prepared

    @activity.defn(name=task_agent.LOAD_PLAN)
    async def plan(self, request: TaskAgentDecisionRequest) -> TaskAgentPlan:
        self.events.append("plan")
        activity.heartbeat()
        assert request.task_id == self.prepared.task_id and request.inputs == self.inputs
        assert request.cognition.decision is not None
        assert self.plan_control is not None
        if self.mode == "plan_revoke":
            self.f.original_grants = ()
        elif self.mode == "plan_generation":
            self.f.chain.current_generation += 1
        elif self.mode == "plan_closed":
            self.f.run.close_status = "completed"
        before = (len(self.f.evidence), len(self.f.blobs.data), len(self.f.audit))
        plan = await self.plan_control.load_plan(request)
        saved = [
            TaskAgentPlanRead.model_validate(row.external_receipt)
            for row in self.f.plan_reads.values()
        ]
        original = next(
            doc
            for doc in saved
            if doc.activity_id == activity.info().activity_id
            and doc.binding.run_id == activity.info().workflow_run_id
        )
        assert original.request == request and original.result == plan
        assert (len(self.f.evidence), len(self.f.blobs.data), len(self.f.audit)) == before
        # Deliberately faulty control-return cases continue to exercise the independent
        # deterministic kernel guard after actual persisted-plan/native verification.
        if self.mode == "capability":
            plan = plan.model_copy(
                update={
                    "steps": tuple(
                        s.model_copy(
                            update={
                                "capability": s.capability.model_copy(update={"object_id": uuid4()})
                            }
                        )
                        for s in plan.steps
                    )
                }
            )
        if self.mode == "approval":
            plan = plan.model_copy(update={"requires_approval": True})
        return plan

    @activity.defn(name=task_agent.EXECUTE_STEP)
    async def execute(self, request: TaskAgentStepRequest) -> TaskAgentReceipt:
        assert activity.info().task_queue == TASK_TOOL_TASK_QUEUE
        self.events.append("step")
        activity.heartbeat()
        assert self.step_reader is not None
        if self.mode == "cancel_during_source":
            self.step_started.set()
            # Keep the source check pending while the actual client requests native cancel.
            await asyncio.sleep(0.1)
        if self.mode == "step_revoke":
            self.f.original_grants = ()
        elif self.mode == "step_generation":
            self.f.chain.current_generation += 1
        elif self.mode == "step_mismatch":
            request = request.model_copy(
                update={"step": request.step.model_copy(update={"capability": self.f.d.tool})}
            )
        try:
            source = await self.step_reader.read(request)
            self.checked = source.decision
        except (AuthorizationDenied, InvalidMutation, ModelExecutionProofRejected) as error:
            raise ApplicationError(
                "Software capability source rejected",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            ) from error
        self.step_started.set()
        if self.mode in {"attempt_once", "attempt_retry"}:
            assert self.attempt_verifier is not None
            if self.registration_store is None:
                self.registration_store = RegistrationFixture(self.f, request)
                self.registration_store.writer = SqlCapabilityRegistrations(
                    cast(async_sessionmaker[AsyncSession], self.registration_store),
                    self.step_reader,
                    self.f.authorization,
                )
            store = self.registration_store
            await store.writer.register(request)
            nested = SqlNestedToolCalls(
                cast(async_sessionmaker[AsyncSession], store),
                store.writer,
                self.attempt_verifier,
                NestedToolResolver(self.f.d.contracts),
            )
            ledger = SqlCapabilityAttempts(
                cast(async_sessionmaker[AsyncSession], store),
                store.writer,
                self.attempt_verifier,
                nested,
            )
            admitted = await ledger.admit(request)
            reused = await ledger.admit(request)
            assert (
                not admitted.existing
                and reused.existing
                and admitted.attempt_id == reused.attempt_id
            )
            tool_request = TaskAgentNestedToolRequest(parent=request, tool=self.f.d.tool)
            await nested.register(tool_request)
            tool_admitted = await ledger.admit_nested(tool_request)
            tool_reused = await ledger.admit_nested(tool_request)
            assert not tool_admitted.existing and tool_reused.existing
            assert tool_admitted.attempt_id == tool_reused.attempt_id
            if self.mode == "attempt_retry" and activity.info().attempt == 1:
                raise RuntimeError("synthetic failure after admission before handler")
        if self.mode == "cancel":
            while True:
                activity.heartbeat()
                await asyncio.sleep(0.05)
        assert self.checked is not None
        prior: dict[str, FrozenContract] = {
            r.step_key: self.outputs[r.execution_id] for r in request.dependencies
        }
        parameters = self.checked.materialize(request.step.step_key, prior)
        assert isinstance(parameters, FileInspectionInput)
        self.report = await self.skills.verify_file(
            self.f.d.subject, request.step.capability, parameters
        )
        execution_id = uuid4()
        self.outputs[execution_id] = self.report
        return TaskAgentReceipt(
            execution_id=execution_id,
            step_key="wrong" if self.mode == "receipt" else request.step.step_key,
            capability=request.step.capability,
            output=PayloadReference(
                artifact_id=uuid4(),
                artifact_version=1,
                checksum=payload_checksum(self.report.model_dump(mode="json")),
            ),
            evidence_id=uuid4(),
            evidence_checksum="a" * 64,
            tool_operations=1,
        )

    @activity.defn(name=task_agent.DELIVER)
    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        assert activity.info().task_queue == TASK_ARTIFACT_TASK_QUEUE
        assert self.delivery_verifier is not None
        info = activity.info()
        assert info.workflow_id and info.workflow_run_id and info.workflow_type
        await self.delivery_verifier.verify(
            ModelExecutionBinding(
                namespace=info.namespace,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
                run_generation=request.decision.inputs.context.run_generation,
                workflow_type=info.workflow_type,
                workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflow_build_id=BUILD,
            ),
            request,
        )
        self.events.append("deliver")
        activity.heartbeat()
        assert self.report is not None and len(request.receipts) == (
            2 if self.mode == "multi" else 1
        )
        source = self.f.prepared.request.input_references[1]
        return InspectTaskArtifactResult(
            task_id=request.decision.task_id,
            source_artifact_id=source.artifact_id,
            source_artifact_version=source.artifact_version,
            output_artifact_id=uuid4(),
            output_artifact_version=1,
            evidence_id=request.receipts[0].evidence_id,
            source_checksum=source.checksum,
            output_checksum=request.receipts[0].output.checksum,
            byte_count=self.report.size_bytes,
            content_summary={"verified_bytes": self.report.size_bytes},
            operation_id=uuid4(),
        )

    @activity.defn(name=task_agent.RECORD_RESULT)
    async def record(self, request: RecordTaskResultInput) -> PrepareTaskActivityResult:
        self.events.append("record")
        activity.heartbeat()
        assert request.result.task_id == self.prepared.task_id
        return self.prepared

    @activity.defn(name=task_agent.COMPENSATE)
    async def compensate(self, request: TaskWorkflowInput) -> CompensateTaskResult:
        self.events.append("compensate")
        activity.heartbeat()
        return CompensateTaskResult(
            task_id=request.task_id,
            original_operation_id=uuid4(),
            compensation_operation_id=uuid4(),
            outcome="no_delivery",
            output_artifact_id=None,
            evidence_id=None,
        )


@pytest.fixture
def temporal_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


@pytest.fixture
def observed_activities() -> Iterator[NativeObservation]:
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader])
    exporter = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(PrivacySpanExporter(exporter)))
    tracer = traces.get_tracer("m3-native-observation")
    observation = ActivityObservationInterceptor(
        ActivityTelemetry(tracer, meters.get_meter("m3-native-observation"))
    )
    try:
        yield (
            tracer,
            observation,
            exporter,
            reader,
            ModelTelemetry(tracer, meters.get_meter("test")),
        )
    finally:
        traces.shutdown()
        meters.shutdown()


@pytest.mark.parametrize(
    "mode",
    [
        "success",
        "read_assets",
        "telemetry_success",
        "telemetry_attempt_retry",
        "telemetry_cancel",
        "telemetry_cancel_during_source",
        "multi",
        "prepared_scope",
        "capability",
        "budget",
        "approval",
        "missing_input",
        "task_approval",
        "receipt",
        "unresolved",
        "cancel",
        "plan_revoke",
        "plan_generation",
        "plan_closed",
        "factory_unknown",
        "factory_closed",
        "factory_return_lost",
        "step_revoke",
        "step_generation",
        "step_mismatch",
        "cancel_during_source",
        "attempt_once",
        "attempt_retry",
    ],
)
async def test_actual_task_kernel_runs_cognition_then_governed_capabilities_or_refuses_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    temporal_cache: str,
    tmp_path: Path,
    mode: str,
    observed_activities: NativeObservation,
) -> None:
    observe = mode.startswith("telemetry_")
    mode = mode.removeprefix("telemetry_")
    tracer, observation, exporter, metric_reader, model_telemetry = observed_activities
    use_read_assets = mode == "read_assets"
    if use_read_assets:
        mode = "success"
    f = CognitiveInvocationFixture(monkeypatch)
    if observe:
        f.sender._transport = ObservedModelTransport(f.sender._transport, model_telemetry)
    if mode == "missing_input":
        f.d.request_input("expected_size_bytes")
    if mode in {"multi", "budget"}:
        first, last = f.d.step("a-first"), f.d.step("z-last")
        arguments = json.loads(last["arguments_json"])
        arguments.pop("artifact")
        last.update(
            arguments_json=json.dumps(arguments),
            depends_on=["a-first"],
            input_references=[
                {
                    "parameter": "artifact",
                    "value": {"kind": "step_output", "step_key": "a-first", "path": ["artifact"]},
                }
            ],
        )
        f.d.decision["plan"] = [last, first]
    controls = TaskControlDouble(f, mode)
    if mode in {"attempt_once", "attempt_retry"}:
        actions = (*f.original_actions, "execution:operate")
        f.original_grants = (
            replace(
                f.original_policy,
                actions=actions,
                checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
            ),
        )
    if mode == "unresolved":
        f.reply_error = httpx.ReadTimeout("synthetic timeout")
    c = f.prepared.request.context
    request = TaskWorkflowInput(
        tenant_id=c.scope.tenant_id,
        task_id=c.owner_id,
        correlation_id=str(c.correlation_id),
        trace_id=c.correlation_id.hex,
    )
    async with await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER,
        download_dest_dir=temporal_cache,
        interceptors=[GridCrewTracingInterceptor(tracer, always_create_workflow_spans=True)]
        if observe
        else [],
    ) as env:
        models = TaskModels(env.client, f)
        decisions = f.producer
        if use_read_assets:
            monkeypatch.setattr(decision_reading, "async_sessionmaker", lambda *args, **kw: f)
            monkeypatch.setattr(decision_reading, "SqlTaskModelBudgetAdmission", lambda *args: f)
            checker = f.producer._checker
            decisions = decision_reader(
                closed_read_assets(f),
                cast(Any, None),
                f.authorization,
                checker._registry,
                checker._policies,
                checker._artifacts,
                f.blobs,
                TemporalModelExecutionVerifier(env.client),
                tuple(checker._contracts.values()),
                checker._deployment,
                environment=f.producer._environment,
            )
            assert decisions._read_only and decisions is not f.producer
            assert not hasattr(decisions._inputs, "record_input")
        controls.plan_control = TaskAgentPlanActivities(
            SqlTaskAgentPlanReader(
                cast(async_sessionmaker[AsyncSession], f),
                decisions,
                TemporalTaskAgentPlanVerifier(env.client),
            )
        )
        controls.step_reader = SqlTaskAgentStepReader(
            cast(async_sessionmaker[AsyncSession], f),
            decisions,
            TemporalTaskAgentStepVerifier(env.client),
        )
        controls.attempt_verifier = TemporalTaskAgentStepVerifier(env.client)
        controls.delivery_verifier = TemporalTaskAgentDeliveryVerifier(env.client)
        software_journal = SoftwareCognitionJournal()
        cognition = CognitiveActivities(
            BoundedCognitiveRuntime(models, controls), models, journal=software_journal
        )
        loss_probe: LostCognitionReturn | None = None
        if mode in {"factory_unknown", "factory_closed", "factory_return_lost"}:
            if mode in {"factory_unknown", "factory_return_lost"}:
                f.call.state = "unknown"
            cognition = closed_composition(monkeypatch, f, env.client, native_double=False)
            # Funding/SQL preparation remains an explicit double. The resulting Gateway,
            # journal, target gate, native verifier and Activity are the composed classes.
            cognition._preparer = models
            assert isinstance(cognition._journal, SqlTaskAgentCognitionJournal)
            if mode == "factory_return_lost":
                original_run = cognition._runtime.run

                async def varied_retry_return(request: ModelCallRequest) -> CognitiveStepResult:
                    actual = await original_run(request)
                    assert actual.invocation.state == "unknown"
                    if activity.info().attempt == 2:
                        # Explicit return-port fault injection: retain the entire
                        # factory read-only graph and capture a different actual
                        # host return. This is not a provider response claim.
                        return actual.model_copy(
                            update={
                                "invocation": actual.invocation.model_copy(
                                    update={"state": "busy", "reason_code": "model.call_busy"}
                                )
                            }
                        )
                    return actual

                monkeypatch.setattr(cognition._runtime, "run", varied_retry_return)
                loss_probe = LostCognitionReturn(cognition)
        async with (
            Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[DigitalEmployeeTaskWorkflow],
                build_id="software-sdk-worker-distinct-v1",
            ),
            Worker(
                env.client,
                task_queue=COGNITIVE_TASK_QUEUE,
                activities=[loss_probe.step if loss_probe is not None else cognition.step],
                interceptors=[observation] if observe else [],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    controls.prepare,
                    controls.plan,
                    controls.record,
                    controls.compensate,
                ],
                interceptors=[observation] if observe else [],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(
                env.client,
                task_queue=TASK_TOOL_TASK_QUEUE,
                activities=[controls.execute],
                interceptors=[observation] if observe else [],
                max_concurrent_activities=4,
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(
                env.client,
                task_queue=TASK_ARTIFACT_TASK_QUEUE,
                # SQL/blob publication remains an explicit double, while this
                # is the real bounded Artifact Activity under native SDK context.
                activities=[
                    TaskAgentDeliveryActivities(
                        cast(SqlTaskAgentDeliveryPublisher, controls)
                    ).deliver
                ],
                interceptors=[observation] if observe else [],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
        ):
            handle = await env.client.start_workflow(
                DigitalEmployeeTaskWorkflow.run,
                request,
                id="task-agent-" + uuid4().hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            if mode in {"cancel", "cancel_during_source"}:
                await asyncio.wait_for(controls.step_started.wait(), timeout=8)
                await handle.cancel()
            if mode in {"success", "multi", "attempt_once", "attempt_retry"}:
                result = await asyncio.wait_for(handle.result(), timeout=12)
                assert result.task_id == c.owner_id and controls.tool_calls == (
                    2 if mode == "multi" else 1
                )
                assert controls.report is not None
                assert result.byte_count == len(f.d.m.sources[1].content)
                assert controls.events == [
                    "prepare",
                    "plan",
                    *(["step"] * (2 if mode in {"multi", "attempt_retry"} else 1)),
                    "deliver",
                    "record",
                ]
                if mode in {"attempt_once", "attempt_retry"}:
                    assert controls.registration_store is not None
                    facts = controls.registration_store.rows[SkillAttempt]
                    count = 2 if mode == "attempt_retry" else 1
                    assert [row.number for row in facts] == list(range(1, count + 1))
                    assert [row.native_attempt for row in facts] == list(range(1, count + 1))
                    tool_facts = controls.registration_store.rows[ToolCallAttempt]
                    assert [row.number for row in tool_facts] == list(range(1, count + 1))
                    assert [row.parent_skill_attempt_id for row in tool_facts] == [
                        row.id for row in facts
                    ]
                    assert [row.snapshot for row in tool_facts] == [row.snapshot for row in facts]
            else:
                with pytest.raises(WorkflowFailureError) as failure:
                    await asyncio.wait_for(handle.result(), timeout=12)
                if mode == "missing_input":
                    # This older infrastructure double has no controlled human assignee.
                    # It remains a refusal case; the complete wait/resume probe is separate.
                    assert isinstance(failure.value.cause, ApplicationError)
                    assert failure.value.cause.type == "GridCrewInvalidTaskFact"
                    assert controls.events == ["prepare", "plan"]
                assert "deliver" not in controls.events and "record" not in controls.events
                assert controls.tool_calls == (1 if mode == "receipt" else 0)
                if mode in {"cancel", "cancel_during_source"}:
                    assert controls.events[-1] == "compensate"
                    assert (await handle.describe()).status == WorkflowExecutionStatus.CANCELED
            assert f.posts == (
                0
                if mode
                in {"prepared_scope", "factory_unknown", "factory_closed", "factory_return_lost"}
                else 1
            )
            history = await handle.fetch_history()
            if mode in {"factory_unknown", "factory_return_lost"}:
                completed = [
                    e.activity_task_completed_event_attributes
                    for e in history.events
                    if e.HasField("activity_task_completed_event_attributes")
                ]
                cognitive_ids = {
                    e.event_id
                    for e in history.events
                    if e.HasField("activity_task_scheduled_event_attributes")
                    and e.activity_task_scheduled_event_attributes.task_queue.name
                    == COGNITIVE_TASK_QUEUE
                }
                cognitive_results = [e for e in completed if e.scheduled_event_id in cognitive_ids]
                assert len(cognitive_results) == 1
                decoded = await DATA_CONVERTER.decode(
                    cognitive_results[0].result.payloads, [CognitiveStepResult]
                )
                assert decoded[0].invocation.state == (
                    "busy" if mode == "factory_return_lost" else "unknown"
                )
                assert decoded[0].decision is None
                originals = sorted(
                    [
                        TaskAgentCognition.model_validate(row.external_receipt)
                        for row in f.cognitions.values()
                    ],
                    key=lambda doc: doc.activity_attempt,
                )
                assert len(originals) == (2 if mode == "factory_return_lost" else 1)
                scheduled_cognition = next(
                    e.activity_task_scheduled_event_attributes
                    for e in history.events
                    if e.event_id in cognitive_ids
                )
                for index, original in enumerate(originals, start=1):
                    assert original.activity_id == scheduled_cognition.activity_id
                    assert original.activity_attempt == index
                    assert original.binding.run_id == handle.first_execution_run_id
                    assert original.request == controls.inputs
                    assert original.funded_request == f.prepared.request
                assert originals[-1].result == decoded[0]
                if mode == "factory_return_lost":
                    assert loss_probe is not None
                    assert [doc.result.invocation.state for doc in originals] == ["unknown", "busy"]
                    assert [
                        (doc.activity_id, doc.activity_attempt, doc.result) for doc in originals
                    ] == loss_probe.returns
                    assert f.call.state == "unknown"
            if mode in {"factory_unknown", "factory_closed", "factory_return_lost"}:
                assert controls.events == ["prepare"]
                assert not f.evidence and not f.receipts
                if mode == "factory_closed":
                    assert not f.cognitions
            if mode in {"success", "multi", "attempt_once", "attempt_retry"}:
                scheduled = [
                    e.activity_task_scheduled_event_attributes
                    for e in history.events
                    if e.HasField("activity_task_scheduled_event_attributes")
                    and e.activity_task_scheduled_event_attributes.activity_type.name
                    in {task_agent.EXECUTE_STEP, task_agent.DELIVER}
                ]
                # Frozen artifact/Skill execution is start-to-close 60s. Queue/retry
                # windows have separate 180s Skill and 300s delivery bounds.
                assert scheduled and all(
                    e.start_to_close_timeout.ToTimedelta() <= timedelta(seconds=60)
                    and e.heartbeat_timeout.ToTimedelta() == timedelta(seconds=10)
                    for e in scheduled
                )
                deliveries = [e for e in scheduled if e.activity_type.name == task_agent.DELIVER]
                assert deliveries and all(
                    e.schedule_to_close_timeout.ToTimedelta() <= timedelta(seconds=300)
                    and e.task_queue.name == TASK_ARTIFACT_TASK_QUEUE
                    and e.retry_policy.maximum_attempts == 4
                    for e in deliveries
                )
                steps = [e for e in scheduled if e.activity_type.name == task_agent.EXECUTE_STEP]
                assert steps and all(
                    e.schedule_to_close_timeout.ToTimedelta() <= timedelta(seconds=180)
                    and e.task_queue.name == TASK_TOOL_TASK_QUEUE
                    and e.retry_policy.maximum_attempts == 3
                    and e.heartbeat_timeout.ToTimedelta() == timedelta(seconds=10)
                    for e in steps
                )
            raw = history.to_json()
            assert "先核对原件" not in raw and "arguments_json" not in raw
        before = (f.posts, controls.tool_calls, tuple(controls.events), len(f.evidence))
        native = await handle.describe()
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        native_target = EvaluationNativeTarget(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            execution_principal_id=c.actor_principal_id,
            namespace=env.client.namespace,
            workflow_id=handle.id,
            run_id=native.run_id,
            run_generation=1,
            workflow_build_id=BUILD,
            input_digest=c.input_digest,
            release_checksum=c.release.checksum,
        )
        reader = TemporalEvaluationHistoryReader(env.client)
        if mode == "prepared_scope":
            with pytest.raises(EvaluationNativeUnavailable):
                await reader.read_run(native_target)
        else:
            try:
                snapshot = await reader.read_run(native_target)
            except EvaluationNativeUnavailable:
                links = []
                for event in history.events:
                    field = event.WhichOneof("attributes")
                    if field is not None and field.startswith("activity_task_"):
                        attr = getattr(event, field)
                        links.append(
                            {
                                "event": event.event_id,
                                "kind": field,
                                "scheduled": getattr(attr, "scheduled_event_id", None),
                                "started": getattr(attr, "started_event_id", None),
                                "attempt": getattr(attr, "attempt", None),
                            }
                        )
                path = tmp_path / f"native-links-{mode}.json"
                await asyncio.to_thread(_write_native_links, path, links)
                raise
            assert snapshot.event_count == len(history.events)
            assert snapshot.original_start_input == request
            assert snapshot.original_continued_input is None
            assert snapshot.assessment == "not_scored"
            if mode == "missing_input":
                plans = [
                    a.fact.result
                    for a in snapshot.activities
                    if a.fact is not None and a.fact.kind == "plan"
                ]
                assert len(plans) == 1 and plans[0] is not None
                assert plans[0].input_requirements is not None
                assert [(r.step_key, r.parameter) for r in plans[0].input_requirements] == [
                    ("verify", "expected_size_bytes")
                ]
                assert "synthetic-private" not in snapshot.model_dump_json()
            # Missing native build stamps remain unknown; a configured build must
            # never be substituted for an absent historical observation.
            observed_builds = {
                e.workflow_task_completed_event_attributes.worker_version.build_id
                for e in history.events
                if e.HasField("workflow_task_completed_event_attributes")
            }
            assert snapshot.worker_build_ids == tuple(sorted(observed_builds - {""}))
            assert snapshot.status == (
                "completed"
                if mode in {"success", "multi", "attempt_once", "attempt_retry"}
                else "canceled"
                if mode in {"cancel", "cancel_during_source"}
                else "failed"
            )
            assert (snapshot.result is not None) == (snapshot.status == "completed")
            assert "先核对原件" not in snapshot.model_dump_json()
            assert snapshot.result is None or "content_summary" not in snapshot.result.model_dump()
            if snapshot.status == "completed":
                assert snapshot.original_result is not None
                assert snapshot.original_result.content_summary == result.content_summary
            if mode == "attempt_retry":
                assert any((a.last_started_attempt or 0) >= 2 for a in snapshot.activities)
            for activity_source in snapshot.activities:
                cleanup = activity_source.fact
                if isinstance(cleanup, NativeCognitionFact):
                    assert cleanup.request == controls.inputs
                    if activity_source.state == "completed":
                        assert cleanup.result is not None
                        if mode in {"factory_unknown", "factory_return_lost"}:
                            originals = [
                                TaskAgentCognition.model_validate(row.external_receipt)
                                for row in f.cognitions.values()
                            ]
                            final = next(
                                doc
                                for doc in originals
                                if doc.activity_id == activity_source.activity_id
                                and doc.activity_attempt == activity_source.last_started_attempt
                            )
                            assert final.result == cleanup.result
                if isinstance(cleanup, NativeCompensationFact):
                    assert cleanup.request.tenant_id == native_target.tenant_id
                    assert cleanup.request.task_id == native_target.task_id
                    if activity_source.state == "completed":
                        assert (
                            cleanup.result is not None
                            and cleanup.result.task_id == native_target.task_id
                        )
        assert (f.posts, controls.tool_calls, tuple(controls.events), len(f.evidence)) == before
        attempt_counts = (
            None
            if controls.registration_store is None
            else {model: len(rows) for model, rows in controls.registration_store.rows.items()}
        )
        before_replay_spans = len(exporter.get_finished_spans())
        before_cognitions = {
            key: payload_checksum(row.external_receipt) for key, row in f.cognitions.items()
        }
        before_software_cognitions = tuple(software_journal.records)
        await Replayer(
            workflows=[DigitalEmployeeTaskWorkflow], data_converter=DATA_CONVERTER
        ).replay_workflow(history)
        assert len(exporter.get_finished_spans()) == before_replay_spans
        assert (f.posts, controls.tool_calls, tuple(controls.events), len(f.evidence)) == before
        assert {
            key: payload_checksum(row.external_receipt) for key, row in f.cognitions.items()
        } == before_cognitions
        assert tuple(software_journal.records) == before_software_cognitions
        if controls.registration_store is not None:
            assert {
                model: len(rows) for model, rows in controls.registration_store.rows.items()
            } == attempt_counts
        if observe:
            spans = exporter.get_finished_spans()
            cognitive = [s for s in spans if s.name == "gridcrew.activity.agent.cognition"]
            assert len(cognitive) == 1
            attributes = cognitive[0].attributes or {}
            assert attributes["gridcrew.tenant_id"] == str(c.scope.tenant_id)
            assert attributes["gridcrew.task_id"] == str(c.owner_id)
            assert attributes["gridcrew.call_id"] == str(f.call.id)
            assert attributes["temporalRunID"] == handle.first_execution_run_id
            parent = cognitive[0].parent
            assert parent is not None
            assert any(
                s.name == "RunActivity:gridcrew.agent.cognitive.model_step.v1"
                and (span_context := s.get_span_context()) is not None
                and span_context.span_id == parent.span_id
                for s in spans
            )
            exchanges = [s for s in spans if s.name == "gridcrew.model.exchange"]
            assert len(exchanges) == 1 and exchanges[0].parent is not None
            cognitive_context = cognitive[0].get_span_context()
            assert cognitive_context is not None
            assert exchanges[0].parent.span_id == cognitive_context.span_id
            assert (exchanges[0].attributes or {})["gridcrew.call_id"] == str(f.call.id)
            assert (exchanges[0].attributes or {})["gridcrew.model.outcome"] == "received"
            capability = [s for s in spans if s.name == "gridcrew.activity.task.capability"]
            expected = (
                [(1, "failed"), (2, "completed")]
                if mode == "attempt_retry"
                else [(1, "cancelled")]
                if mode == "cancel"
                else [(1, "failed")]
                if mode == "cancel_during_source"
                else [(1, "completed")]
            )
            assert [
                (
                    (s.attributes or {})["gridcrew.activity.attempt"],
                    (s.attributes or {})["gridcrew.activity.outcome"],
                )
                for s in capability
            ] == expected
            if mode == "success":
                assert {
                    "gridcrew.activity.task.agent_plan",
                    "gridcrew.activity.task.agent_deliver",
                    "gridcrew.activity.task.agent_record",
                } <= {s.name for s in spans}
            assert all("synthetic-private" not in s.to_json() for s in spans)
            assert all("先核对原件" not in s.to_json() for s in spans)
            data = metric_reader.get_metrics_data()
            assert data is not None
            for resource in data.resource_metrics:
                for scope in resource.scope_metrics:
                    for metric in scope.metrics:
                        for point in metric.data.data_points:
                            allowed = (
                                {"provider", "outcome", "token_kind", "cost_status", "currency"}
                                if metric.name.startswith("gridcrew.model.")
                                else {"operation", "outcome"}
                            )
                            assert set(point.attributes or ()) <= allowed
    await f.http.aclose()
