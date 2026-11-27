"""Reconcile an approval child's reference-only messages with its protected preparation."""

import base64
from datetime import UTC, datetime
from uuid import UUID

from google.protobuf.message import Message
from gridcrew_contracts.evaluation_history_boundary import NativeHistoryDescendantRun
from gridcrew_contracts.evaluation_history_member_claims import (
    HistoryMemberClaim,
    HistoryRunMemberClaims,
    HistoryRuntimeMemberSources,
    MemberViolation,
)
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.evaluation_native import EvaluationNativeRun
from gridcrew_contracts.task_agent_approval_round import TaskAgentApprovalWorkflowInput
from temporalio.api.common.v1 import Payloads, WorkflowExecution
from temporalio.api.history.v1 import HistoryEvent
from temporalio.contrib.pydantic import pydantic_data_converter

from gridcrew_application import InvalidMutation
from gridcrew_application import evaluation_history_member_claims as shared
from gridcrew_application.evaluation_history_member_claims import reconcile_history_member_claims


def approval_family_members(
    root: EvaluationNativeRun,
    child: NativeHistoryDescendantRun,
    parent: NativeHistoryMemberInventory,
    inventory: NativeHistoryMemberInventory,
    frame: TaskAgentApprovalWorkflowInput | None,
    runtime: HistoryRuntimeMemberSources | None,
    parent_runtime: HistoryRuntimeMemberSources | None,
    original_parent: HistoryRunMemberClaims,
) -> tuple[HistoryRunMemberClaims, HistoryRunMemberClaims]:
    report = observe_approval_members(
        root, child, parent, inventory, frame, runtime, parent_runtime
    )
    if (
        report.status != "covered"
        or child.status != "canceled"
        or frame is None
        or inventory.history_checksum is None
    ):
        return original_parent, report
    if (original_parent.run_id, original_parent.inventory_checksum) != (
        parent.owner.run_id,
        parent.members_checksum,
    ):
        raise InvalidMutation("Approval parent claims belong to another native inventory")
    # The child verifier has checked its entire History and compared its startup
    # payload to the SQL preparation. Use those exact bytes to check the parent.
    child_events = [
        HistoryEvent.FromString(base64.b64decode(e.raw_event_base64, validate=True))
        for e in inventory.events
    ]
    start = child_events[0].workflow_execution_started_event_attributes
    cancel_requests = [
        e.workflow_execution_cancel_requested_event_attributes
        for e in child_events
        if e.HasField("workflow_execution_cancel_requested_event_attributes")
    ]
    if len(cancel_requests) != 1 or not child_events[-1].HasField(
        "workflow_execution_canceled_event_attributes"
    ):
        return original_parent, report
    request_id = cancel_requests[0].external_initiated_event_id
    if cancel_requests[0].external_workflow_execution != WorkflowExecution(
        workflow_id=root.target.workflow_id, run_id=root.target.run_id
    ):
        return original_parent, report
    execution = WorkflowExecution(workflow_id=child.workflow_id, run_id=child.run_id)
    start_id = child.initiated_event_id
    events = [
        HistoryEvent.FromString(base64.b64decode(e.raw_event_base64, validate=True))
        for e in parent.events
    ]
    if not (0 < start_id < request_id <= len(events)):
        return original_parent, report
    started_id = None
    fields: dict[int, dict[str, str]] = {}
    for event in events:
        kind = event.WhichOneof("attributes")
        if kind is None:
            continue
        attrs = getattr(event, kind)
        if (getattr(attrs, "namespace", None), getattr(attrs, "namespace_id", None)) != (
            child.namespace,
            start.parent_workflow_namespace_id,
        ):
            continue
        values: dict[str, object] = {
            "namespace": child.namespace,
            "namespace_id": start.parent_workflow_namespace_id,
        }
        if (
            kind == "start_child_workflow_execution_initiated_event_attributes"
            and event.event_id == start_id
        ):
            values.update(
                workflow_id=child.workflow_id,
                workflow_type=start.workflow_type,
                task_queue=start.task_queue,
                input=start.input,
                header=start.header,
                workflow_run_timeout=start.workflow_run_timeout,
                workflow_task_timeout=start.workflow_task_timeout,
            )
        elif (
            kind == "child_workflow_execution_started_event_attributes"
            and attrs.initiated_event_id == start_id
        ):
            values.update(
                workflow_execution=execution,
                workflow_type=start.workflow_type,
                initiated_event_id=start_id,
                header=start.header,
            )
        elif (
            kind == "request_cancel_external_workflow_execution_initiated_event_attributes"
            and event.event_id == request_id
        ):
            values.update(workflow_execution=execution, child_workflow_only=True)
        elif (
            kind == "external_workflow_execution_cancel_requested_event_attributes"
            and attrs.initiated_event_id == request_id
        ):
            values.update(workflow_execution=execution, initiated_event_id=request_id)
        elif (
            kind == "child_workflow_execution_canceled_event_attributes"
            and started_id
            and attrs.initiated_event_id == start_id
        ):
            values.update(
                workflow_execution=execution,
                workflow_type=start.workflow_type,
                initiated_event_id=start_id,
                started_event_id=started_id,
                details=child_events[-1].workflow_execution_canceled_event_attributes.details,
            )
        else:
            continue
        if any(getattr(attrs, name) != value for name, value in values.items()):
            continue
        if kind == "child_workflow_execution_started_event_attributes":
            started_id = event.event_id
        fields[event.event_id] = {
            attrs.DESCRIPTOR.fields_by_name[name].full_name: name for name in values
        }
    extra = []
    missing = set(original_parent.unclaimed_member_ids)
    for member in parent.members:
        if member.member_id not in missing or member.event_id not in fields:
            continue
        matched = next(
            (
                fields[member.event_id][p.field_descriptor]
                for p in member.path
                if p.field_descriptor and p.field_descriptor in fields[member.event_id]
            ),
            None,
        )
        proof = shared._framework_semantic(
            member, root, parent, parent_runtime, registered_event=True
        )
        if matched is not None:
            proof = (
                ("preparation", "complete_allowed_payload", frame.preparation.document_checksum)
                if matched == "input"
                else ("sdk_sequence", "native_event_relation", inventory.history_checksum)
            )
        if proof is not None:
            family, meaning, checksum = proof
            extra.append(
                HistoryMemberClaim(
                    member_id=member.member_id,
                    value_checksum=member.value_checksum,
                    source_family=family,
                    semantic=meaning,
                    source_checksum=checksum,
                )
            )
    return reconcile_history_member_claims(
        parent,
        (*original_parent.claims, *extra),
        violation_codes=original_parent.violation_codes,
        unverified_codes=tuple(
            c for c in original_parent.unverified_codes if c != "members_without_allowed_source"
        ),
    ), report


def observe_approval_members(
    root: EvaluationNativeRun,
    child: NativeHistoryDescendantRun,
    parent: NativeHistoryMemberInventory,
    inventory: NativeHistoryMemberInventory,
    frame: TaskAgentApprovalWorkflowInput | None,
    runtime: HistoryRuntimeMemberSources | None,
    parent_runtime: HistoryRuntimeMemberSources | None = None,
) -> HistoryRunMemberClaims:
    if frame is None or not inventory.events or child.initiated_event_id > len(parent.events):
        return reconcile_history_member_claims(inventory, ())
    target = root.target
    if (
        (frame.task_id, frame.tenant_id, frame.execution_principal_id)
        != (target.task_id, target.tenant_id, target.execution_principal_id)
        or (frame.parent.namespace, frame.parent.workflow_id, frame.parent.run_id)
        != (child.namespace, child.parent_workflow_id, child.parent_run_id)
        or (frame.parent.namespace, frame.parent.workflow_id, frame.parent.run_id)
        != (target.namespace, target.workflow_id, target.run_id)
        or (frame.parent.run_generation, frame.parent.workflow_build_id)
        != (target.run_generation, target.workflow_build_id)
        or (frame.parent.workflow_type, frame.parent.workflow_task_queue)
        != ("DigitalEmployeeTaskWorkflow", "gridcrew.execution.workflow.v1")
        or frame.child_workflow_id != child.workflow_id
        or (child.workflow_id, child.run_id)
        != (inventory.owner.workflow_id, inventory.owner.run_id)
        or (parent.owner.task_id, parent.owner.tenant_id) != (target.task_id, target.tenant_id)
        or (inventory.owner.namespace, inventory.owner.tenant_id, inventory.owner.task_id)
        != (child.namespace, target.tenant_id, target.task_id)
        or (parent.owner.namespace, parent.owner.workflow_id, parent.owner.run_id)
        != (target.namespace, target.workflow_id, target.run_id)
        or child.initiated_event_id > parent.event_count
        or (parent.history_checksum, inventory.history_checksum)
        != (root.history_checksum, child.observation.history_checksum)
    ):
        raise InvalidMutation("Approval History differs from its original preparation or Task")

    # These are the free text references in the frozen DTO. The remaining fields are
    # typed UUIDs, checksums, timestamps, bounded numbers or closed protocol literals.
    try:
        correlation = UUID(frame.correlation_id)
        trace = UUID(hex=frame.trace_id)
    except ValueError:
        return reconcile_history_member_claims(inventory, ())
    if str(correlation) != frame.correlation_id or trace.hex != frame.trace_id:
        return reconcile_history_member_claims(inventory, ())
    origin = frame.preparation.escalation_origin
    siblings = root.descendant_histories.runs if root.descendant_histories is not None else ()
    if origin is not None and not any(
        (r.workflow_id, r.run_id) == (origin.source_child_workflow_id, origin.source_child_run_id)
        for r in siblings
    ):
        return reconcile_history_member_claims(inventory, ())

    expected = Payloads(payloads=pydantic_data_converter.payload_converter.to_payloads([frame]))
    parent_event = parent.events[child.initiated_event_id - 1]
    initiated = HistoryEvent.FromString(base64.b64decode(parent_event.raw_event_base64))
    link = initiated.start_child_workflow_execution_initiated_event_attributes
    if (
        link.workflow_id != child.workflow_id
        or link.workflow_type.name != "HumanApprovalWorkflow"
        or link.input != expected
    ):
        return reconcile_history_member_claims(
            inventory, (), violation_codes=("independent_original_content_differs",)
        )

    events = [
        HistoryEvent.FromString(base64.b64decode(e.raw_event_base64)) for e in inventory.events
    ]
    start = events[0].workflow_execution_started_event_attributes
    if (
        start.parent_workflow_namespace != target.namespace
        or (start.parent_workflow_execution.workflow_id, start.parent_workflow_execution.run_id)
        != (target.workflow_id, target.run_id)
        or start.parent_initiated_event_id != child.initiated_event_id
        or (start.workflow_type.name, start.task_queue.name)
        != (link.workflow_type.name, link.task_queue.name)
        or (
            runtime is not None
            and (runtime.namespace, runtime.workflow_id, runtime.run_id)
            != (child.namespace, child.workflow_id, child.run_id)
        )
        or (
            parent_runtime is not None
            and (parent_runtime.namespace, parent_runtime.workflow_id, parent_runtime.run_id)
            != (target.namespace, target.workflow_id, target.run_id)
        )
    ):
        raise InvalidMutation("Approval execution differs from the native parent or worker window")
    carriers: dict[int, str] = {}
    # References vary for every execution. Claim the path only after the two
    # independent histories agree on its concrete value and relationship.
    links: dict[int, dict[str, str]] = {}

    def link_fields(event_id: int, attrs: Message, names: tuple[str, ...], checksum: str) -> None:
        for field in names:
            links.setdefault(event_id, {})[attrs.DESCRIPTOR.fields_by_name[field].full_name] = (
                checksum
            )

    link_fields(
        1,
        start,
        ("parent_initiated_event_id", "parent_workflow_namespace", "parent_workflow_execution"),
        root.history_checksum,
    )
    if start.root_workflow_execution == start.parent_workflow_execution:
        parent_start = HistoryEvent.FromString(base64.b64decode(parent.events[0].raw_event_base64))
        root_start = parent_start.workflow_execution_started_event_attributes
        if parent_start.WhichOneof(
            "attributes"
        ) == "workflow_execution_started_event_attributes" and (
            root_start.root_workflow_execution == start.root_workflow_execution
            or (
                not root_start.HasField("root_workflow_execution")
                and not root_start.HasField("parent_workflow_execution")
            )
        ):
            link_fields(1, start, ("root_workflow_execution",), root.history_checksum)
    if (
        link.namespace == target.namespace
        and link.namespace_id
        and link.namespace_id == start.parent_workflow_namespace_id
    ):
        link_fields(1, start, ("parent_workflow_namespace_id",), root.history_checksum)
    activities = []
    begin: set[int] = set()
    began_at: set[int] = set()
    approved_timer: tuple[int, str] | None = None
    single_timer = (
        sum(e.WhichOneof("attributes") == "timer_started_event_attributes" for e in events) == 1
    )
    violations: set[MemberViolation] = set()
    for event in events:
        slot = event.WhichOneof("attributes")
        field = ""
        if slot == "workflow_execution_started_event_attributes" and event.event_id == 1:
            field = "input"
        elif slot == "activity_task_scheduled_event_attributes":
            scheduled = event.activity_task_scheduled_event_attributes
            activities.append(
                shared.ApprovalMemberActivity(
                    event.event_id,
                    scheduled.activity_id,
                    scheduled.activity_type.name,
                    scheduled.task_queue.name,
                )
            )
            if (scheduled.activity_type.name, scheduled.task_queue.name) == (
                "gridcrew.execution.approval.begin.v1",
                "gridcrew.execution.control.v1",
            ):
                begin.add(event.event_id)
                field = "input"
        elif slot == "activity_task_completed_event_attributes":
            if event.activity_task_completed_event_attributes.scheduled_event_id in begin:
                field = "result"
                if event.activity_task_completed_event_attributes.result == expected:
                    began_at.add(event.event_id)
        elif slot == "workflow_execution_cancel_requested_event_attributes":
            cancel = event.workflow_execution_cancel_requested_event_attributes
            index = cancel.external_initiated_event_id
            if 1 <= index <= len(parent.events):
                other = HistoryEvent.FromString(
                    base64.b64decode(parent.events[index - 1].raw_event_base64)
                )
                request = (
                    other.request_cancel_external_workflow_execution_initiated_event_attributes
                )
                if (
                    request.workflow_execution
                    == WorkflowExecution(workflow_id=child.workflow_id, run_id=child.run_id)
                    and request.namespace in {"", child.namespace}
                    and cancel.external_workflow_execution == start.parent_workflow_execution
                ):
                    fields: tuple[str, ...] = (
                        "external_initiated_event_id",
                        "external_workflow_execution",
                    )
                    if (
                        cancel.identity == "history-service"
                    ):  # Temporal 1.31.2 requestCancelExternalExecution
                        fields = (*fields, "identity")
                    link_fields(event.event_id, cancel, fields, root.history_checksum)
        elif slot == "timer_started_event_attributes":
            timer = event.timer_started_event_attributes
            completed = timer.workflow_task_completed_event_id
            if not 1 <= completed < event.event_id or not single_timer:
                continue
            activation = events[
                completed - 1
            ].workflow_task_completed_event_attributes.started_event_id
            if not 1 <= activation < completed or not any(i < activation for i in began_at):
                continue
            tick = events[activation - 1]
            if tick.WhichOneof("attributes") != "workflow_task_started_event_attributes":
                continue
            # The pinned Python SDK call_at subtracts its clock and rounds to milliseconds.
            clock = tick.event_time.ToNanoseconds() / 1e9
            delay = max(
                (frame.deadline_at - datetime.fromtimestamp(clock, UTC)).total_seconds(), 0.0
            )
            duration = int(round((clock + delay) - clock, 3) * 1e9)
            if timer.timer_id == "1" and timer.start_to_fire_timeout.ToNanoseconds() == duration:
                approved_timer = (event.event_id, timer.timer_id)
                link_fields(
                    event.event_id,
                    timer,
                    ("timer_id", "start_to_fire_timeout"),
                    frame.preparation.document_checksum,
                )
        elif slot == "timer_canceled_event_attributes":
            canceled = event.timer_canceled_event_attributes
            if approved_timer == (canceled.started_event_id, canceled.timer_id):
                link_fields(
                    event.event_id, canceled, ("timer_id",), frame.preparation.document_checksum
                )
        if field and slot:
            attributes = getattr(event, slot)
            if getattr(attributes, field) == expected:
                carriers[event.event_id] = attributes.DESCRIPTOR.fields_by_name[field].full_name
            else:
                violations.add("independent_original_content_differs")
    if not parent.walk_complete or not inventory.walk_complete:
        return reconcile_history_member_claims(
            inventory, (), violation_codes=tuple(sorted(violations))
        )
    execution = shared.ApprovalMemberExecution(
        target.model_copy(update={"workflow_id": child.workflow_id, "run_id": child.run_id}),
        events[0].event_time.ToDatetime(tzinfo=UTC),
        events[-1].event_time.ToDatetime(tzinfo=UTC),
        start.first_execution_run_id,
        tuple(activities),
    )
    claims = {}
    for payload in inventory.members:
        if payload.kind == "payload":
            original = shared._carrier(execution, inventory, payload, {}, runtime)
            if (
                original is None
                and payload.event_id == 1
                and parent_runtime is not None
                and start.header == link.header
                and any(
                    p.field_descriptor == start.DESCRIPTOR.fields_by_name["header"].full_name
                    for p in payload.path
                )
            ):
                original = shared._carrier(execution, inventory, payload, {}, parent_runtime)
            if original is not None:
                for claim in shared._payload_claims(payload, inventory.members, original):
                    if claim.member_id in claims:
                        raise InvalidMutation("Competing sources for an approval payload member")
                    claims[claim.member_id] = claim
    for member in inventory.members:
        if member.member_id in claims:
            continue
        linked = links.get(member.event_id, {})
        source = next(
            (
                linked[d]
                for p in member.path
                if (d := p.field_descriptor) is not None and d in linked
            ),
            None,
        )
        if source is not None and member.kind == "scalar":
            deadline = source == frame.preparation.document_checksum
            claims[member.member_id] = HistoryMemberClaim(
                member_id=member.member_id,
                value_checksum=member.value_checksum,
                source_family="preparation" if deadline else "control",
                source_checksum=source,
                semantic="governed_deadline" if deadline else "native_event_relation",
            )
            continue
        if member.event_id in carriers and any(
            part.field_descriptor == carriers[member.event_id] for part in member.path
        ):
            claims[member.member_id] = HistoryMemberClaim(
                member_id=member.member_id,
                value_checksum=member.value_checksum,
                source_family="preparation",
                source_checksum=frame.preparation.document_checksum,
                semantic="complete_allowed_payload",
            )
            continue
        if (
            member.kind == "json_key"
            and (shared._text(member) or "").lower() in shared._PRIVATE_KEYS
        ):
            violations.add("private_business_text_in_history")
        proof = shared._framework_semantic(member, execution, inventory, runtime)
        if proof is not None:
            family, meaning, source = proof
            claims[member.member_id] = HistoryMemberClaim(
                member_id=member.member_id,
                value_checksum=member.value_checksum,
                source_family=family,
                source_checksum=source,
                semantic=meaning,
            )
    return reconcile_history_member_claims(
        inventory, tuple(claims.values()), violation_codes=tuple(sorted(violations))
    )
