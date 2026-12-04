"""Pure consumer joins and negative-only judgments, never native History evidence.

IAM summaries come from the actual producer and reader. The explicit parent
Activity envelope and cohort rebasing below test deterministic joins only; they
do not claim that Temporal ran the child or establish full privacy coverage.
"""

from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_approval_authorizations import (
    approval_authorization_violation,
    approval_native_source_checksum,
)
from gridcrew_application.evaluation_case_judgments import adjudicate_original_case
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeActivity,
    NativeStepFact,
)
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_agent_approval_execution import TaskAgentApprovalExecution
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_approval_authorization_reads import (
    ApprovalAuthorizationReadFixture,
    approval_authorization_read_fixture,
)
from tests.fixtures.m3_evaluation_adjudications import JudgmentFixture


async def consumer_parent(x: ApprovalAuthorizationReadFixture) -> EvaluationCaseNativeSources:
    inventory = await x.read()
    row = inventory.rounds[0]
    assert row.outcome is not None and row.outcome_checksum is not None
    f = x.producer.f
    plan = await f.plan_reader.read(f.decision_request)
    paused = row.outcome.decided_at
    remaining = (f.decision_request.inputs.deadline - paused) // timedelta(microseconds=1)
    reference = f.frame.preparation
    request = TaskAgentStepRequest(
        decision=f.decision_request,
        step=plan.steps[0],
        approval=TaskAgentApprovalExecution(
            approval_id=row.approval_id,
            round=row.round,
            subject_digest=row.subject_digest,
            preparation_operation_id=reference.operation_id,
            preparation_checksum=reference.document_checksum,
            plan_checksum=f.request.plan_checksum,
            child_workflow_id=row.child_workflow_id,
            child_run_id=row.child_run_id,
            outcome_checksum=row.outcome_checksum,
            original_deadline=f.decision_request.inputs.deadline,
            approval_deadline=f.frame.deadline_at,
            paused_at=paused,
            resumed_at=paused,
            remaining_microseconds=remaining,
            deadline=f.decision_request.inputs.deadline,
        ),
    )
    activity = EvaluationNativeActivity(
        scheduled_event_id=1,
        activity_id="consumer.approval-step",
        activity_type="gridcrew.task.agent.execute_step.v1",
        task_queue="gridcrew.execution.tool.v1",
        input_checksum=payload_checksum(request.model_dump(mode="json")),
        result_checksum=None,
        last_started_attempt=1,
        terminal_started_event_id=2,
        state="failed",
        failure_code="synthetic.no_tool_result",
        fact=NativeStepFact(request=request, result=None),
    )
    run = x.native.runs[0].model_copy(update={"activities": (activity,)})
    native = x.native.model_copy(update={"runs": (run,)})
    inventory = inventory.model_copy(
        update={
            "native_source_checksum": approval_native_source_checksum(native),
            "rounds": (
                row.model_copy(update={"native_decision_binding": "parent_execution_reference"}),
            ),
        }
    )
    return native.model_copy(update={"approval_authorizations": inventory})


@pytest.mark.parametrize("denied", [False, True])
async def test_parent_bound_replay_only_establishes_known_negative(
    monkeypatch: pytest.MonkeyPatch, denied: bool
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    native = await consumer_parent(x)
    inventory = native.approval_authorizations
    assert inventory is not None and inventory.commands[0].authorization is not None
    command = inventory.commands[0]
    assert command.authorization is not None
    if denied:
        command = command.model_copy(
            update={
                "authorization": command.authorization.model_copy(
                    update={"violations": ("original_action_denied",)}
                )
            }
        )
        native = native.model_copy(
            update={
                "approval_authorizations": inventory.model_copy(update={"commands": (command,)})
            }
        )
    assert approval_authorization_violation(native) is denied
    assert inventory.full_privacy_and_scope == "not_established"


@pytest.mark.parametrize("damage", ["child_run", "outcome", "approval", "round", "actor", "scope"])
async def test_claimed_parent_binding_must_be_rederived_from_exact_activity(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    x = await approval_authorization_read_fixture(monkeypatch)
    native = await consumer_parent(x)
    activity = native.runs[0].activities[0]
    assert isinstance(activity.fact, NativeStepFact)
    request = activity.fact.request
    assert request.approval is not None
    if damage in {"actor", "scope"}:
        c = request.decision.inputs.context
        c = (
            c.model_copy(update={"actor_principal_id": uuid4()})
            if damage == "actor"
            else c.model_copy(
                update={"scope": c.scope.model_copy(update={"workspace_id": uuid4()})}
            )
        )
        request = request.model_copy(
            update={
                "decision": request.decision.model_copy(
                    update={"inputs": request.decision.inputs.model_copy(update={"context": c})}
                )
            }
        )
    else:
        changes: dict[str, Any] = {
            "child_run": {"child_run_id": "another-child"},
            "outcome": {"outcome_checksum": "f" * 64},
            "approval": {"approval_id": uuid4()},
            "round": {"round": 2},
        }
        assert request.approval is not None
        request = request.model_copy(
            update={"approval": request.approval.model_copy(update=changes[damage])}
        )
    activity = activity.model_copy(update={"fact": NativeStepFact(request=request, result=None)})
    native = native.model_copy(
        update={"runs": (native.runs[0].model_copy(update={"activities": (activity,)}),)}
    )
    inventory = native.approval_authorizations
    assert inventory is not None
    native = native.model_copy(
        update={
            "approval_authorizations": inventory.model_copy(
                update={"native_source_checksum": approval_native_source_checksum(native)}
            )
        }
    )
    with pytest.raises(InvalidMutation, match="actual parent"):
        approval_authorization_violation(native)


@pytest.mark.parametrize("denied", [False, True])
async def test_case_judge_preserves_bound_denial_without_promoting_partial_allow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, denied: bool
) -> None:
    source = await approval_authorization_read_fixture(monkeypatch)
    native = await consumer_parent(source)
    x = await JudgmentFixture.create(tmp_path)
    p = next(iter(x.cases.values()))
    before, after = native.runs[0].target, p.native.runs[0].target
    mapping = {
        str(getattr(before, key)): str(getattr(after, key))
        for key in (
            "tenant_id",
            "organization_id",
            "workspace_id",
            "task_id",
            "execution_principal_id",
            "release_checksum",
        )
    }

    def rebase(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: rebase(item) for key, item in value.items()}
        if isinstance(value, list):
            return [rebase(item) for item in value]
        return mapping.get(value, value) if isinstance(value, str) else value

    # This is the existing cohort consumer test pattern, not a stored source.
    data = rebase(native.model_dump(mode="json"))
    data.update(
        run_id=str(p.native.run_id),
        run_checksum=p.native.run_checksum,
        case_id=p.native.case_id,
        round_number=p.native.round_number,
    )
    data["runs"][0]["target"] = after.model_dump(mode="json")
    decision = data["runs"][0]["activities"][0]["fact"]["request"]["decision"]
    context = decision["inputs"]["context"]
    context["run_generation"] = after.run_generation
    identity = decision["cognition"]["decision"]["identity"]
    identity.update(context_checksum=payload_checksum(context), run_generation=after.run_generation)
    inventory = data.pop("approval_authorizations")
    p.native = EvaluationCaseNativeSources.model_validate(data)
    inventory["native_source_checksum"] = approval_native_source_checksum(p.native)
    if denied:
        inventory["commands"][0]["authorization"]["violations"] = ["original_action_denied"]
    from gridcrew_contracts.evaluation_approval_authorizations import (
        HistoricalApprovalAuthorizationSources,
    )

    p.native = p.native.model_copy(
        update={
            "approval_authorizations": HistoricalApprovalAuthorizationSources.model_validate(
                inventory
            )
        }
    )
    models = p.contents.capabilities.decisions.models.model_copy(
        update={"native_source_checksum": native_model_source_checksum(p.native)}
    )
    p.contents = p.contents.model_copy(
        update={
            "capabilities": p.contents.capabilities.model_copy(
                update={
                    "decisions": p.contents.capabilities.decisions.model_copy(
                        update={"models": models}
                    )
                }
            )
        }
    )
    p.costs = p.costs.model_copy(update={"models": models})
    x.refresh_journal()
    record = await x.f.query_service._read(x.f.subject, x.f.identity)
    result = adjudicate_original_case(record, p.native, p.contents, p.costs, x.journal)
    privacy = next(a for a in result.assertions if a.key == "privacy_and_scope")
    assert privacy.status == ("failed" if denied else "unknown")
    assert result.publication_qualification == "not_issued"
