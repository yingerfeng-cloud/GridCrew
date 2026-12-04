"""V5 aligns declared FileV3 capabilities; old templates and strict readers remain intact.

Registry, IAM and Dataset sources are explicit software fixtures. These tests do
not claim model behavior, actual runtime latency, publication or acceptance.
"""

import copy
import hashlib
import json
from typing import Any, cast

import pytest
from gridcrew_application.acceptance_decisions import (
    acceptance_semantic_catalog,
    native_argument_decision_validator,
)
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.position_blueprints import CITE, FILE_V2, platform_position_templates
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.file_inspection_v3 import FILE_SKILL_BINDING_V3, FILE_TOOL_BINDING_V3
from gridcrew_tool_gateway.agent_contracts import file_inspection_v3_agent_contracts

from tests import test_m3_prompt_v10 as builder
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, frames


def test_v5_uses_existing_file_v3_without_rewriting_the_four_historical_template_versions() -> None:
    for old, new in zip(
        platform_position_templates(version=4), platform_position_templates(version=5), strict=True
    ):
        assert old.key == new.key and old.name == new.name
        assert new.version == 5 and old.version == 4
        assert new.responsibilities[0] == old.responsibilities[0]
        assert new.responsibilities[2:] == old.responsibilities[2:]
        assert new.prohibited_goals == old.prohibited_goals
        assert new.escalation_rules == old.escalation_rules
        expected = [
            item.model_copy(update={"binding_id": FILE_SKILL_BINDING_V3})
            if item.kind == "skill" and item.binding_id == FILE_V2
            else item
            for item in old.capability_requirements
        ]
        if new.key == "file_verify":
            expected.insert(
                -1,
                expected[0].model_copy(update={"binding_id": CITE, "required": False}),
            )
        assert list(new.capability_requirements) == expected
        assert (
            new.checksum
            == hashlib.sha256(
                assembly_bytes(new.model_dump(mode="json", exclude={"checksum"}))
            ).hexdigest()
        )
        assert old.checksum != new.checksum
    assert acceptance_semantic_catalog(version=5)["catalog_version"] == 5


@pytest.mark.parametrize("role", ["source_cite", "file_verify", "delivery_review"])
def test_actual_composer_and_independent_observer_agree_on_v5_file_v3(
    monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    # Reuse the production-schema fixture builder with the actual installed V3
    # bindings, rather than relabeling V2 capabilities after messages are sent.
    with monkeypatch.context() as selected:
        selected.setattr(
            builder, "file_inspection_v2_agent_contracts", file_inspection_v3_agent_contracts
        )
        selected.setattr(builder, "FILE_SKILL_BINDING_V2", FILE_SKILL_BINDING_V3)
        selected.setattr(builder, "FILE_TOOL_BINDING_V2", FILE_TOOL_BINDING_V3)
        fixture, approved = bound_fixture(role, version=27, case_id=role + "-N03")
    source = next(t for t in platform_position_templates(version=5) if t.key == role)
    for field in ("responsibilities", "prohibited_goals", "escalation_rules"):
        fixture.m.body["content"][field] = list(getattr(source, field))
    validator = native_argument_decision_validator()
    fixture.m.validator = cast(Any, validator)
    fixture.m.composer = ModelMessageComposer(
        (CompiledModelOutput(validator.contract, validator.schema_bytes),),
        agent_capabilities=tuple(fixture.m.composer._agent_contracts.values()),
        compact_schema_annotations=True,
        governance_profile="gridcrew.model.trusted-governance.v25",
    )
    fixture.rebind()
    raw = fixture.m.composer.compose(
        fixture.m.request,
        fixture.m.release,
        fixture.m.prompt,
        fixture.m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        context_profile="gridcrew.model.acceptance-context.v5",
    )
    system, user = frames(raw)
    assert system["semantic_catalog"]["catalog_version"] == 5
    assert FILE_SKILL_BINDING_V3 in {c["binding_id"] for c in system["capabilities"]}
    assert FILE_V2 not in {c["binding_id"] for c in system["capabilities"]}
    assert user["task_request"]["goal"] == json.loads(approved.content)["goal"]
    assert approved.case_id is not None
    case_id = approved.case_id

    def observe(body: bytes) -> tuple[str, ...]:
        return observe_input_boundary(
            fixture.m.request,
            body,
            case_id,
            estimated_contexts_enabled=True,
            approved_case_input=approved,
            expected_request_view_version=5,
        ).violations

    assert not observe(raw)
    # The old template still rejects this new binding. No old whitelist or
    # recorded result is widened to manufacture a passing historical outcome.
    previous = next(t for t in platform_position_templates(version=4) if t.key == role)
    damaged = copy.deepcopy(system)
    damaged["role"]["responsibilities"] = list(previous.responsibilities)
    altered = json.loads(raw)
    altered[0]["content"] = json.dumps(damaged)
    assert "system_instructions" in observe(json.dumps(altered).encode())
    damaged = copy.deepcopy(system)
    damaged["capabilities"][0]["binding_id"] = "unregistered.skill.v999"
    altered[0]["content"] = json.dumps(damaged)
    assert "system_instructions" in observe(json.dumps(altered).encode())
