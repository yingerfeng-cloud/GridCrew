"""Original Task input preparation with explicit SQL/IAM/qualification/blob doubles."""

from copy import deepcopy
from datetime import timedelta
from decimal import Decimal
from typing import Literal
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, InvalidMutation
from gridcrew_contracts.task_agent_inputs import (
    TaskAgentInputManifest,
    TaskAgentPreparationDocument,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.release_use import ReleasePurpose, ReleaseUseDenied
from gridcrew_persistence.models import InputRevision, TaskInputArtifact
from pydantic import ValidationError

from tests.fixtures.m3_task_preparation import TaskPreparationFixture


@pytest.mark.parametrize("offset", [timedelta(milliseconds=9), timedelta(milliseconds=-9)])
async def test_initial_deadline_respects_native_start_and_survives_retry(
    monkeypatch: pytest.MonkeyPatch, offset: timedelta
) -> None:
    f = TaskPreparationFixture(monkeypatch)
    f.now += offset
    first = await f.prepare()
    assert first.agent is not None
    window = timedelta(seconds=first.agent.max_automatic_seconds)
    assert first.agent.inputs.deadline == min(f.now, f.run.started_at) + window
    f.now += timedelta(seconds=3)
    assert await f.prepare() == first


async def test_late_initial_preparation_cannot_restart_the_automatic_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = TaskPreparationFixture(monkeypatch)
    f.run.started_at -= timedelta(hours=1)
    with pytest.raises(InvalidMutation, match="automatic deadline expired"):
        await f.prepare()
    assert not f.operations


@pytest.mark.parametrize("purpose", ["formal", "evaluation", "sandbox"])
async def test_build_original_inputs_from_task_versions_scope_and_policies(
    monkeypatch: pytest.MonkeyPatch,
    purpose: Literal["formal", "evaluation", "sandbox"],
) -> None:
    f = TaskPreparationFixture(monkeypatch, purpose)
    result = await f.prepare()
    assert result.agent is not None
    b = result.agent
    assert b.inputs.context.owner_id == f.task.id
    assert b.inputs.context.input_digest == f.task.input_digest
    assert b.inputs.context.actor_principal_id == f.actor.id
    assert b.inputs.context.scope.workspace_id == f.task.workspace_id
    assert b.inputs.context.purpose == purpose
    assert b.inputs.input_references == (f.manifest.goal_input, *f.manifest.sources)
    assert b.inputs.context.input_revision == 1 and b.inputs.context.logical_step == "initial-plan"
    assert b.inputs.operation == "plan" and b.inputs.deadline == f.now + timedelta(seconds=300)
    assert (b.max_steps, b.max_tool_operations, b.max_automatic_seconds) == (8, 4, 300)
    assert set(b.capabilities) == {f.d.skill, f.d.tool}
    assert len(f.operations) == 1 and "budget_reservation_id" not in b.model_dump_json()
    assert f.qualified_calls[0]["purpose"] == (
        ReleasePurpose.FORMAL if purpose == "formal" else ReleasePurpose.EVALUATION
    )
    assert (f.round.held_amount, f.round.settled_amount) == (Decimal(0), Decimal(0))


async def test_replacement_activity_reuses_original_deadline_without_replacing_facts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = TaskPreparationFixture(monkeypatch)
    first = await f.prepare()
    old = deepcopy(next(iter(f.operations.values())).external_receipt)
    f.now += timedelta(seconds=40)
    second = await f.prepare()
    assert first == second and len(f.operations) == 1
    op = next(iter(f.operations.values()))
    assert op.external_receipt == old and op.attempt_count == 1


@pytest.mark.parametrize("legacy", [False, True])
async def test_fixed_human_assignment_is_projected_only_for_new_preparations(
    monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    f = TaskPreparationFixture(monkeypatch)
    approver, escalation = uuid4(), uuid4()
    f.manifest = f.manifest.model_copy(
        update={
            "approver_principal_id": approver,
            "escalation_principal_id": escalation,
        }
    )
    f.task.input_manifest = f.manifest.model_dump(mode="json")
    f.task.input_digest = payload_checksum(f.task.input_manifest)
    first = await f.prepare()
    assert first.agent is not None and first.agent.human_approval is not None
    assert first.agent.human_approval.approver_principal_id == approver
    if legacy:
        # Simulate an immutable preparation produced before assignment projection existed.
        op = next(iter(f.operations.values()))
        old = deepcopy(op.external_receipt)
        assert old is not None
        old.pop("native_snapshot", None)
        bootstrap = old["bootstrap"]
        assert isinstance(bootstrap, dict)
        bootstrap.pop("human_approval")
        op.external_receipt, op.result_digest = old, payload_checksum(old)
    retried = await f.prepare()
    assert retried.agent is not None
    if legacy:
        assert retried.agent.human_approval is None
        assert "human_approval" not in retried.agent.model_dump(mode="json")
    else:
        assert retried == first


@pytest.mark.parametrize(
    "change",
    [
        "digest",
        "artifact_scope",
        "bytes",
        "goal",
        "role",
        "missing_source",
        "extra_source",
        "release_source",
        "release_hash",
        "employee",
        "employee_disabled",
        "chain_run",
        "namespace",
        "generation",
        "closed",
        "build",
        "workflow_type",
        "revised",
        "denied",
        "policy_disabled",
        "policy_hash",
        "context",
        "pool",
        "funding",
        "round_kind",
        "round_cap",
        "actor",
    ],
)
async def test_bad_current_facts_never_produce_bootstrap_or_occupy_funds(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = TaskPreparationFixture(monkeypatch)
    if change == "digest":
        f.task.input_digest = "f" * 64
    elif change == "artifact_scope":
        f.bad_scope = True
    elif change == "bytes":
        f.bad_source = True
    elif change == "goal":
        f.task.goal = "a different goal"
    elif change == "role":
        f.inputs[-1].input_role = "primary"
    elif change == "missing_source":
        f.inputs.pop()
    elif change == "extra_source":
        f.inputs.append(
            TaskInputArtifact(
                tenant_id=f.task.tenant_id,
                task_id=f.task.id,
                artifact_id=uuid4(),
                artifact_version=1,
                input_role="source",
            )
        )
    elif change == "release_source":
        f.release.source_kind = "acceptance_import"
    elif change == "release_hash":
        f.release.checksum = "f" * 64
    elif change == "employee":
        f.release.digital_employee_id = uuid4()
    elif change == "employee_disabled":
        f.employee.status = "disabled"
    elif change == "chain_run":
        f.chain.current_run_id = "old"
    elif change == "namespace":
        f.chain.namespace = "other"
    elif change == "generation":
        f.chain.current_generation = 2
    elif change == "closed":
        f.run.close_status = "completed"
    elif change == "build":
        f.chain.worker_build_id = f.run.worker_build_id = "different"
    elif change == "workflow_type":
        f.chain.workflow_type = "another"
    elif change == "revised":
        f.revision = InputRevision(id=uuid4())
    elif change == "denied":
        f.denied = True
    elif change == "policy_disabled":
        f.policy_disabled = True
    elif change == "policy_hash":
        f.model = f.d.policy
    elif change == "context":
        f.task.input_manifest["evaluation_context_id"] = str(uuid4())
        f.task.input_digest = payload_checksum(f.task.input_manifest)
    elif change == "pool":
        f.pool.tenant_id = uuid4()
    elif change == "funding":
        f.funding = None  # type: ignore[assignment]
    elif change == "round_kind":
        f.round.kind = "task"
    elif change == "round_cap":
        f.round.limit_amount = Decimal(31)
    else:
        f.actor.actor_type = "human"
    with pytest.raises((AuthorizationDenied, InvalidMutation, ReleaseUseDenied, ValidationError)):
        await f.prepare()
    assert not f.operations and not f.events
    assert (f.round.held_amount, f.round.settled_amount) == (Decimal(0), Decimal(0))


@pytest.mark.parametrize("change", ["checksum", "facts", "expired", "new_run", "new_namespace"])
async def test_retry_cannot_replace_or_extend_original_task_preparation(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    f = TaskPreparationFixture(monkeypatch)
    await f.prepare()
    op = next(iter(f.operations.values()))
    if change == "checksum":
        op.result_digest = "f" * 64
    elif change == "facts":
        assert op.external_receipt is not None
        previous = TaskAgentPreparationDocument.model_validate(op.external_receipt)
        op.external_receipt = previous.model_copy(
            update={"bootstrap": previous.bootstrap.model_copy(update={"max_steps": 7})}
        ).model_dump(mode="json")
        op.result_digest = payload_checksum(op.external_receipt)
    elif change == "expired":
        f.now += timedelta(seconds=301)
    elif change == "new_run":
        f.chain.current_run_id = f.run.run_id = "new"
    else:
        f.chain.namespace = "new"
    before = deepcopy(op.external_receipt)
    with pytest.raises((IdempotencyConflict, InvalidMutation)):
        if change == "new_run":
            await f.preparer.prepare_task(
                f.request, namespace="software", workflow_id="task", run_id="new"
            )
        elif change == "new_namespace":
            await f.preparer.prepare_task(
                f.request, namespace="new", workflow_id="task", run_id="run"
            )
        else:
            await f.prepare()
    assert len(f.operations) == 1 and op.external_receipt == before


@pytest.mark.parametrize("approval", ["explicit", "high", "critical"])
async def test_task_risk_and_explicit_approval_cannot_be_erased_by_model_decision(
    monkeypatch: pytest.MonkeyPatch,
    approval: str,
) -> None:
    f = TaskPreparationFixture(monkeypatch)
    if approval == "explicit":
        f.task.input_manifest["require_approval"] = True
        f.task.input_digest = payload_checksum(f.task.input_manifest)
    else:
        f.task.risk_level = approval
    result = await f.prepare()
    assert result.agent is not None and result.agent.require_approval and result.approval_required


@pytest.mark.parametrize("change", ["purpose", "context", "duplicate", "extra"])
def test_manifest_has_fixed_purpose_and_unique_references(change: str) -> None:
    from tests.fixtures.m3_model_messages import MessageFixture

    f = MessageFixture()
    body = {
        "purpose": "evaluation",
        "employee_id": f.release.employee_id,
        "execution_principal_id": f.request.context.actor_principal_id,
        "evaluation_context_id": uuid4(),
        "goal_input": f.references[0],
        "sources": f.references[1:],
    }
    if change == "purpose":
        body["purpose"] = "formal"
    elif change == "context":
        body["evaluation_context_id"] = None
    elif change == "duplicate":
        body["sources"] = (f.references[0],)
    else:
        body["approved"] = True
    with pytest.raises(ValidationError):
        TaskAgentInputManifest.model_validate(body)
