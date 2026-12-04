"""V3 covers the unmodified N06 request manifest, independently of its two-fact oracle."""

import json
from dataclasses import replace
from importlib.resources import files
from typing import cast
from uuid import UUID

import pytest
from gridcrew_application.acceptance_decisions import acceptance_semantic_catalog_checksum
from gridcrew_application.agent_decisions import AgentDecisionChecker, decision_identity
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.file_inspection_v3 import inspect_file_bytes_v3, verify_file_v3
from gridcrew_application.registry import RegistryService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.source_observations import (
    ObservationCoverageError,
    require_delivered_observations,
    require_planned_observations,
    required_source_observations,
)
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.file_inspection_v3 import (
    FILE_SKILL_BINDING_V3,
    FILE_TOOL_BINDING_V3,
    FileInspectionInputV3,
)
from gridcrew_persistence.file_content_v3 import RecordedFileToolV3
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog

from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


async def test_v3_single_step_covers_every_locator_from_original_n06_request() -> None:
    f, approved = bound_fixture(version=15, case_id="file_verify-N06")
    old_skill = f.records[f.skill.object_id]
    old_tool = next(
        r
        for r in f.records.values()
        if r.definition.binding is not None
        and r.definition.binding.binding_id == "gridcrew.m3.artifact.inspect.tool.v2"
    )
    f.records[f.skill.object_id] = f.finish_version(
        old_skill.reference, replace(old_skill.definition, dependencies=(old_tool.descriptor(),))
    )
    f.contracts = deployed_agent_contracts()
    wanted = required_source_observations(approved, f.m.request)
    assert wanted.items[0].locators == (
        "$sha256",
        "$byte_length",
        "$record_count",
        "records.0.value",
    )
    tool = f.version(FILE_TOOL_BINDING_V3, UUID(int=20010))
    skill = f.version(FILE_SKILL_BINDING_V3, UUID(int=20012))
    skill = f.finish_version(
        skill.reference, replace(skill.definition, dependencies=(tool.descriptor(),))
    )
    f.records[skill.reference.object_id] = skill
    f.skill = AssetVersionContract.model_validate(skill.reference.to_payload())
    f.m.body["content"]["skills"].append(skill.descriptor().to_payload())
    f.m.body["dependency_manifest"]["nodes"].extend(
        (
            {
                "descriptor": skill.descriptor().to_payload(),
                "dependencies": [tool.descriptor().to_payload()],
            },
            {"descriptor": tool.descriptor().to_payload(), "dependencies": []},
        )
    )
    f.rebind()
    wanted = required_source_observations(approved, f.m.request)
    p = FileInspectionInputV3(
        artifact=wanted.items[0].artifact,
        expected_size_bytes=f.m.sources[1].size_bytes,
        expected_media_type="application/json",
        locators=wanted.items[0].locators,
    )
    f.decision["selected_skill"] = f.skill.model_dump(mode="json")
    f.decision["plan"] = [
        {
            "step_key": "verify",
            "capability": f.skill.model_dump(mode="json"),
            "arguments_json": p.model_dump_json(),
        }
    ]
    f.decision["identity"] = decision_identity(f.m.request).model_dump(mode="json")
    f.decision["position_reference"] = f.m.release.content.position.model_dump(mode="json")
    f.decision["semantics"] = {
        "catalog_checksum": acceptance_semantic_catalog_checksum(version=3),
        "logical_skill_key": "file_verify",
        "missing_input_keys": [],
    }
    f.checker = AgentDecisionChecker(
        cast(RegistryService, f.registry),
        cast(RuntimePolicyService, f.policies),
        cast(ArtifactService, f.artifacts),
        f,
        f.contracts,
        packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
    )
    checked = await f.checker.check(
        subject=f.subject,
        binding=f.binding,
        request=f.m.request,
        release=f.m.release,
        response=json.dumps(f.decision).encode(),
        requirements=wanted,
    )
    assert len(checked.steps) == 1 and checked.steps[0].contract.tool_operations == 1
    require_planned_observations(wanted, f.m.request, checked)
    output = inspect_file_bytes_v3(p, f.m.sources[1].content)
    result = await verify_file_v3(p, RecordedFileToolV3(p, output))
    require_delivered_observations(wanted, f.m.request, {"verify": result})
    with pytest.raises(ObservationCoverageError):
        require_delivered_observations(
            wanted, f.m.request, {"verify": result.model_copy(update={"facts": result.facts[:-1]})}
        )
