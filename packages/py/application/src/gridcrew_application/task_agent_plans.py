"""Project checked parameters into reference-only Task plans; no lifecycle or I/O."""

from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceReference
from gridcrew_contracts.task_agent import (
    TaskAgentDecisionRequest,
    TaskAgentInputRequirement,
    TaskAgentPlan,
    TaskAgentPreviewRequirement,
    TaskAgentReadExecutionProfile,
    TaskAgentStep,
)
from gridcrew_contracts.task_agent_input_values import TaskAgentInputRequestSchema
from gridcrew_domain.assembly import payload_checksum
from pydantic import TypeAdapter

from gridcrew_application.agent_decisions import AgentDecisionError, CheckedAgentDecision


def task_agent_plan(
    evidence: AgentDecisionEvidenceReference,
    checked: CheckedAgentDecision,
    *,
    read_execution_profile: TaskAgentReadExecutionProfile | None = None,
) -> TaskAgentPlan:
    """Only a current checked source may supply field/schema identities.

    Model reasons, values and arbitrary schemas stay in protected decision storage.
    A requirement describes what is missing; it cannot open a human wait, accept an
    input revision, approve a capability, or authorize another model request.
    """
    proposal = checked.proposal
    if evidence.result != "checked_candidate" or evidence.identity != proposal.identity:
        raise AgentDecisionError("agent.input_requirements_mismatch")
    declared = {(r.step_key, r.parameter): r for r in proposal.missing_inputs}
    actual = {(s.proposal.step_key, name) for s in checked.steps for name in s.missing_parameters}
    if (
        len(declared) != len(proposal.missing_inputs)
        or actual != declared.keys()
        or len(actual) != sum(len(s.missing_parameters) for s in checked.steps)
        or tuple(s.proposal for s in checked.steps) != proposal.plan
    ):
        raise AgentDecisionError("agent.input_requirements_mismatch")
    requirements = []
    steps = {s.proposal.step_key: s for s in checked.steps}
    for key, parameter in sorted(declared):
        step, requirement = steps[key], declared[(key, parameter)]
        contract = step.contract
        field = contract.input_type.model_fields.get(parameter)
        if (
            field is None
            or requirement.input_schema_checksum != contract.binding.input_schema_checksum
            or payload_checksum(contract.input_type.model_json_schema())
            != contract.binding.input_schema_checksum
        ):
            raise AgentDecisionError("agent.input_requirements_mismatch")
        requirements.append(
            TaskAgentInputRequirement(
                step_key=key,
                capability=step.proposal.capability,
                parameter=parameter,
                input_schema_checksum=contract.binding.input_schema_checksum,
                parameter_schema_checksum=payload_checksum(
                    TypeAdapter(field.rebuild_annotation()).json_schema()
                ),
            )
        )
    return TaskAgentPlan(
        decision=evidence,
        disposition=proposal.disposition,
        requires_approval=checked.requires_approval,
        read_execution_profile=read_execution_profile
        if proposal.disposition == "execute"
        and not checked.requires_approval
        and checked.steps
        and all(s.contract.effect == "read" and not s.missing_parameters for s in checked.steps)
        else None,
        steps=tuple(
            TaskAgentStep(
                step_key=s.proposal.step_key,
                capability=s.proposal.capability,
                depends_on=s.proposal.depends_on,
                tool_operations=s.contract.tool_operations,
            )
            for s in checked.steps
        ),
        input_requirements=tuple(requirements) if requirements else None,
        preview_requirements=tuple(
            TaskAgentPreviewRequirement(
                step_key=s.proposal.step_key,
                capability=s.proposal.capability,
                binding_id=s.contract.binding.binding_id,
                input_schema_checksum=s.contract.binding.input_schema_checksum,
            )
            for s in checked.steps
            if s.contract.effect == "write"
        )
        or None,
    )


def task_agent_input_schema(
    request: TaskAgentDecisionRequest, plan: TaskAgentPlan
) -> TaskAgentInputRequestSchema:
    """Describe fields after original source/native checks; this does not open a wait."""
    request = TaskAgentDecisionRequest.model_validate(request.model_dump())
    plan = TaskAgentPlan.model_validate(plan.model_dump())
    if (
        plan.decision != request.cognition.decision
        or plan.disposition != "request_input"
        or plan.input_requirements is None
    ):
        raise AgentDecisionError("agent.input_requirements_mismatch")
    c = request.inputs.context
    return TaskAgentInputRequestSchema(
        scope=c.scope,
        task_id=request.task_id,
        release=c.release,
        baseline_input_digest=c.input_digest,
        input_revision=c.input_revision,
        requirements=plan.input_requirements,
    )
