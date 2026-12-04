"""Resolve a nested Tool only from a checked Skill's exact deployed dependency closure."""

from collections.abc import Sequence
from types import MappingProxyType

from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_domain.assembly import AssetKind, payload_checksum

from gridcrew_application.agent_decisions import AgentCapabilityContract, CheckedAgentDecision
from gridcrew_application.platform import InvalidMutation


class NestedToolResolver:
    def __init__(self, contracts: Sequence[AgentCapabilityContract]) -> None:
        self._contracts = MappingProxyType(
            {(c.binding.kind, c.binding.binding_id): c for c in contracts}
        )
        if len(self._contracts) != len(contracts):
            raise ValueError("Nested tool catalog must be unambiguous")

    def resolve(
        self,
        request: TaskAgentNestedToolRequest,
        checked: CheckedAgentDecision,
        release: AssembledReleaseSnapshot,
    ) -> AgentCapabilityContract:
        parent = request.parent
        c = parent.decision.inputs.context
        if (
            payload_checksum(release.model_dump(mode="json")) != c.release.checksum
            or release.scope != c.release.scope
        ):
            raise InvalidMutation("Nested source differs from the actual pinned release")
        skill = next(
            (s for s in checked.steps if s.proposal.step_key == parent.step.step_key), None
        )
        if (
            skill is None
            or skill.proposal.capability != parent.step.capability
            or skill.contract.effect != "read"
        ):
            raise InvalidMutation("Nested tool requires its exact checked read-only Skill")
        node = next(
            (
                n
                for n in release.dependency_manifest.nodes
                if n.descriptor.reference == parent.step.capability
            ),
            None,
        )
        if node is None:
            raise InvalidMutation("Nested Skill is absent from the pinned closure")
        children = [d for d in node.dependencies if d.reference.kind == "tool"]
        slots = [d.binding_id for d in children]
        if (
            len(children) != skill.contract.tool_operations
            or len(set(slots)) != len(slots)
            or any(s is None for s in slots)
        ):
            raise InvalidMutation("Nested Skill tool slots differ from the deployed handler count")
        child = next((d for d in children if d.reference == request.tool), None)
        if child is None:
            raise InvalidMutation("Nested Tool is not the Skill's exact direct dependency")
        contract = self._contracts.get((AssetKind.TOOL, child.binding_id or ""))
        if (
            contract is None
            or contract.effect != "read"
            or (
                contract.binding.implementation_digest,
                contract.binding.input_schema_checksum,
                contract.binding.output_schema_checksum,
            )
            != (
                child.implementation_digest,
                child.input_schema_checksum,
                child.output_schema_checksum,
            )
        ):
            raise InvalidMutation("Nested Tool differs from its deployed typed read-only handler")
        actual = next(
            (
                n
                for n in release.dependency_manifest.nodes
                if n.descriptor.reference == request.tool
            ),
            None,
        )
        if actual is None or actual.descriptor != child:
            raise InvalidMutation("Nested Tool dependency graph is inconsistent")
        return contract
