"""Rebuild already-sent historical bytes using a fixed archived schema identity only."""

from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot

from gridcrew_application.historical_descriptors import historical_contract
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer


def historical_composer(
    composer: ModelMessageComposer, release: AssembledReleaseSnapshot
) -> ModelMessageComposer:
    contracts = dict(composer._agent_contracts)
    changed = False
    for node in release.dependency_manifest.nodes:
        dep = node.descriptor
        # Same binding ID is insufficient: the full archived implementation/schema
        # tuple must match. The caller still compares rebuilt bytes to original input.
        candidate = historical_contract(
            dep, {(c.binding.kind, c.binding.binding_id): c for c in contracts.values()}
        )
        if candidate is not None:
            contracts[(candidate.binding.kind.value, candidate.binding.binding_id)] = candidate
            changed = True
    if not changed:
        return composer
    return ModelMessageComposer(
        tuple(CompiledModelOutput(ref, raw.encode()) for ref, raw in composer._schemas.items()),
        agent_capabilities=tuple(contracts.values()),
        compact_schema_annotations=composer._compact_schema_annotations,
    )
