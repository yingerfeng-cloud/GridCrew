"""Read-only timing extraction for the original Task's bounded human wait protocols."""

import hashlib
from datetime import datetime
from importlib.resources import files
from typing import Literal, Protocol, TypeVar

from gridcrew_contracts.evaluation_native import (
    EvaluationNativeActivity,
    EvaluationNativeTarget,
    NativeDeliveryFact,
    NativeResumeFact,
    NativeStepFact,
)
from gridcrew_contracts.evaluation_timings import (
    NativeClockInstant,
    NativeHumanWait,
    NativeRunTiming,
)
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from gridcrew_contracts.task_agent_input_opening import TaskAgentInputOpenRequest
from gridcrew_contracts.task_agent_review import TaskAgentReviewRequest
from gridcrew_contracts.task_commands import ApprovalWorkflowOutcome, OpenInputRequestInput
from gridcrew_domain.assembly import payload_checksum
from temporalio.api.common.v1 import Payloads
from temporalio.api.history.v1 import HistoryEvent

from gridcrew_temporal_workflows.constants import (
    APPROVAL_WORKFLOW_NAME,
    TASK_COMPENSATION_PENDING_ACTIVITY_NAME,
    TASK_OPEN_INPUT_ACTIVITY_NAME,
    TASK_RECOVERY_ACCEPT_ACTIVITY_NAME,
    TASK_TIMEOUT_INPUT_ACTIVITY_NAME,
    TASK_WORKFLOW_NAME,
    TASK_WORKFLOW_TASK_QUEUE,
)
from gridcrew_temporal_workflows.evaluation_clock_events import NativeClocks, reject_clock
from gridcrew_temporal_workflows.task_agent import ESCALATION_PATCH, OPEN_INPUT, REVIEW_INPUT

T = TypeVar("T")


class PayloadDecoder(Protocol):
    async def __call__(self, payloads: Payloads, cls: type[T]) -> T: ...


def native_timing_extractor_checksum() -> str:
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                (
                    "gridcrew_temporal_workflows",
                    (
                        "evaluation_timings.py",
                        "evaluation_clock_events.py",
                        "evaluation_history.py",
                        "task.py",
                        "task_agent.py",
                    ),
                ),
                (
                    "gridcrew_contracts",
                    (
                        "evaluation_timings.py",
                        "evaluation_native.py",
                        "task_commands.py",
                        "task_agent_input_opening.py",
                        "task_agent_resume.py",
                        "task_agent_review.py",
                        "task_agent_approval_round.py",
                        "task_agent_approval_execution.py",
                        "task_agent_escalation_origin.py",
                    ),
                ),
            )
            for name in names
        }
    )


class TaskWaitClocks:
    def __init__(
        self,
        target: EvaluationNativeTarget,
        events: list[HistoryEvent],
        activities: tuple[EvaluationNativeActivity, ...],
        decode: PayloadDecoder,
    ) -> None:
        self.target, self.events, self.activities, self.decode = target, events, activities, decode
        self.clock = NativeClocks(events)
        self.waits: list[NativeHumanWait] = []
        self.unresolved: set[int] = set()
        self.resumptions: set[int] = set()

    def context(self, inputs: ModelCallInputs) -> None:
        c, t = inputs.context, self.target
        if (
            c.scope.tenant_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            c.owner_id,
            c.actor_principal_id,
            c.run_generation,
            c.release.checksum,
        ) != (
            t.tenant_id,
            t.organization_id,
            t.workspace_id,
            t.task_id,
            t.execution_principal_id,
            t.run_generation,
            t.release_checksum,
        ):
            raise reject_clock()

    def cancel_end(self) -> NativeClockInstant | None:
        for event in self.events:
            if event.HasField("workflow_execution_cancel_requested_event_attributes"):
                return self.clock.handled_after(event.event_id)
        if self.events[-1].WhichOneof("attributes") in {
            "workflow_execution_terminated_event_attributes",
            "workflow_execution_timed_out_event_attributes",
        }:
            return self.clock.instant(self.events[-1])
        return None

    def add(
        self,
        kind: Literal["input", "approval"],
        openings: tuple[int, ...],
        start: NativeClockInstant | None,
        end: NativeClockInstant | None,
        *,
        paused: datetime | None = None,
        resumed: datetime | None = None,
    ) -> None:
        if start is None or end is None:
            self.unresolved.update(openings)
            return
        if (paused is not None and not self.clock.matches(start, paused)) or (
            resumed is not None and not self.clock.matches(end, resumed)
        ):
            raise reject_clock()
        self.waits.append(
            NativeHumanWait(
                kind=kind,
                opening_event_id=openings[0],
                start=start,
                end=end,
                covered_opening_events=openings,
            )
        )

    async def inputs(self) -> None:
        for key, event in self.clock.schedules.items():
            a = event.activity_task_scheduled_event_attributes
            if a.activity_type.name in {
                TASK_OPEN_INPUT_ACTIVITY_NAME,
                TASK_RECOVERY_ACCEPT_ACTIVITY_NAME,
                TASK_COMPENSATION_PENDING_ACTIVITY_NAME,
            }:
                # Older/manual compensation waits lack this Agent clock protocol.
                self.unresolved.add(key)
            if a.activity_type.name != OPEN_INPUT:
                continue
            opening = await self.decode(a.input, TaskAgentInputOpenRequest)
            self.context(opening.decision.inputs)
            terminal = self.clock.terminals.get(key)
            if terminal is None:
                self.unresolved.add(key)
                continue
            if not terminal.HasField("activity_task_completed_event_attributes"):
                continue  # Opening failed; the runtime never paused automatic credit.
            actual = await self.decode(
                terminal.activity_task_completed_event_attributes.result, OpenInputRequestInput
            )
            if actual != opening.opened_input():
                raise reject_clock()
            start = self.clock.handled_after(terminal.event_id)
            resumptions = [
                v
                for v in self.activities
                if isinstance(v.fact, NativeResumeFact)
                and v.fact.request.previous.inputs == opening.decision.inputs
            ]
            if len(resumptions) > 1:
                raise reject_clock()
            if resumptions:
                resumed = resumptions[0]
                self.resumptions.add(resumed.scheduled_event_id)
                assert isinstance(resumed.fact, NativeResumeFact)
                r = resumed.fact.request
                self.add(
                    "input",
                    (key,),
                    start,
                    self.clock.scheduled_clock(self.clock.schedules[resumed.scheduled_event_id]),
                    paused=r.paused_at,
                    resumed=r.resumed_at,
                )
                continue
            timeouts = [
                e
                for e in self.clock.schedules.values()
                if e.event_id > terminal.event_id
                and e.activity_task_scheduled_event_attributes.activity_type.name
                == TASK_TIMEOUT_INPUT_ACTIVITY_NAME
            ]
            end = None
            for timed in timeouts:
                value = await self.decode(
                    timed.activity_task_scheduled_event_attributes.input, OpenInputRequestInput
                )
                if value == actual:
                    end = self.clock.scheduled_clock(timed)
                    break
            if start is not None and start.timestamp_ns // 1000 >= self.clock.datetime_microseconds(
                opening.decision.inputs.deadline
            ):
                continue  # No positive credit; the runtime fails before waiting.
            self.add("input", (key,), start, end or self.cancel_end())

    def has_patch(self, patch: str) -> bool:
        for e in self.events:
            if not e.HasField("marker_recorded_event_attributes"):
                continue
            a = e.marker_recorded_event_attributes
            if a.marker_name != "core_patch":
                continue
            value = a.details.get("patch-data")
            if value is None or len(value.payloads) != 1:
                raise reject_clock()
            data = decode_json(value.payloads[0].data, max_bytes=4096, max_depth=4, max_nodes=16)
            if isinstance(data, dict) and data.get("id") == patch:
                return True
        return False

    async def approvals(self) -> None:
        children: dict[int, TaskAgentApprovalWorkflowInput] = {}
        terminals: dict[int, HistoryEvent] = {}
        child_starts: dict[int, HistoryEvent] = {}
        for e in self.events:
            if e.HasField("child_workflow_execution_started_event_attributes"):
                key = e.child_workflow_execution_started_event_attributes.initiated_event_id
                if key in child_starts:
                    raise reject_clock()
                child_starts[key] = e
            if e.HasField("start_child_workflow_execution_initiated_event_attributes"):
                a = e.start_child_workflow_execution_initiated_event_attributes
                if a.workflow_type.name != APPROVAL_WORKFLOW_NAME:
                    self.unresolved.add(e.event_id)
                    continue
                raw = (
                    decode_json(
                        a.input.payloads[0].data, max_bytes=262144, max_depth=24, max_nodes=32768
                    )
                    if len(a.input.payloads) == 1
                    else None
                )
                if (
                    not isinstance(raw, dict)
                    or raw.get("profile") != "gridcrew.task.agent.approval-workflow.v1"
                ):
                    self.unresolved.add(e.event_id)
                    continue
                frame = await self.decode(a.input, TaskAgentApprovalWorkflowInput)
                t, p = self.target, frame.parent
                if (
                    frame.tenant_id,
                    frame.task_id,
                    frame.execution_principal_id,
                    p.namespace,
                    p.workflow_id,
                    p.run_id,
                    p.run_generation,
                    p.workflow_type,
                    p.workflow_task_queue,
                    a.workflow_id,
                    a.task_queue.name,
                ) != (
                    t.tenant_id,
                    t.task_id,
                    t.execution_principal_id,
                    t.namespace,
                    t.workflow_id,
                    t.run_id,
                    t.run_generation,
                    TASK_WORKFLOW_NAME,
                    TASK_WORKFLOW_TASK_QUEUE,
                    frame.child_workflow_id,
                    TASK_WORKFLOW_TASK_QUEUE,
                ):
                    raise reject_clock()
                children[e.event_id] = frame
            for field in (
                "child_workflow_execution_completed_event_attributes",
                "child_workflow_execution_failed_event_attributes",
                "child_workflow_execution_canceled_event_attributes",
                "child_workflow_execution_timed_out_event_attributes",
                "child_workflow_execution_terminated_event_attributes",
                "start_child_workflow_execution_failed_event_attributes",
            ):
                if e.HasField(field):
                    key = getattr(e, field).initiated_event_id
                    if key in terminals:
                        raise reject_clock()
                    terminals[key] = e
        reviews: dict[str, tuple[HistoryEvent, TaskAgentReviewRequest]] = {}
        for e in self.clock.schedules.values():
            activity_attributes = e.activity_task_scheduled_event_attributes
            if activity_attributes.activity_type.name == REVIEW_INPUT:
                r = await self.decode(activity_attributes.input, TaskAgentReviewRequest)
                self.context(r.previous.inputs)
                if r.frame.child_workflow_id in reviews:
                    raise reject_clock()
                reviews[r.frame.child_workflow_id] = (e, r)
                terminal = self.clock.terminals.get(e.event_id)
                for activity in self.activities:
                    fact = activity.fact
                    if (
                        not isinstance(fact, NativeResumeFact)
                        or fact.request.previous != r.previous
                    ):
                        continue
                    if (
                        fact.request.paused_at != r.paused_at
                        or fact.request.resumed_at != r.resumed_at
                        or terminal is None
                        or not terminal.HasField("activity_task_completed_event_attributes")
                        or activity.scheduled_event_id <= terminal.event_id
                    ):
                        raise reject_clock()
                    self.resumptions.add(activity.scheduled_event_id)
        if set(reviews) - {f.child_workflow_id for f in children.values()}:
            raise reject_clock()
        for key, terminal in terminals.items():
            if key not in children or terminal.HasField(
                "start_child_workflow_execution_failed_event_attributes"
            ):
                continue
            child_start = child_starts.get(key)
            attribute_name = terminal.WhichOneof("attributes")
            assert attribute_name is not None
            attr = getattr(terminal, attribute_name)
            if (
                child_start is None
                or attr.started_event_id != child_start.event_id
                or attr.workflow_execution
                != child_start.child_workflow_execution_started_event_attributes.workflow_execution
                or attr.workflow_execution.workflow_id != children[key].child_workflow_id
            ):
                raise reject_clock()
        consumed: set[int] = set()
        for key, initial in children.items():
            if key in consumed:
                continue
            if initial.preparation.escalation_origin is not None:
                self.unresolved.add(key)
                continue
            group = [key]
            last, frame = key, initial
            extensions = [
                (k, f)
                for k, f in children.items()
                if f.preparation.escalation_origin is not None
                and f.preparation.escalation_origin.source_child_workflow_id
                == initial.child_workflow_id
            ]
            if len(extensions) > 1:
                raise reject_clock()
            start = self.clock.command_clock(
                self.clock.events[
                    key
                ].start_child_workflow_execution_initiated_event_attributes.workflow_task_completed_event_id
            )
            if extensions:
                last, frame = extensions[0]
                origin = frame.preparation.escalation_origin
                assert origin is not None
                original_terminal = terminals.get(key)
                if original_terminal is None or not original_terminal.HasField(
                    "child_workflow_execution_completed_event_attributes"
                ):
                    raise reject_clock()
                result = original_terminal.child_workflow_execution_completed_event_attributes
                outcome = await self.decode(result.result, ApprovalWorkflowOutcome)
                if (
                    last <= original_terminal.event_id
                    or outcome.decision != "timed_out"
                    or (outcome.approval_id, outcome.round, outcome.subject_digest)
                    != (
                        initial.approval_id,
                        initial.round,
                        initial.subject_digest,
                    )
                    or result.workflow_execution.run_id != origin.source_child_run_id
                    or payload_checksum(outcome.model_dump(mode="json"))
                    != origin.timeout_outcome_checksum
                    or origin.source_document_checksum != initial.preparation.document_checksum
                    or origin.source_subject_digest != initial.subject_digest
                    or origin.source_operation_id != initial.preparation.operation_id
                    or frame.parent != initial.parent
                    or frame.approver_principal_id != initial.escalation_principal_id
                    or not self.clock.matches(start, origin.paused_at)
                ):
                    raise reject_clock()
                group.append(last)
            consumed.update(group)
            terminal = terminals.get(last)
            if terminal is None:
                self.add("approval", tuple(group), start, self.cancel_end())
                continue
            final_outcome: ApprovalWorkflowOutcome | None = None
            if terminal.HasField("child_workflow_execution_completed_event_attributes"):
                result = terminal.child_workflow_execution_completed_event_attributes
                final_outcome = await self.decode(result.result, ApprovalWorkflowOutcome)
                if (
                    final_outcome.approval_id,
                    final_outcome.round,
                    final_outcome.subject_digest,
                    result.workflow_execution.workflow_id,
                ) != (
                    frame.approval_id,
                    frame.round,
                    frame.subject_digest,
                    frame.child_workflow_id,
                ):
                    raise reject_clock()
            reviewed = reviews.get(frame.child_workflow_id)
            if reviewed is not None:
                scheduled, review = reviewed
                if (
                    review.frame != frame
                    or review.outcome != final_outcome
                    or scheduled.event_id <= terminal.event_id
                ):
                    raise reject_clock()
                self.add(
                    "approval",
                    tuple(group),
                    start,
                    self.clock.scheduled_clock(scheduled),
                    paused=review.paused_at,
                    resumed=review.resumed_at,
                )
                continue
            approved = []
            for activity in self.activities:
                fact = activity.fact
                if isinstance(fact, (NativeStepFact, NativeDeliveryFact)):
                    approval = fact.request.approval
                    if (
                        approval is not None
                        and approval.child_workflow_id == frame.child_workflow_id
                    ):
                        approved.append((activity, approval))
            if approved:
                activity, approval = approved[0]
                child_execution = terminal.child_workflow_execution_completed_event_attributes
                child_run_id = child_execution.workflow_execution.run_id
                if (
                    final_outcome is None
                    or final_outcome.decision not in {"approved", "conditionally_approved"}
                    or approval.outcome_checksum
                    != payload_checksum(final_outcome.model_dump(mode="json"))
                    or approval.child_run_id != child_run_id
                    or activity.scheduled_event_id <= terminal.event_id
                    or any(a != approval for _, a in approved)
                ):
                    raise reject_clock()
                self.add(
                    "approval",
                    tuple(group),
                    start,
                    self.clock.scheduled_clock(self.clock.schedules[activity.scheduled_event_id]),
                    paused=approval.paused_at,
                    resumed=approval.resumed_at,
                )
                continue
            blocked = (
                final_outcome is not None
                and final_outcome.decision == "timed_out"
                and self.has_patch(ESCALATION_PATCH)
            )
            self.add(
                "approval",
                tuple(group),
                start,
                self.cancel_end()
                if blocked
                else self.clock.handled_after(terminal.event_id) or self.cancel_end(),
            )


async def extract_native_timings(
    target: EvaluationNativeTarget,
    events: list[HistoryEvent],
    activities: tuple[EvaluationNativeActivity, ...],
    checksum: str,
    *,
    closed: bool,
    decode: PayloadDecoder,
) -> NativeRunTiming:
    reader = TaskWaitClocks(target, events, activities, decode)
    await reader.inputs()
    await reader.approvals()
    reader.unresolved.update(
        a.scheduled_event_id
        for a in activities
        if isinstance(a.fact, NativeResumeFact) and a.scheduled_event_id not in reader.resumptions
    )
    return NativeRunTiming(
        history_checksum=checksum,
        extractor_checksum=native_timing_extractor_checksum(),
        start=reader.clock.instant(events[0]),
        close=reader.clock.instant(events[-1]) if closed else None,
        activities=reader.clock.activities(),
        human_waits=tuple(reader.waits),
        unresolved_wait_events=tuple(sorted(reader.unresolved)),
    )
