"""Build approval facts from the actual checked plan and current Registry versions.

This produces no approval, execution permission, Tool call or Task transition.
"""

from typing import Protocol
from uuid import UUID

from gridcrew_contracts.assembly import AssetVersionContract, FrozenContract
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, assembly_bytes
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.task_agent import TaskAgentPlan
from gridcrew_contracts.task_agent_approval import (
    Risk,
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalParameters,
    TaskAgentApprovalPreviewReference,
    TaskAgentApprovalStep,
    TaskAgentApprovalSubject,
)
from gridcrew_domain.assembly import AssetKind, payload_checksum

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.agent_decisions import AgentDecisionError, CheckedAgentDecision
from gridcrew_application.registry import RegistryService
from gridcrew_application.task_agent_plans import task_agent_plan

RISK_ORDER: dict[Risk, int] = {"low": 0, "medium": 1, "high": 2, "critical": 3}


class TaskAgentApprovalPreviewReader(Protocol):
    async def require(
        self,
        request: TaskAgentApprovalOpenRequest,
        step_key: str,
        capability: AssetVersionContract,
        parameters: FrozenContract,
        subject: AuthorizationSubject,
    ) -> TaskAgentApprovalPreviewReference:
        """Independently read current protected physical facts, never caller attestations."""
        ...


async def prepare_task_agent_approval_subject(
    request: TaskAgentApprovalOpenRequest,
    plan: TaskAgentPlan,
    checked: CheckedAgentDecision,
    release: AssembledReleaseSnapshot,
    registry: RegistryService,
    actor: AuthorizationSubject,
    *,
    task_risk_level: Risk,
    require_approval: bool,
    input_revision_id: UUID | None,
    previews: TaskAgentApprovalPreviewReader | None = None,
) -> tuple[TaskAgentApprovalSubject, tuple[TaskAgentApprovalParameters, ...]]:
    request = TaskAgentApprovalOpenRequest.model_validate(request.model_dump())
    candidate = request.decision.cognition.decision
    assert candidate is not None
    c = request.decision.inputs.context
    if (
        plan
        != task_agent_plan(
            candidate, checked, read_execution_profile=request.decision.read_execution_profile
        )
        or payload_checksum(plan.model_dump(mode="json")) != request.plan_checksum
        or plan.disposition not in {"execute", "request_approval"}
        or not (
            require_approval or plan.requires_approval or plan.disposition == "request_approval"
        )
        or payload_checksum(release.model_dump(mode="json")) != c.release.checksum
        or (actor.tenant_id, actor.principal_id) != (c.scope.tenant_id, c.actor_principal_id)
    ):
        raise InvalidMutation("Approval subject differs from its exact checked plan or release")
    nodes = {n.descriptor.reference: n for n in release.dependency_manifest.nodes}
    prepared, parameters = [], []
    for step in checked.steps:
        # A human cannot approve a target/argument whose actual value is unknown.
        try:
            value = checked.materialize(step.proposal.step_key, {})
        except (AgentDecisionError, ValueError):
            raise InvalidMutation("Approval requires fully materialized exact parameters") from None
        preview = None
        if step.contract.effect == "write":
            if previews is None:
                raise InvalidMutation("Write approval requires its real governed preview producer")
            preview = await previews.require(
                request, step.proposal.step_key, step.proposal.capability, value, actor
            )
            if (
                preview.tool != step.proposal.capability
                or preview.parameters_checksum != payload_checksum(value.model_dump(mode="json"))
            ):
                raise InvalidMutation(
                    "Write preview differs from its exact checked Tool parameters"
                )
        closure, pending = {}, [step.proposal.capability]
        while pending:
            ref = pending.pop()
            if ref in closure:
                continue
            node = nodes.get(ref)
            if node is None:
                raise InvalidMutation("Approval capability is outside the fixed release")
            obj = await registry.get_object(actor, AssetKind(ref.kind), ref.object_id)
            version = await registry.get_version(
                actor, AssetKind(ref.kind), ref.object_id, ref.version
            )
            if (
                obj.status != "active"
                or version.descriptor().to_payload() != node.descriptor.model_dump(mode="json")
            ):
                raise InvalidMutation("Approval capability was changed or disabled")
            rule = RegistryGovernance.model_validate_json(version.definition.details_json)
            closure[ref] = rule
            pending.extend(d.reference for d in node.dependencies)
        risk = max((r.risk_level for r in closure.values()), key=lambda v: RISK_ORDER[v])
        governance = [
            {"reference": r.model_dump(mode="json"), "governance": v.model_dump(mode="json")}
            for r, v in sorted(
                closure.items(),
                key=lambda item: (item[0].kind, str(item[0].object_id), item[0].version),
            )
        ]
        binding = step.contract.binding
        raw = assembly_bytes(value.model_dump(mode="json"))
        parameters.append(
            TaskAgentApprovalParameters(
                step_key=step.proposal.step_key, parameters_json=raw.decode()
            )
        )
        prepared.append(
            TaskAgentApprovalStep(
                step_key=step.proposal.step_key,
                capability=step.proposal.capability,
                binding_id=binding.binding_id,
                implementation_checksum=binding.implementation_digest,
                input_schema_checksum=binding.input_schema_checksum,
                output_schema_checksum=binding.output_schema_checksum,
                parameters_checksum=payload_checksum(value.model_dump(mode="json")),
                governance_checksum=payload_checksum(governance),
                effect=step.contract.effect,
                risk_level=risk,
                tool_operations=step.contract.tool_operations,
                preview=preview,
            )
        )
    subject = TaskAgentApprovalSubject(
        scope=c.scope,
        task_id=c.owner_id,
        release=c.release,
        input_revision=c.input_revision,
        input_digest=c.input_digest,
        input_revision_id=input_revision_id,
        plan_checksum=request.plan_checksum,
        task_risk_level=task_risk_level,
        risk_level=max(
            (task_risk_level, *(s.risk_level for s in prepared)), key=lambda v: RISK_ORDER[v]
        ),
        sources=request.decision.inputs.input_references,
        steps=tuple(prepared),
    )
    return subject, tuple(parameters)
