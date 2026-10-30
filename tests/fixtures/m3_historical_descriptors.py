"""Freeze original descriptor identities in historical golden fixtures; never rewrite goldens."""

from dataclasses import replace
from typing import Any
from uuid import UUID

from gridcrew_application.agent_decisions import decision_identity
from gridcrew_application.historical_descriptors import archived_contracts
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.registry import RegistryVersion

from tests.fixtures.m3_agent_decisions import DecisionFixture


def archived_fixture(f: DecisionFixture) -> DecisionFixture:
    old = {c.binding.binding_id: c for c in archived_contracts(f.contracts)}
    f.contracts = tuple(old.get(c.binding.binding_id, c) for c in f.contracts)
    visited: dict[UUID, RegistryVersion] = {}
    manifest = {
        AssetVersionContract.model_validate(n["descriptor"]["reference"]).object_id: n
        for n in f.m.body["dependency_manifest"]["nodes"]
    }

    def record(identity: UUID) -> RegistryVersion:
        if identity in visited:
            return visited[identity]
        original = f.records[identity]
        binding = original.definition.binding
        updated = old.get(binding.binding_id)
        node = manifest.get(identity)
        children = (
            tuple(
                AssetVersionContract.model_validate(d["reference"]).object_id
                for d in node["dependencies"]
            )
            if node is not None
            else tuple(d.reference.object_id for d in original.definition.dependencies)
        )
        dependencies = tuple(record(child).descriptor() for child in children)
        value = f.finish_version(
            original.reference,
            replace(
                original.definition,
                binding=updated.binding if updated else binding,
                dependencies=dependencies,
            ),
        )
        visited[identity] = value
        return value

    for identity in tuple(f.records):
        record(identity)
    f.records = visited

    def descriptor(value: dict[str, Any]) -> dict[str, Any]:
        identity = AssetVersionContract.model_validate(value["reference"]).object_id
        return visited[identity].descriptor().to_payload() if identity in visited else value

    for field in ("skills", "tools"):
        f.m.body["content"][field] = [descriptor(v) for v in f.m.body["content"][field]]
    for node in f.m.body["dependency_manifest"]["nodes"]:
        node["descriptor"] = descriptor(node["descriptor"])
        node["dependencies"] = [descriptor(v) for v in node["dependencies"]]
    f.skill = AssetVersionContract.model_validate(visited[f.skill.object_id].reference.to_payload())
    f.tool = AssetVersionContract.model_validate(visited[f.tool.object_id].reference.to_payload())
    f.m.composer = ModelMessageComposer(
        (CompiledModelOutput(f.m.validator.contract, f.m.validator.schema_bytes),),
        agent_capabilities=f.contracts,
    )
    f.m.body["dependency_checksum"] = payload_checksum(f.m.body["dependency_manifest"])
    f.m.release = AssembledReleaseSnapshot.model_validate(f.m.body)
    original = f.m.request
    semantic = ModelCallInputs.model_validate(
        {
            **original.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"}),
            "context": original.context.model_copy(
                update={
                    "release": original.context.release.model_copy(
                        update={"checksum": payload_checksum(f.m.release.model_dump(mode="json"))}
                    )
                }
            ),
        }
    )
    f.m.request = ModelCallRequest(
        **semantic.model_dump(),
        call_key=model_call_key(semantic),
        request_hash=model_request_hash(semantic),
        budget_reservation_id=original.budget_reservation_id,
    )
    f.decision["identity"] = decision_identity(f.m.request).model_dump(mode="json")
    f.decision["selected_skill"] = f.skill.model_dump(mode="json")
    for step in f.decision["plan"]:
        ref = AssetVersionContract.model_validate(step["capability"])
        if ref.object_id in visited:
            step["capability"] = visited[ref.object_id].reference.to_payload()
    return f
