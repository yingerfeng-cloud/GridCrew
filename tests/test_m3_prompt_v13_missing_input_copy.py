"""Copy actual V13 wire values into a proposal and run the complete semantic checker."""

import json
from dataclasses import replace
from typing import Any, cast

import pytest
from gridcrew_application.agent_decisions import (
    AgentDecisionChecker,
    AgentDecisionError,
    decision_identity,
)
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.model_schema_vocabulary import expand_vocabulary_context
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV2
from gridcrew_contracts.file_inspection_v2 import FILE_SKILL_BINDING_V2, FILE_TOOL_BINDING_V2
from gridcrew_domain.assembly import AssetKind
from gridcrew_tool_gateway.document_connector import document_connector_binding
from gridcrew_tool_gateway.file_inspection_v2 import (
    file_inspection_v2_bindings,
    file_inspection_v2_dependency_requirements,
)
from gridcrew_tool_gateway.platform_tools import platform_bindings, platform_dependency_requirements

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.test_m3_evaluation_requests_history import compose
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


def copied_request_input(
    parameter: str = "expected_size_bytes",
) -> tuple[DecisionFixture, dict[str, Any]]:
    fixture, approved = bound_fixture(
        version=13,
        case_id="file_verify-S01" if parameter == "all_missing" else "file_verify-N04",
    )
    # The message-only fixture pins the dependency in the Release but does not
    # update its Registry double. Persist the same actual typed version in that
    # double before exercising the complete Registry/deployment checks.
    skill = fixture.records[fixture.skill.object_id]
    tool = next(
        record
        for record in fixture.records.values()
        if record.definition.binding is not None
        and record.definition.binding.binding_id == FILE_TOOL_BINDING_V2
    )
    fixture.records[fixture.skill.object_id] = fixture.finish_version(
        skill.reference, replace(skill.definition, dependencies=(tool.descriptor(),))
    )
    # The model receives the encoded complete chat. This test copies only from
    # its actual serialized catalog and source metadata, never a Registry fixture hash.
    frames = json.loads(compose(fixture, approved))
    system = expand_vocabulary_context(json.loads(frames[0]["content"]))
    user = json.loads(frames[1]["content"])
    capability = next(
        cap for cap in system["capabilities"] if cap["binding_id"] == FILE_SKILL_BINDING_V2
    )
    missing_parameters: tuple[str, ...]
    if parameter == "all_missing":
        assert user["sources"] == [] and len(fixture.m.request.input_references) == 1
        arguments = {}
        missing_parameters = ("artifact", "expected_media_type", "expected_size_bytes")
    else:
        source = user["sources"][0]
        arguments = {
            "artifact": source["artifact"],
            "expected_media_type": source["media_type"],
            "expected_size_bytes": source["size_bytes"],
        }
        del arguments[parameter]
        missing_parameters = (parameter,)
    fixture.decision.update(
        identity=decision_identity(fixture.m.request).model_dump(mode="json"),
        position_reference=system["position_reference"],
        selected_skill=capability["reference"],
        disposition="request_input",
        plan=[
            {
                "step_key": "verify",
                "capability": capability["reference"],
                "arguments_json": json.dumps(arguments),
                "input_references": [],
                "depends_on": [],
            }
        ],
        missing_inputs=[
            {
                "step_key": "verify",
                "parameter": name,
                "input_schema_checksum": capability["input_schema_checksum"],
                "reason": "A real schema field is awaiting explicit input.",
            }
            for name in missing_parameters
        ],
        semantics={
            "catalog_checksum": system["semantic_catalog_checksum"],
            "logical_skill_key": None,
            "missing_input_keys": ["artifact_reference"],
        },
    )
    fixture.checker = AgentDecisionChecker(
        cast(RegistryService, fixture.registry),
        cast(RuntimePolicyService, fixture.policies),
        cast(ArtifactService, fixture.artifacts),
        fixture,
        fixture.contracts,
        DeploymentCatalog(
            (*platform_bindings(), document_connector_binding(), *file_inspection_v2_bindings()),
            required_dependencies={
                **platform_dependency_requirements(),
                **file_inspection_v2_dependency_requirements(),
            },
        ),
    )
    return fixture, capability


@pytest.mark.parametrize("parameter", ["artifact", "expected_size_bytes", "all_missing"])
async def test_v13_wire_copied_hash_and_reference_pass_complete_request_input_check(
    parameter: str,
) -> None:
    fixture, capability = copied_request_input(parameter)
    result = await fixture.check()
    assert isinstance(result.proposal, AcceptanceAgentDecisionV2)
    assert result.proposal.disposition == "request_input"
    assert result.proposal.plan[0].capability.model_dump(mode="json") == capability["reference"]
    assert (
        result.proposal.missing_inputs[0].input_schema_checksum
        == capability["input_schema_checksum"]
    )
    expected = (
        ("artifact", "expected_media_type", "expected_size_bytes")
        if parameter == "all_missing"
        else (parameter,)
    )
    assert result.steps[0].missing_parameters == expected
    assert fixture.native_calls >= 2
    assert any(
        call.args[1] is AssetKind.SKILL for call in fixture.registry.get_version.await_args_list
    )
    # A valid proposal is still incomplete and grants no execution permission.
    with pytest.raises(AgentDecisionError, match="parameters_incomplete"):
        result.materialize("verify", {})


@pytest.mark.parametrize(
    "damage",
    ["registry_checksum", "wrong_hash", "absent_step", "unknown_parameter", "duplicate_parameter"],
)
async def test_complete_checker_rejects_noncopyable_or_unbound_missing_fields(damage: str) -> None:
    fixture, capability = copied_request_input()
    missing = fixture.decision["missing_inputs"][0]
    if damage == "registry_checksum":
        assert capability["reference"]["checksum"] != capability["input_schema_checksum"]
        missing["input_schema_checksum"] = capability["reference"]["checksum"]
    elif damage == "wrong_hash":
        missing["input_schema_checksum"] = "f" * 64
    elif damage == "absent_step":
        fixture.decision["plan"] = []
    elif damage == "unknown_parameter":
        missing["parameter"] = "artifact_payload_or_content"
    else:
        fixture.decision["missing_inputs"].append(dict(missing))
    with pytest.raises(AgentDecisionError, match=r"agent\.missing_input_invalid"):
        await fixture.check()
