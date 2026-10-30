"""Production V3 dispatch/result/delivery paths with explicit SQL/native/blob doubles."""

import hashlib
import json
from dataclasses import dataclass, replace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application import ArtifactService
from gridcrew_application.agent_decisions import AgentDecisionChecker, decision_identity
from gridcrew_application.model_input_exports import ApprovedModelPayload, approved_model_payloads
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.file_inspection_v3 import FILE_SKILL_BINDING_V3, FILE_TOOL_BINDING_V3
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest, TaskAgentPlan, TaskAgentStep
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.file_skill_results_v3 import SqlFileSkillResultsV3
from gridcrew_persistence.file_tool_authorizations_v3 import SqlFileToolReadAuthorizationsV3
from gridcrew_persistence.file_tool_dispatches_v3 import SqlFileToolDispatchesV3
from gridcrew_persistence.file_tool_results_v3 import SqlFileToolResultsV3
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_tool_gateway.agent_contracts import file_inspection_v3_agent_contracts
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.file_inspection_v3 import (
    TaskFileInspectionGatewayV3,
    file_inspection_v3_bindings,
    file_inspection_v3_dependency_requirements,
)
from gridcrew_tool_gateway.platform_tools import platform_bindings, platform_dependency_requirements
from gridcrew_worker_tool.file_skill_execution_v3 import TaskFileSkillExecutorV3
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures import m3_capability_calls
from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_capability_calls import CallFixture
from tests.fixtures.m3_delivery import DeliveryNative
from tests.fixtures.m3_file_results import MemoryArtifacts, MemoryBlobs, file_result_fixture


@dataclass
class FileResultFixtureV3:
    f: CallFixture
    artifacts: ArtifactService
    store: MemoryArtifacts
    blobs: MemoryBlobs
    outputs: SqlTaskCapabilityOutputs
    attempts: SqlCapabilityAttempts
    request: FileToolRequest
    dispatches: SqlFileToolDispatchesV3
    publisher: SqlFileToolResultsV3
    gateway: TaskFileInspectionGatewayV3


@dataclass
class DeliveryFixtureV3:
    f: FileResultFixtureV3
    request: TaskAgentDeliveryRequest
    native: DeliveryNative


def v3_decision(raw: bytes) -> DecisionFixture:
    d = DecisionFixture()
    d.contracts = (*d.contracts, *file_inspection_v3_agent_contracts())
    d.checker = AgentDecisionChecker(
        cast(RegistryService, d.registry),
        cast(RuntimePolicyService, d.policies),
        cast(ArtifactService, d.artifacts),
        d,
        d.contracts,
        DeploymentCatalog(
            (*platform_bindings(), *file_inspection_v3_bindings(), document_connector_binding()),
            required_dependencies={
                **platform_dependency_requirements(),
                **file_inspection_v3_dependency_requirements(),
            },
        ),
    )
    tool = d.version(FILE_TOOL_BINDING_V3, UUID(int=100))
    skill = d.version(FILE_SKILL_BINDING_V3, UUID(int=12))
    skill = d.finish_version(
        skill.reference, replace(skill.definition, dependencies=(tool.descriptor(),))
    )
    d.records[skill.reference.object_id] = skill
    d.skill = AssetVersionContract.model_validate(skill.reference.to_payload())
    d.tool = AssetVersionContract.model_validate(tool.reference.to_payload())
    d.m.body["content"]["skills"] = [skill.descriptor().to_payload()]
    for node in d.m.body["dependency_manifest"]["nodes"]:
        kind = node["descriptor"]["reference"]["kind"]
        if kind == "skill":
            node.update(
                descriptor=skill.descriptor().to_payload(),
                dependencies=[tool.descriptor().to_payload()],
            )
        elif kind == "tool":
            node.update(descriptor=tool.descriptor().to_payload(), dependencies=[])
    sha = hashlib.sha256(raw).hexdigest()
    d.m.sources = (
        d.m.sources[0],
        replace(
            d.m.sources[1],
            content=raw,
            checksum=sha,
            size_bytes=len(raw),
            media_type="application/json",
        ),
    )
    d.m.references = (d.m.references[0], d.m.references[1].model_copy(update={"checksum": sha}))
    d.m.validator = cast(Any, d.checker.validator)
    d.m.composer = ModelMessageComposer(
        (CompiledModelOutput(d.checker.validator.contract, d.checker.validator.schema_bytes),),
        agent_capabilities=d.contracts,
    )
    d.rebind()
    d.decision["selected_skill"] = d.skill.model_dump(mode="json")
    original_step = d.step

    def step(key: str) -> dict[str, Any]:
        value = original_step(key)
        arguments = json.loads(value["arguments_json"])
        arguments["locators"] = ["$sha256", "$byte_length", "$record_count", "records.0.value"]
        value["arguments_json"] = json.dumps(arguments)
        return value

    vars(d)["step"] = step
    d.decision["plan"] = [d.step("verify")]
    d.decision["identity"] = decision_identity(d.m.request).model_dump(mode="json")
    return d


async def file_result_fixture_v3(
    monkeypatch: pytest.MonkeyPatch,
    raw: bytes = (
        b'{"records":[{"value":"single record"}],"private":"not selected","record_count":999}'
    ),
    *,
    nested: bool = True,
) -> FileResultFixtureV3:
    d = v3_decision(raw)
    # Unit-only corpus port: no model/egress is used; custom source shapes exercise byte semantics.
    corpus = approved_model_payloads()
    added = ApprovedModelPayload(
        "source_fixture", "application/json", hashlib.sha256(raw).hexdigest(), raw
    )
    monkeypatch.setattr(
        "gridcrew_application.model_input_exports.approved_model_payloads", lambda: (*corpus, added)
    )
    with monkeypatch.context() as local:
        local.setattr(m3_capability_calls, "DecisionFixture", lambda: d)
        f = await file_result_fixture(monkeypatch, nested=nested, prepare_parent=False)
    sessions = cast(async_sessionmaker[AsyncSession], f.f.f)
    binding = next(b for b in file_inspection_v3_bindings() if b.binding_id == FILE_TOOL_BINDING_V3)
    dispatches = SqlFileToolDispatchesV3(
        sessions,
        f.f.checks,
        f.attempts,
        f.f.f,
        binding,
        authorizations=SqlFileToolReadAuthorizationsV3(
            sessions, f.f.f.f.authorization, f.f.f.f.collector, f.blobs, environment="test"
        ),
    )
    publisher = SqlFileToolResultsV3(
        sessions, dispatches, f.f.f.f.authorization, f.f.f.f.collector, f.artifacts, f.outputs
    )
    gateway = TaskFileInspectionGatewayV3(dispatches, f.artifacts)
    return FileResultFixtureV3(
        f.f,
        f.artifacts,
        f.store,
        f.blobs,
        f.outputs,
        f.attempts,
        f.request,
        dispatches,
        publisher,
        gateway,
    )


async def delivery_fixture_v3(
    monkeypatch: pytest.MonkeyPatch,
    raw: bytes = (
        b'{"records":[{"value":"single record"}],"private":"not selected","record_count":999}'
    ),
) -> DeliveryFixtureV3:
    f = await file_result_fixture_v3(monkeypatch, raw)
    original = f.f.f.request
    source = await f.f.f.writer._source.read(original)
    assert original.decision.cognition.decision is not None
    plan = TaskAgentPlan(
        decision=original.decision.cognition.decision,
        disposition=source.decision.proposal.disposition,
        requires_approval=source.decision.requires_approval,
        steps=tuple(
            TaskAgentStep(
                step_key=s.proposal.step_key,
                capability=s.proposal.capability,
                depends_on=s.proposal.depends_on,
                tool_operations=s.contract.tool_operations,
            )
            for s in source.decision.steps
        ),
    )
    skills = SqlFileSkillResultsV3(
        cast(async_sessionmaker[AsyncSession], f.f.f),
        f.f.checks,
        f.attempts,
        f.f.f,
        f.f.f.f.authorization,
        f.f.f.f.collector,
        f.artifacts,
        f.outputs,
        next(b for b in file_inspection_v3_bindings() if b.binding_id == FILE_SKILL_BINDING_V3),
    )
    result = await TaskFileSkillExecutorV3(skills, f.gateway, f.publisher).execute(original)
    delivery = TaskAgentDeliveryRequest(decision=original.decision, plan=plan, receipts=(result,))
    native = DeliveryNative(delivery)
    f.outputs._delivery = SqlTaskAgentDeliveryReader(
        cast(async_sessionmaker[AsyncSession], f.f.f.f), f.f.f.f.producer, native
    )
    f.f.f.deny_native = True
    return DeliveryFixtureV3(f, delivery, native)
