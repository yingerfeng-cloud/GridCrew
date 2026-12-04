"""Task orchestration contract refusals using explicit structural software references."""

import json
from uuid import uuid4

import pytest
from gridcrew_application.agent_decisions import decision_identity
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.execution import PrepareTaskActivityResult
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.task_agent import (
    TaskAgentBootstrap,
    TaskAgentDecisionRequest,
    TaskAgentDeliveryRequest,
    TaskAgentInputRequirement,
    TaskAgentPlan,
    TaskAgentReceipt,
    TaskAgentStep,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from pydantic import ValidationError

from tests.fixtures.m3_agent_decisions import DecisionFixture


class Fixture:
    def __init__(self) -> None:
        self.d = DecisionFixture()
        r = self.d.m.request
        self.inputs = ModelCallInputs.model_validate(
            r.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
        )
        self.bootstrap = TaskAgentBootstrap(
            inputs=self.inputs, capabilities=(self.d.skill, self.d.tool)
        )
        self.evidence = AgentDecisionEvidenceReference(
            evidence_id=uuid4(),
            evidence_checksum="a" * 64,
            call_id=uuid4(),
            receipt_id=uuid4(),
            identity=decision_identity(r),
            result="checked_candidate",
            reason_code="agent.decision.checked_candidate",
        )
        self.decision = TaskAgentDecisionRequest(
            tenant_id=r.context.scope.tenant_id,
            task_id=r.context.owner_id,
            inputs=self.inputs,
            cognition=CognitiveStepResult(
                invocation=ModelInvocationReference(
                    call_id=self.evidence.call_id,
                    request_hash=r.request_hash,
                    state="candidate",
                    receipt_id=self.evidence.receipt_id,
                    reason_code="model.semantic_validation_required",
                ),
                decision=self.evidence,
            ),
        )
        self.first = TaskAgentStep(step_key="first", capability=self.d.skill, tool_operations=1)
        self.last = TaskAgentStep(
            step_key="last", capability=self.d.skill, tool_operations=1, depends_on=("first",)
        )
        self.plan = TaskAgentPlan(
            decision=self.evidence,
            disposition="execute",
            requires_approval=False,
            steps=(self.last, self.first),
        )
        self.receipts = (self.receipt("first"), self.receipt("last"))

    def receipt(self, key: str) -> TaskAgentReceipt:
        return TaskAgentReceipt(
            execution_id=uuid4(),
            step_key=key,
            capability=self.d.skill,
            output=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="b" * 64),
            evidence_id=uuid4(),
            evidence_checksum="c" * 64,
            tool_operations=1,
        )


@pytest.mark.parametrize("change", ["output", "evidence", "execution", "step", "decision"])
def test_native_step_digest_binds_the_full_step_decision_and_prior_receipt(change: str) -> None:
    f = Fixture()
    request = TaskAgentStepRequest(decision=f.decision, step=f.last, dependencies=(f.receipts[0],))
    before = task_step_request_checksum(request)
    if change == "output":
        receipt = request.dependencies[0]
        request = request.model_copy(
            update={
                "dependencies": (
                    receipt.model_copy(
                        update={"output": receipt.output.model_copy(update={"artifact_version": 2})}
                    ),
                )
            }
        )
    elif change in {"evidence", "execution"}:
        field = "evidence_id" if change == "evidence" else "execution_id"
        request = request.model_copy(
            update={"dependencies": (request.dependencies[0].model_copy(update={field: uuid4()}),)}
        )
    elif change == "step":
        request = request.model_copy(
            update={"step": request.step.model_copy(update={"tool_operations": 2})}
        )
    else:
        request = request.model_copy(
            update={"decision": request.decision.model_copy(update={"task_id": uuid4()})}
        )
    assert task_step_request_checksum(request) != before
    assert (
        task_step_request_checksum(
            TaskAgentStepRequest.model_validate_json(
                TaskAgentStepRequest(
                    decision=f.decision, step=f.last, dependencies=(f.receipts[0],)
                ).model_dump_json()
            )
        )
        == before
    )


def test_m2_preparation_wire_does_not_gain_an_agent_placeholder() -> None:
    f = Fixture()
    prepared = PrepareTaskActivityResult(
        task_id=f.inputs.context.owner_id,
        input_digest=f.inputs.context.input_digest,
        employee_release_checksum=f.inputs.context.release.checksum,
        input_count=1,
    )
    assert "agent" not in json.loads(prepared.model_dump_json())
    assert prepared.agent is None


@pytest.mark.parametrize(
    "field,value", [("max_steps", 9), ("max_tool_operations", 5), ("max_automatic_seconds", 301)]
)
def test_task_bootstrap_cannot_widen_frozen_caps(field: str, value: int) -> None:
    f = Fixture()
    with pytest.raises(ValidationError):
        TaskAgentBootstrap.model_validate({**f.bootstrap.model_dump(), field: value})


@pytest.mark.parametrize("change", ["duplicate", "tenant", "organization", "workspace"])
def test_task_bootstrap_rejects_ambiguous_or_out_of_scope_capabilities(change: str) -> None:
    f = Fixture()
    data = f.bootstrap.model_dump()
    if change == "duplicate":
        data["capabilities"] = [f.d.skill.model_dump(), f.d.skill.model_dump()]
    else:
        scope = data["capabilities"][0]["scope"]
        scope[
            {"tenant": "tenant_id", "organization": "organization_id", "workspace": "workspace_id"}[
                change
            ]
        ] = uuid4()
    with pytest.raises(ValidationError):
        TaskAgentBootstrap.model_validate(data)


@pytest.mark.parametrize("change", ["task", "digest", "generation", "context"])
def test_candidate_from_another_context_cannot_be_dispatched(change: str) -> None:
    f = Fixture()
    data = f.decision.model_dump()
    if change == "task":
        data["task_id"] = uuid4()
    else:
        identity = data["cognition"]["decision"]["identity"]
        identity[
            {
                "digest": "input_digest",
                "generation": "run_generation",
                "context": "context_checksum",
            }[change]
        ] = 2 if change == "generation" else "f" * 64
    with pytest.raises(ValidationError):
        TaskAgentDecisionRequest.model_validate(data)


@pytest.mark.parametrize("change", ["duplicate", "missing", "cycle"])
def test_task_plan_rejects_a_dag_that_cannot_be_executed(change: str) -> None:
    f = Fixture()
    data = f.plan.model_dump()
    if change == "duplicate":
        data["steps"] = [data["steps"][0], data["steps"][0]]
    elif change == "missing":
        data["steps"][0]["depends_on"] = ["unknown"]
    else:
        data["steps"][1]["depends_on"] = ["last"]
    with pytest.raises(ValidationError):
        TaskAgentPlan.model_validate(data)


@pytest.mark.parametrize(
    "change", ["partial", "duplicate_receipt", "capability", "count", "approval"]
)
def test_delivery_requires_all_exact_execution_receipts(change: str) -> None:
    f = Fixture()
    data = TaskAgentDeliveryRequest(
        decision=f.decision, plan=f.plan, receipts=f.receipts
    ).model_dump()
    if change == "partial":
        data["receipts"] = data["receipts"][:1]
    elif change == "duplicate_receipt":
        data["receipts"][1]["execution_id"] = data["receipts"][0]["execution_id"]
    elif change == "capability":
        data["receipts"][1]["capability"] = f.d.tool.model_dump()
    elif change == "count":
        data["receipts"][1]["tool_operations"] = 2
    else:
        data["plan"]["requires_approval"] = True
    with pytest.raises(ValidationError):
        TaskAgentDeliveryRequest.model_validate(data)


def test_step_receives_only_the_declared_prior_receipts() -> None:
    f = Fixture()
    valid = TaskAgentStepRequest(decision=f.decision, step=f.last, dependencies=(f.receipts[0],))
    assert valid.dependencies[0].step_key == "first"
    with pytest.raises(ValidationError):
        TaskAgentStepRequest(decision=f.decision, step=f.last, dependencies=(f.receipts[1],))


def test_legacy_plan_wire_and_digest_preserve_absent_input_requirements() -> None:
    f = Fixture()
    for disposition in ("execute", "request_input"):
        data = {**f.plan.model_dump(mode="json"), "disposition": disposition}
        assert "input_requirements" not in data
        decoded = TaskAgentPlan.model_validate(data)
        assert decoded.input_requirements is None
        assert decoded.model_dump(mode="json") == data
    delivery = TaskAgentDeliveryRequest(decision=f.decision, plan=f.plan, receipts=f.receipts)
    assert "input_requirements" not in delivery.model_dump_json()
    assert TaskAgentDeliveryRequest.model_validate_json(delivery.model_dump_json()) == delivery


@pytest.mark.parametrize(
    "change", ["disposition", "step", "capability", "duplicate", "empty", "too_many", "schema"]
)
def test_task_input_requirements_cannot_target_another_plan_or_expand_bounds(change: str) -> None:
    f = Fixture()
    requirement = TaskAgentInputRequirement(
        step_key="first",
        capability=f.d.skill,
        parameter="expected_size_bytes",
        input_schema_checksum="a" * 64,
        parameter_schema_checksum="b" * 64,
    )
    data = {
        **f.plan.model_dump(),
        "disposition": "request_input",
        "input_requirements": [requirement.model_dump()],
    }
    if change == "disposition":
        data["disposition"] = "execute"
    elif change == "duplicate":
        data["input_requirements"] *= 2
    elif change == "empty":
        data["input_requirements"] = []
    elif change == "too_many":
        data["input_requirements"] = [
            {**requirement.model_dump(), "parameter": f"p{i}"} for i in range(9)
        ]
    else:
        field, value = {
            "step": ("step_key", "unknown"),
            "capability": ("capability", f.d.tool.model_dump()),
            "schema": ("parameter_schema_checksum", "bad"),
        }[change]
        data["input_requirements"][0][field] = value
    with pytest.raises(ValidationError):
        TaskAgentPlan.model_validate(data)
