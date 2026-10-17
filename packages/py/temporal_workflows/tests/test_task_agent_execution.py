"""Adversarial native plan checks with SDK doubles; actual Task probes run separately."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentDeliveryAdmission,
    TaskAgentDeliveryRequest,
    TaskAgentPlan,
    TaskAgentPlanAdmission,
    TaskAgentReceipt,
    TaskAgentStep,
    TaskAgentStepAdmission,
    TaskAgentStepRequest,
    task_delivery_request_checksum,
    task_plan_request_checksum,
    task_step_request_checksum,
)
from gridcrew_contracts.task_agent_approval import task_agent_approval_open_checksum
from gridcrew_contracts.task_agent_checkpoint import (
    task_agent_checkpoint_checksum,
    task_agent_restore_checksum,
)
from gridcrew_contracts.task_agent_input_opening import (
    TaskAgentInputOpenAdmission,
    TaskAgentInputOpenRequest,
    task_agent_input_open_checksum,
)
from gridcrew_contracts.task_agent_resume import (
    TaskAgentResumeAdmission,
    task_agent_resume_checksum,
)
from gridcrew_temporal_workflows.constants import (
    TASK_ARTIFACT_TASK_QUEUE,
    TASK_CONTROL_TASK_QUEUE,
    TASK_TOOL_TASK_QUEUE,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.task_agent import (
    APPROVAL_OPEN_ADMISSION_QUERY,
    CHECKPOINT,
    CHECKPOINT_ADMISSION_QUERY,
    DELIVER,
    DELIVERY_ADMISSION_QUERY,
    EXECUTE_STEP,
    INPUT_OPEN_ADMISSION_QUERY,
    LOAD_PLAN,
    OPEN_INPUT,
    PLAN_ADMISSION_QUERY,
    PREPARE_APPROVAL,
    RESTORE,
    RESTORE_ADMISSION_QUERY,
    RESUME_ADMISSION_QUERY,
    RESUME_INPUT,
    STEP_ADMISSION_QUERY,
)
from gridcrew_temporal_workflows.task_agent_execution import (
    TemporalTaskAgentApprovalOpenVerifier,
    TemporalTaskAgentCheckpointVerifier,
    TemporalTaskAgentDeliveryVerifier,
    TemporalTaskAgentInputOpenVerifier,
    TemporalTaskAgentPlanVerifier,
    TemporalTaskAgentRestoreVerifier,
    TemporalTaskAgentResumeVerifier,
    TemporalTaskAgentStepVerifier,
)
from temporalio import activity
from temporalio.api.enums.v1 import PendingActivityState
from temporalio.client import Client, WorkflowExecutionStatus
from temporalio.common import QueryRejectCondition

from tests.fixtures.m3_approval_subject import ApprovalSubjectFixture
from tests.fixtures.m3_model_call_inputs import inputs
from tests.fixtures.m3_task_continuation import ContinuationPreparationFixture
from tests.fixtures.m3_task_plan import plan_request
from tests.fixtures.m3_task_resume import ResumePreparationFixture


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "checksum",
        "deadline",
        "generation",
        "build",
        "cancel",
        "post_cancel",
        "queue",
        "attempt",
        "type",
        "pause",
        "retry_cap",
        "local",
    ],
)
async def test_approval_preparation_requires_exact_current_native_frame(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    source = await ApprovalSubjectFixture.create(monkeypatch)
    request = source.request
    f = Fixture(monkeypatch)
    f.query_name = APPROVAL_OPEN_ADMISSION_QUERY
    f.info.activity_type = f.pending.activity_type.name = PREPARE_APPROVAL
    f.state = TaskAgentPlanAdmission(
        request_checksum=task_agent_approval_open_checksum(request),
        activity_id=f.info.activity_id,
        workflow_build_id=f.binding.workflow_build_id,
        run_generation=f.binding.run_generation,
        deadline=request.decision.inputs.deadline,
        cancel_requested=False,
    )
    if change == "checksum":
        f.state = f.state.model_copy(update={"request_checksum": "e" * 64})
    elif change == "deadline":
        f.state = f.state.model_copy(update={"deadline": f.state.deadline + timedelta(seconds=1)})
    elif change == "generation":
        f.state = f.state.model_copy(update={"run_generation": 2})
    elif change == "build":
        f.state = f.state.model_copy(update={"workflow_build_id": "old"})
    elif change == "cancel":
        f.state = f.state.model_copy(update={"cancel_requested": True})
    elif change == "post_cancel":
        f.cancel_on_describe = True
    elif change == "queue":
        f.info.task_queue = TASK_TOOL_TASK_QUEUE
    elif change == "attempt":
        f.pending.attempt = 2
    elif change == "type":
        f.pending.activity_type.name = LOAD_PLAN
    elif change == "pause":
        f.pending.paused = True
    elif change == "retry_cap":
        f.info.retry_policy.maximum_attempts = 4
    elif change == "local":
        f.info.is_local = True
    verifier = TemporalTaskAgentApprovalOpenVerifier(cast(Client, f))
    if change == "none":
        await verifier.verify(f.binding, request)
        assert f.events == ["query", "describe"]
    else:
        with pytest.raises(ModelExecutionProofRejected):
            await verifier.verify(f.binding, request)


@pytest.mark.parametrize("restoring", [False, True], ids=["checkpoint", "restore"])
@pytest.mark.parametrize(
    "change",
    [
        "none",
        "checksum",
        "generation",
        "deadline",
        "cancel",
        "attempt",
        "pause",
        "queue",
        "type",
        "retry_cap",
        "post_cancel",
    ],
)
async def test_native_continuation_controls_require_the_exact_live_pending_activity(
    monkeypatch: pytest.MonkeyPatch, restoring: bool, change: str
) -> None:
    source = await ContinuationPreparationFixture.continued(monkeypatch)
    ref = await source.checkpoints.read(source.checkpoint)
    source.start_child(ref)
    f = Fixture(monkeypatch)
    kind = RESTORE if restoring else CHECKPOINT
    f.query_name = RESTORE_ADMISSION_QUERY if restoring else CHECKPOINT_ADMISSION_QUERY
    f.info.activity_type = f.pending.activity_type.name = kind
    f.binding = f.binding.model_copy(update={"run_generation": 2 if restoring else 1})
    request = source.request if restoring else source.checkpoint
    checksum = (
        task_agent_restore_checksum(source.request)
        if restoring
        else task_agent_checkpoint_checksum(source.checkpoint)
    )
    f.state = TaskAgentPlanAdmission(
        request_checksum=checksum,
        activity_id=f.info.activity_id,
        workflow_build_id=f.binding.workflow_build_id,
        run_generation=f.binding.run_generation,
        deadline=ref.deadline,
        cancel_requested=False,
    )
    if change == "checksum":
        f.state = f.state.model_copy(update={"request_checksum": "e" * 64})
    elif change == "generation":
        f.state = f.state.model_copy(update={"run_generation": 3})
    elif change == "deadline":
        f.state = f.state.model_copy(update={"deadline": ref.deadline + timedelta(seconds=1)})
    elif change == "cancel":
        f.state = f.state.model_copy(update={"cancel_requested": True})
    elif change == "attempt":
        f.pending.attempt = 2
    elif change == "pause":
        f.pending.paused = True
    elif change == "queue":
        f.info.task_queue = TASK_TOOL_TASK_QUEUE
    elif change == "type":
        f.pending.activity_type.name = LOAD_PLAN
    elif change == "retry_cap":
        f.info.retry_policy.maximum_attempts = 5
    elif change == "post_cancel":
        f.cancel_on_describe = True
    verifier = (
        TemporalTaskAgentRestoreVerifier if restoring else TemporalTaskAgentCheckpointVerifier
    )(cast(Client, f))
    if change == "none":
        await verifier.verify(f.binding, request)
        assert f.events == ["query", "describe"]
    else:
        with pytest.raises(ModelExecutionProofRejected):
            await verifier.verify(f.binding, request)


@pytest.mark.parametrize(
    "change",
    [
        "none",
        "queue",
        "checksum",
        "deadline",
        "cancel",
        "run",
        "attempt",
        "type",
        "pause",
        "generation",
        "post_cancel",
        "retry_cap",
    ],
)
async def test_resume_native_admission_is_bound_to_exact_current_pending_frame(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    source = await ResumePreparationFixture.create(monkeypatch)
    request = source.resume
    f = Fixture(monkeypatch)
    f.query_name = RESUME_ADMISSION_QUERY
    f.info.activity_type = f.pending.activity_type.name = RESUME_INPUT
    f.state = TaskAgentResumeAdmission(
        request_checksum=task_agent_resume_checksum(request),
        activity_id=f.info.activity_id,
        workflow_build_id=f.binding.workflow_build_id,
        run_generation=1,
        deadline=request.deadline,
        cancel_requested=False,
    )
    if change == "queue":
        f.info.task_queue = TASK_TOOL_TASK_QUEUE
    elif change == "checksum":
        f.state = f.state.model_copy(update={"request_checksum": "e" * 64})
    elif change == "deadline":
        f.state = f.state.model_copy(update={"deadline": request.deadline - timedelta(seconds=1)})
    elif change == "cancel":
        f.state = f.state.model_copy(update={"cancel_requested": True})
    elif change == "run":
        f.description.run_id = "old"
    elif change == "attempt":
        f.pending.attempt = 2
    elif change == "type":
        f.pending.activity_type.name = LOAD_PLAN
    elif change == "pause":
        f.pending.paused = True
    elif change == "generation":
        f.state = f.state.model_copy(update={"run_generation": 2})
    elif change == "post_cancel":
        f.cancel_on_describe = True
    elif change == "retry_cap":
        f.info.retry_policy.maximum_attempts = 5
    verifier = TemporalTaskAgentResumeVerifier(cast(Client, f))
    if change == "none":
        await verifier.verify(f.binding, request)
        assert f.events == ["query", "describe"]
    else:
        with pytest.raises(ModelExecutionProofRejected):
            await verifier.verify(f.binding, request)


@pytest.mark.parametrize("queue", [TASK_CONTROL_TASK_QUEUE, TASK_TOOL_TASK_QUEUE])
async def test_step_queue_is_bound_to_its_actual_native_workflow_query(
    monkeypatch: pytest.MonkeyPatch, queue: str
) -> None:
    f = Fixture(monkeypatch, step=True)
    f.info.task_queue = queue
    f.state = f.state.model_copy(update={"task_queue": queue})
    await f.verifier.verify(f.binding, f.request)
    f.state = f.state.model_copy(
        update={
            "task_queue": TASK_CONTROL_TASK_QUEUE
            if queue == TASK_TOOL_TASK_QUEUE
            else TASK_TOOL_TASK_QUEUE
        }
    )
    with pytest.raises(ModelExecutionProofRejected, match="step_mismatch"):
        await f.verifier.verify(f.binding, f.request)


def delivery_native_fixture(monkeypatch: pytest.MonkeyPatch) -> "Fixture":
    f = Fixture(monkeypatch, step=True)
    assert isinstance(f.request, TaskAgentStepRequest)
    assert f.request.decision.cognition.decision is not None
    request = TaskAgentDeliveryRequest(
        decision=f.request.decision,
        plan=TaskAgentPlan(
            decision=f.request.decision.cognition.decision,
            disposition="execute",
            requires_approval=False,
            steps=(f.request.step,),
        ),
        receipts=(
            TaskAgentReceipt(
                execution_id=uuid4(),
                step_key=f.request.step.step_key,
                capability=f.request.step.capability,
                output=f.request.decision.inputs.input_references[0],
                evidence_id=uuid4(),
                evidence_checksum="a" * 64,
                tool_operations=1,
            ),
        ),
    )
    f.request = request
    f.query_name = DELIVERY_ADMISSION_QUERY
    f.info.activity_type = DELIVER
    f.info.task_queue = TASK_ARTIFACT_TASK_QUEUE
    f.info.schedule_to_close_timeout = timedelta(seconds=300)
    f.info.retry_policy.maximum_attempts = 4
    f.pending.activity_type.name = DELIVER
    f.pending.maximum_attempts = 4
    f.state = TaskAgentDeliveryAdmission(
        request_checksum=task_delivery_request_checksum(request),
        activity_id=f.info.activity_id,
        workflow_build_id=f.binding.workflow_build_id,
        run_generation=1,
        cancel_requested=False,
        deadline=datetime.now(UTC) + timedelta(minutes=1),
    )
    f.verifier = TemporalTaskAgentDeliveryVerifier(cast(Client, f))
    return f


async def test_delivery_proves_its_complete_receipt_envelope_and_fourth_actual_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = delivery_native_fixture(monkeypatch)
    f.info.attempt = f.pending.attempt = 4
    await f.verifier.verify(f.binding, f.request)


@pytest.mark.parametrize(
    "change",
    [
        "queue",
        "receipt_set",
        "deadline",
        "closed",
        "cancel",
        "post_cancel",
        "pending",
        "retry_limit",
    ],
)
async def test_delivery_native_verifier_rejects_unrelated_phase_receipts_or_attempt(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = delivery_native_fixture(monkeypatch)
    if change == "queue":
        f.info.task_queue = TASK_CONTROL_TASK_QUEUE
    elif change == "receipt_set":
        f.state = f.state.model_copy(update={"request_checksum": "f" * 64})
    elif change == "deadline":
        f.state = f.state.model_copy(update={"deadline": datetime.now(UTC) - timedelta(seconds=1)})
    elif change == "closed":
        f.description.status = WorkflowExecutionStatus.COMPLETED
    elif change == "cancel":
        f.cancelled = True
    elif change == "post_cancel":
        f.cancel_on_describe = True
    elif change == "pending":
        f.pending.state = PendingActivityState.PENDING_ACTIVITY_STATE_SCHEDULED
    else:
        f.info.retry_policy.maximum_attempts = 5
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)


class Fixture:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, step: bool = False) -> None:
        original = plan_request(inputs())
        self.request: (
            TaskAgentDecisionRequest
            | TaskAgentStepRequest
            | TaskAgentDeliveryRequest
            | TaskAgentInputOpenRequest
        ) = original
        self.query_name = STEP_ADMISSION_QUERY if step else PLAN_ADMISSION_QUERY
        if step:
            self.request = TaskAgentStepRequest(
                decision=original,
                step=TaskAgentStep(
                    step_key="inspect",
                    depends_on=(),
                    tool_operations=1,
                    capability=AssetVersionContract.model_validate(
                        {
                            **original.inputs.policy.model_dump(),
                            "kind": "skill",
                        }
                    ),
                ),
            )
        self.binding = ModelExecutionBinding(
            namespace="software",
            workflow_id="task",
            run_id="run",
            run_generation=1,
            workflow_type=TASK_WORKFLOW_NAME,
            workflow_task_queue=TASK_WORKFLOW_TASK_QUEUE,
            workflow_build_id="software-build",
        )
        self.info = SimpleNamespace(
            is_local=False,
            task_token=b"synthetic",
            attempt=1,
            activity_type=EXECUTE_STEP if step else LOAD_PLAN,
            activity_id="plan",
            task_queue=TASK_CONTROL_TASK_QUEUE,
            namespace="software",
            workflow_namespace="software",
            workflow_id="task",
            workflow_run_id="run",
            workflow_type=TASK_WORKFLOW_NAME,
            heartbeat_timeout=timedelta(seconds=10 if step else 5),
            start_to_close_timeout=timedelta(seconds=60 if step else 10),
            schedule_to_close_timeout=timedelta(seconds=180 if step else 30),
            retry_policy=SimpleNamespace(maximum_attempts=3),
        )
        self.state = (TaskAgentStepAdmission if step else TaskAgentPlanAdmission)(
            request_checksum=(
                task_step_request_checksum(self.request)
                if isinstance(self.request, TaskAgentStepRequest)
                else task_plan_request_checksum(self.request)
            ),
            activity_id="plan",
            workflow_build_id="software-build",
            run_generation=1,
            cancel_requested=False,
            deadline=datetime.now(UTC) + timedelta(minutes=1),
        )
        self.pending = SimpleNamespace(
            activity_id="plan",
            activity_type=SimpleNamespace(name=EXECUTE_STEP if step else LOAD_PLAN),
            attempt=1,
            maximum_attempts=3,
            paused=False,
            state=PendingActivityState.PENDING_ACTIVITY_STATE_STARTED,
        )
        self.description = SimpleNamespace(
            namespace="software",
            id="task",
            run_id="run",
            workflow_type=TASK_WORKFLOW_NAME,
            task_queue=TASK_WORKFLOW_TASK_QUEUE,
            status=WorkflowExecutionStatus.RUNNING,
            raw_description=SimpleNamespace(pending_activities=[self.pending]),
        )
        self.namespace, self.cancelled, self.shutdown = "software", False, False
        self.events: list[str] = []
        self.query_failure: Exception | None = None
        self.cancel_on_describe = False
        self.verifier: (
            TemporalTaskAgentStepVerifier
            | TemporalTaskAgentPlanVerifier
            | TemporalTaskAgentDeliveryVerifier
            | TemporalTaskAgentInputOpenVerifier
        ) = (TemporalTaskAgentStepVerifier if step else TemporalTaskAgentPlanVerifier)(
            cast(Client, self)
        )
        monkeypatch.setattr(activity, "in_activity", lambda: True)
        monkeypatch.setattr(activity, "info", lambda: cast(activity.Info, self.info))
        monkeypatch.setattr(activity, "is_cancelled", lambda: self.cancelled)
        monkeypatch.setattr(activity, "is_worker_shutdown", lambda: self.shutdown)

    def get_workflow_handle(self, identity: str, *, run_id: str) -> "Fixture":
        assert (identity, run_id) == ("task", "run")
        return self

    async def query(self, name: str, **kwargs: Any) -> TaskAgentPlanAdmission:
        assert name == self.query_name
        assert kwargs["reject_condition"] == QueryRejectCondition.NOT_OPEN
        self.events.append("query")
        if self.query_failure:
            raise self.query_failure
        return self.state

    async def describe(self, **_: Any) -> Any:
        self.events.append("describe")
        self.cancelled = self.cancel_on_describe
        return self.description


@pytest.fixture(params=[False, True], ids=["plan", "step"])
def native_profile(request: pytest.FixtureRequest) -> bool:
    return bool(request.param)


async def test_each_read_uses_fixed_run_query_then_native_pending_attempt(
    monkeypatch: pytest.MonkeyPatch,
    native_profile: bool,
) -> None:
    f = Fixture(monkeypatch, step=native_profile)
    for _ in range(2):
        await f.verifier.verify(f.binding, f.request)
    assert f.events == ["query", "describe", "query", "describe"]


@pytest.mark.parametrize(
    "change",
    [
        "outside",
        "local",
        "queue",
        "type",
        "run",
        "namespace",
        "workflow",
        "attempt",
        "cancel",
        "shutdown",
        "heartbeat",
        "start_timeout",
        "schedule_timeout",
        "retry",
    ],
)
async def test_native_context_cannot_impersonate_plan_read(
    monkeypatch: pytest.MonkeyPatch,
    native_profile: bool,
    change: str,
) -> None:
    f = Fixture(monkeypatch, step=native_profile)
    if change == "outside":
        monkeypatch.setattr(activity, "in_activity", lambda: False)
    elif change == "cancel":
        f.cancelled = True
    elif change == "shutdown":
        f.shutdown = True
    elif change == "workflow":
        f.binding = f.binding.model_copy(update={"workflow_type": "other"})
    elif change == "retry":
        f.info.retry_policy.maximum_attempts = 0
    else:
        field, value = {
            "local": ("is_local", True),
            "queue": ("task_queue", "other"),
            "type": ("activity_type", "other"),
            "run": ("workflow_run_id", "old"),
            "namespace": ("workflow_namespace", "other"),
            "attempt": ("attempt", 4),
            "heartbeat": ("heartbeat_timeout", None),
            "start_timeout": (
                "start_to_close_timeout",
                timedelta(seconds=61 if native_profile else 11),
            ),
            "schedule_timeout": (
                "schedule_to_close_timeout",
                timedelta(seconds=181 if native_profile else 31),
            ),
        }[change]
        setattr(f.info, field, value)
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)
    assert not f.events


@pytest.mark.parametrize(
    "change", ["request", "activity", "build", "generation", "cancel", "deadline"]
)
async def test_native_query_requires_exact_current_decision_and_deadline(
    monkeypatch: pytest.MonkeyPatch,
    native_profile: bool,
    change: str,
) -> None:
    f = Fixture(monkeypatch, step=native_profile)
    field, value = {
        "request": ("request_checksum", "f" * 64),
        "activity": ("activity_id", "old"),
        "build": ("workflow_build_id", "other"),
        "generation": ("run_generation", 2),
        "cancel": ("cancel_requested", True),
        "deadline": ("deadline", datetime.now(UTC) - timedelta(seconds=1)),
    }[change]
    f.state = f.state.model_copy(update={field: value})
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)
    assert f.events == ["query"]


@pytest.mark.parametrize(
    "change",
    ["closed", "run", "missing", "duplicate", "attempt", "type", "cap", "paused", "cancel"],
)
async def test_native_describe_must_show_one_current_started_attempt(
    monkeypatch: pytest.MonkeyPatch,
    native_profile: bool,
    change: str,
) -> None:
    f = Fixture(monkeypatch, step=native_profile)
    if change == "closed":
        f.description.status = WorkflowExecutionStatus.COMPLETED
    elif change == "run":
        f.description.run_id = "old"
    elif change in {"missing", "duplicate"}:
        f.description.raw_description.pending_activities = (
            [] if change == "missing" else [f.pending, f.pending]
        )
    elif change == "type":
        f.pending.activity_type.name = "other"
    elif change == "attempt":
        f.pending.attempt = 2
    elif change == "cap":
        f.pending.maximum_attempts = 0
    elif change == "paused":
        f.pending.paused = True
    else:
        f.pending.state = PendingActivityState.PENDING_ACTIVITY_STATE_CANCEL_REQUESTED
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)
    assert f.events == ["query", "describe"]


@pytest.mark.parametrize("failure", [TimeoutError, ValueError])
async def test_unavailable_native_query_exposes_only_bounded_reason(
    monkeypatch: pytest.MonkeyPatch,
    native_profile: bool,
    failure: type[Exception],
) -> None:
    f = Fixture(monkeypatch, step=native_profile)
    f.query_failure = failure("synthetic-private-data")
    with pytest.raises(ModelExecutionProofRejected) as caught:
        await f.verifier.verify(f.binding, f.request)
    assert "private-data" not in str(caught.value)


async def test_cancel_during_describe_cannot_return_stale_permission(
    monkeypatch: pytest.MonkeyPatch,
    native_profile: bool,
) -> None:
    f = Fixture(monkeypatch, step=native_profile)
    f.cancel_on_describe = True
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)


@pytest.mark.parametrize("number", [1, 2, 3])
async def test_attempt_identity_is_observed_from_the_pending_sdk_activity(
    monkeypatch: pytest.MonkeyPatch, number: int
) -> None:
    f = Fixture(monkeypatch, step=True)
    f.info.attempt = f.pending.attempt = number
    verifier = TemporalTaskAgentStepVerifier(cast(Client, f))
    assert isinstance(f.request, TaskAgentStepRequest)
    result = await verifier.native_attempt(f.binding, f.request)
    assert (
        result.binding == f.binding
        and result.attempt == number
        and result.activity_id == f.info.activity_id
    )
    assert result.request_checksum == task_step_request_checksum(f.request)
    assert f.events == ["query", "describe"]
    assert "task_token" not in result.model_dump_json()


def opening_native_fixture(monkeypatch: pytest.MonkeyPatch) -> Fixture:
    f = Fixture(monkeypatch)
    assert isinstance(f.request, TaskAgentDecisionRequest)
    f.request = f.request.model_copy(
        update={
            "inputs": f.request.inputs.model_copy(
                update={"deadline": datetime.now(UTC) + timedelta(minutes=1)}
            )
        }
    )
    request = TaskAgentInputOpenRequest(
        decision=f.request,
        plan_checksum="a" * 64,
        input_round=1,
        assignee_principal_id=uuid4(),
        deadline_at=datetime.now(UTC) + timedelta(hours=23),
        correlation_id="software",
        trace_id="software",
    )
    f.request = request
    f.query_name = INPUT_OPEN_ADMISSION_QUERY
    f.info.activity_type = f.pending.activity_type.name = OPEN_INPUT
    f.state = TaskAgentInputOpenAdmission(
        request_checksum=task_agent_input_open_checksum(request),
        activity_id="plan",
        workflow_build_id=f.binding.workflow_build_id,
        run_generation=1,
        deadline=request.decision.inputs.deadline,
        cancel_requested=False,
    )
    f.verifier = TemporalTaskAgentInputOpenVerifier(cast(Client, f))
    return f


async def test_input_opening_proves_exact_current_frame_and_actual_pending_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = opening_native_fixture(monkeypatch)
    await f.verifier.verify(f.binding, f.request)
    assert f.events == ["query", "describe"]


@pytest.mark.parametrize(
    "change",
    [
        "legacy_type",
        "queue",
        "body",
        "assignee",
        "round",
        "human_deadline",
        "generation",
        "cancel",
        "deadline",
        "closed",
        "pending",
        "attempt",
        "retry_cap",
        "late_cancel",
        "state_deadline",
        "expired_model_deadline",
    ],
)
async def test_input_opening_cannot_borrow_plan_phase_or_old_current_run(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = opening_native_fixture(monkeypatch)
    assert isinstance(f.request, TaskAgentInputOpenRequest)
    if change == "legacy_type":
        f.info.activity_type = LOAD_PLAN
    elif change == "queue":
        f.info.task_queue = TASK_TOOL_TASK_QUEUE
    elif change in {"body", "assignee", "human_deadline"}:
        field, value = {
            "body": ("plan_checksum", "b" * 64),
            "assignee": ("assignee_principal_id", uuid4()),
            "human_deadline": ("deadline_at", datetime.now(UTC) + timedelta(hours=2)),
        }[change]
        f.request = f.request.model_copy(update={field: value})
    elif change == "round":
        f.request = f.request.model_copy(update={"input_round": 2})
    elif change == "generation":
        f.state = f.state.model_copy(update={"run_generation": 2})
    elif change == "cancel":
        f.state = f.state.model_copy(update={"cancel_requested": True})
    elif change == "deadline":
        f.state = f.state.model_copy(update={"deadline": datetime.now(UTC) - timedelta(seconds=1)})
    elif change == "closed":
        f.description.status = WorkflowExecutionStatus.COMPLETED
    elif change == "pending":
        f.pending.state = PendingActivityState.PENDING_ACTIVITY_STATE_SCHEDULED
    elif change == "attempt":
        f.pending.attempt = 2
    elif change == "state_deadline":
        f.state = f.state.model_copy(update={"deadline": f.state.deadline + timedelta(seconds=1)})
    elif change == "expired_model_deadline":
        f.request = f.request.model_copy(
            update={
                "decision": f.request.decision.model_copy(
                    update={
                        "inputs": f.request.decision.inputs.model_copy(
                            update={"deadline": datetime.now(UTC) - timedelta(seconds=1)}
                        )
                    }
                )
            }
        )
    elif change == "retry_cap":
        f.pending.maximum_attempts = 4
    else:
        f.cancel_on_describe = True
    with pytest.raises(ModelExecutionProofRejected):
        await f.verifier.verify(f.binding, f.request)
