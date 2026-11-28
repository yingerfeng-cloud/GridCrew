"""Portable synthetic FAILED semantic protobufs; no workflow execution claim.

Only checked-in fixture bytes and installed public source resources are read.
The separate SHA index identifies independently archived N07 originals; those
bytes are neither loaded nor replaced by these synthetic protocol cases. SQL,
current IAM, native workflow authority and live privacy are outside this test.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from importlib.resources import files
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import NAMESPACE_URL, UUID, uuid5

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application import evaluation_history_failed_members as m
from gridcrew_application import evaluation_history_member_claims as legacy
from gridcrew_contracts.evaluation_history_member_claims import HistoryMemberClaim
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.evaluation_native import EvaluationNativeTarget
from gridcrew_contracts.task_agent import TaskAgentPlan
from gridcrew_domain.assembly import payload_checksum
from gridcrew_temporal_workflows.evaluation_history_members import observe_history_members
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from temporalio.api.common.v1 import Payload
from temporalio.api.enums.v1 import EventType, RetryState
from temporalio.api.failure.v1 import ApplicationFailureInfo, Failure
from temporalio.api.history.v1 import (
    History,
    HistoryEvent,
    WorkflowExecutionFailedEventAttributes,
    WorkflowExecutionStartedEventAttributes,
    WorkflowTaskCompletedEventAttributes,
)

FIXTURES = Path(__file__).parent / "fixtures"


def native(round_number: int = 1) -> tuple[History, SimpleNamespace, TaskAgentPlan]:
    """Generate a labelled protocol fixture, never a captured native execution."""
    document = json.loads((FIXTURES / "m3_failed_history_semantics.json").read_bytes())
    assert document["profile"] == "gridcrew.tests.synthetic-failed-members.v1"
    stack = document["stack_template"]
    for package in ("temporalio", "gridcrew_temporal_workflows"):
        stack = stack.replace("${" + package + "}", str(files(package)))
    assert "${" not in stack

    def uid(name: str) -> UUID:
        return uuid5(NAMESPACE_URL, f"gridcrew.synthetic.failed.{round_number}.{name}")

    input_digest, release_checksum = "b" * 64, "c" * 64
    plan = TaskAgentPlan.model_validate(
        {
            "schema_version": 1,
            "decision": {
                "evidence_id": str(uid("decision")),
                "evidence_checksum": "d" * 64,
                "call_id": str(uid("call")),
                "receipt_id": str(uid("receipt")),
                "identity": {
                    "context_checksum": "a" * 64,
                    "release_checksum": release_checksum,
                    "input_digest": input_digest,
                    "input_revision": 1,
                    "run_generation": 1,
                },
                "result": "checked_candidate",
                "reason_code": "agent.decision.checked_candidate",
            },
            "disposition": "refuse",
            "requires_approval": False,
            "steps": [],
        }
    )
    stamp = datetime.fromisoformat(document["clock"])
    history = History(
        events=[
            HistoryEvent(
                event_id=1,
                event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_STARTED,
                workflow_execution_started_event_attributes=WorkflowExecutionStartedEventAttributes(),
            ),
            HistoryEvent(
                event_id=2,
                event_type=EventType.EVENT_TYPE_WORKFLOW_TASK_COMPLETED,
                workflow_task_completed_event_attributes=WorkflowTaskCompletedEventAttributes(),
            ),
            HistoryEvent(
                event_id=3,
                event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED,
                workflow_execution_failed_event_attributes=WorkflowExecutionFailedEventAttributes(
                    failure=Failure(
                        message=document["failure_message"],
                        stack_trace=stack,
                        application_failure_info=ApplicationFailureInfo(
                            type=document["failure_type"], non_retryable=True
                        ),
                    ),
                    retry_state=RetryState.RETRY_STATE_NON_RETRYABLE_FAILURE,
                    workflow_task_completed_event_id=2,
                ),
            ),
        ]
    )
    for number, event in enumerate(history.events):
        event.event_time.FromDatetime(stamp + timedelta(seconds=number))
    target = EvaluationNativeTarget(
        tenant_id=uid("tenant"),
        task_id=uid("task"),
        organization_id=uid("organization"),
        workspace_id=uid("workspace"),
        execution_principal_id=uid("principal"),
        namespace="synthetic-unit-tests",
        workflow_id=f"synthetic-failed-{round_number}",
        run_id=str(uid("run")),
        run_generation=1,
        workflow_build_id="synthetic-unverified-workflow-build",
        input_digest=input_digest,
        release_checksum=release_checksum,
    )
    run = SimpleNamespace(
        target=target,
        status="failed",
        event_count=len(history.events),
        started_at=stamp,
        closed_at=stamp + timedelta(seconds=2),
        failure_code="native.gridcrewagentinterventionrequired",
    )
    return history, run, plan


def inventory(history: History, run: SimpleNamespace) -> NativeHistoryMemberInventory:
    digest = hashlib.sha256(b"gridcrew.native.events.v1\0")
    for event in history.events:
        raw = event.SerializeToString(deterministic=True)
        digest.update(len(raw).to_bytes(4, "big") + raw)
    run.history_checksum = digest.hexdigest()
    return observe_history_members(
        history.events, target=run.target, history_checksum=run.history_checksum
    )


def claims(
    history: History, run: SimpleNamespace, plan: TaskAgentPlan | None = None
) -> tuple[NativeHistoryMemberInventory, tuple[HistoryMemberClaim, ...]]:
    inv = inventory(history, run)
    return inv, m.failed_event_claims(
        run,
        inv,
        source_profile=m.PROFILE,
        expected_verifier_checksum=m.failed_members_verifier_checksum(),
        independent_plan=plan,
        independent_plan_checksum=payload_checksum(plan.model_dump(mode="json")) if plan else None,
    )


@pytest.mark.parametrize("round_number", [1, 2, 3])
def test_synthetic_failed_pb_all_fields_preserved_and_fixed_source_covered(
    round_number: int,
) -> None:
    history, run, plan = native(round_number)
    before = history.SerializeToString(deterministic=True)
    inv, extra = claims(history, run, plan)
    failed = [member for member in inv.members if member.event_index == len(history.events) - 1]
    assert inv.walk_complete and failed
    assert {claim.member_id for claim in extra} == {member.member_id for member in failed}
    assert history.SerializeToString(deterministic=True) == before
    assert all(
        legacy._framework_semantic(
            member,
            cast(Any, run),
            inv,
            None,
            wire=TemporalHistoryWire(),
        )
        is None
        for member in failed
    )
    assert history.events[-1].event_type == EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED


def test_controlled_message_and_stack_require_independent_plan_original() -> None:
    history, run, _ = native()
    inv, extra = claims(history, run)
    covered = {claim.member_id for claim in extra}
    texts = [
        member
        for member in inv.members
        if member.kind == "scalar"
        and member.event_index == len(history.events) - 1
        and member.descriptor.endswith(
            ("Failure.message", "Failure.stack_trace", "ApplicationFailureInfo.type")
        )
    ]
    assert texts and all(member.member_id not in covered for member in texts)


@pytest.mark.parametrize(
    "damage", ["message", "stack", "details", "cause", "encoded", "nonretryable"]
)
def test_unknown_failure_text_or_payload_is_retained_unclaimed(damage: str) -> None:
    history, run, plan = native()
    failure = history.events[-1].workflow_execution_failed_event_attributes.failure
    if damage == "message":
        failure.message += " unexpected business body"
    elif damage == "stack":
        failure.stack_trace += "  unexpected private text\n"
    elif damage == "details":
        failure.application_failure_info.details.payloads.append(
            Payload(
                metadata={"encoding": b"json/plain"},
                data=b'{"unrecognized_business_value":"synthetic"}',
            )
        )
    elif damage == "cause":
        failure.cause.message = "unrecognized cause"
    elif damage == "encoded":
        failure.encoded_attributes.CopyFrom(
            Payload(metadata={"encoding": b"json/plain"}, data=b'{"unrecognized":"synthetic"}')
        )
    else:
        failure.application_failure_info.non_retryable = False
    inv, extra = claims(history, run, plan)
    failed = {
        member.member_id for member in inv.members if member.event_index == len(history.events) - 1
    }
    assert {claim.member_id for claim in extra} < failed


def test_safe_empty_FAILED_has_only_structural_protocol_claims_not_a_fabricated_cause() -> None:
    history, run, _ = native()
    # Synthetic empty Failure control, independent of the archived real histories.
    history = History(
        events=[
            HistoryEvent(
                event_id=1,
                event_time=history.events[0].event_time,
                event_type=EventType.EVENT_TYPE_WORKFLOW_EXECUTION_FAILED,
                workflow_execution_failed_event_attributes=WorkflowExecutionFailedEventAttributes(),
            )
        ]
    )
    run.event_count = 1
    inv, extra = claims(history, run)
    assert len(extra) == len(inv.members) == 14
    assert all(claim.semantic != "complete_allowed_payload" for claim in extra)


def test_explicit_profile_and_exact_source_pin_are_required() -> None:
    history, run, _ = native()
    inv = inventory(history, run)
    with pytest.raises(InvalidMutation):
        m.failed_event_claims(
            run,
            inv,
            source_profile="legacy",
            expected_verifier_checksum=m.failed_members_verifier_checksum(),
        )
    with pytest.raises(InvalidMutation):
        m.failed_event_claims(
            run, inv, source_profile=m.PROFILE, expected_verifier_checksum="0" * 64
        )


def test_foreign_clock_event_relation_and_unknown_wire_never_get_complete_claims() -> None:
    history, run, plan = native()
    history.events[
        -1
    ].workflow_execution_failed_event_attributes.workflow_task_completed_event_id = 1
    inv, extra = claims(history, run, plan)
    assert len(extra) < len([x for x in inv.members if x.event_index == len(history.events) - 1])
    raw = history.events[-1].SerializeToString() + b"\xa0\x06\x01"
    history.events[-1].ParseFromString(raw)
    inv, extra = claims(history, run, plan)
    report = legacy.reconcile_history_member_claims(inv, extra)
    assert report.status == "not_recheckable" and not inv.walk_complete


@pytest.mark.parametrize("state", ["canceled", "timed_out", "completed"])
def test_other_terminal_states_do_not_gain_failed_claims(state: str) -> None:
    history, run, plan = native()
    run.status = state
    _, extra = claims(history, run, plan)
    assert extra == ()


def test_legacy_event_policy_and_verifier_are_not_relabelled() -> None:
    before = legacy.history_member_claims_verifier_checksum()
    events = legacy._EVENTS
    history, run, plan = native()
    claims(history, run, plan)
    assert legacy._EVENTS == events
    assert "WORKFLOW_EXECUTION_FAILED" not in legacy._EVENTS
    assert legacy.history_member_claims_verifier_checksum() == before
    assert m.failed_members_verifier_checksum() != before


def test_stack_requires_actual_installed_source_not_just_known_frame_names() -> None:
    history, _, _ = native()
    stack = history.events[-1].workflow_execution_failed_event_attributes.failure.stack_trace
    assert m.stack_matches_installed_source(stack)
    assert not m.stack_matches_installed_source(stack.replace("task_agent.py", "other.py"))
    damaged = stack.replace("raise _reject(", "raise arbitrary_body(")
    assert damaged != stack
    assert not m.stack_matches_installed_source(damaged)


def test_unknown_retry_enum_and_foreign_terminal_clock_stay_unclaimed() -> None:
    history, run, plan = native()
    history.events[-1].workflow_execution_failed_event_attributes.retry_state = cast(Any, 999)
    history.events[-1].event_time.seconds = int(run.started_at.timestamp()) - 1
    inv, extra = claims(history, run, plan)
    covered = {claim.member_id for claim in extra}
    unknowns = [
        member
        for member in inv.members
        if member.kind == "scalar"
        and member.event_index == len(history.events) - 1
        and member.descriptor.endswith(("retry_state", "Timestamp.seconds"))
    ]
    assert unknowns and all(member.member_id not in covered for member in unknowns)
    assert not inv.walk_complete


def test_retry_state_wire_protocol_matches_all_locked_sdk_names_and_values() -> None:
    assert m.RETRY_STATE_PROTOCOL == tuple(RetryState.items())


def test_archived_real_history_sha_index_is_explicitly_not_a_synthetic_execution() -> None:
    original = json.loads((FIXTURES / "m3_failed_history_original_sha_index.json").read_bytes())
    assert original["profile"] == "gridcrew.tests.existing-n07-history-sha-index.v1"
    assert original["actual_history_bytes_included"] is False
    assert len(original["rows"]) == 3
    assert [row["round"] for row in original["rows"]] == [1, 2, 3]
    for row in original["rows"]:
        assert row["event_count"] == 37
        for field in ("History.json_sha256", "canonical_protobuf_sha256"):
            assert len(row[field]) == 64 and bytes.fromhex(row[field])
    generated, _, _ = native()
    assert len(generated.events) == 3
    assert hashlib.sha256(generated.SerializeToString(deterministic=True)).hexdigest() not in {
        row["canonical_protobuf_sha256"] for row in original["rows"]
    }
