"""The model sees existing parser constraints; no repair or execution is invented."""

import copy
import json

import pytest
from gridcrew_application.acceptance_decisions import acceptance_decision_validator
from gridcrew_application.model_context_v5 import expand_ordered_schema_context
from gridcrew_application.model_decision_schema_context import typed_decision_schema_context
from gridcrew_application.model_messages import acceptance_prompt_definition
from gridcrew_application.model_schema_context import (
    expand_schema_roots,
    fragment_context,
    validate_fragment_context,
)
from gridcrew_application.model_schema_vocabulary import (
    expand_vocabulary_context,
    minimal_schema_context,
)
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV2
from gridcrew_contracts.model_repairs import STRUCTURAL_REASONS
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.test_m3_evaluation_input_rechecks import v8_boundary
from tests.test_m3_role_v2_model_context import role_v2_fixture


def v9_fixture() -> DecisionFixture:
    f = role_v2_fixture(publication=True)
    snapshot = f.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=9)}
    )
    f.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    f.rebind()
    return f


def test_typed_view_exposes_the_real_reference_kinds_and_preserves_wire_contract() -> None:
    validator = acceptance_decision_validator()
    before = validator.schema_bytes
    assert validator.contract.checksum == (
        "da5bc6f7948f3098f236f5c00805a5a6bdc2e9616e932f178e4d8e45e9f5c70d"
    )
    original = json.loads(before)
    projected = typed_decision_schema_context(original)
    assert projected["$defs"] == original["$defs"]
    assert {k: v for k, v in projected.items() if k != "allOf"} == original
    rules = projected["allOf"][-1]["properties"]
    assert rules["selected_skill"]["anyOf"] == [
        {"type": "null"},
        {"type": "object", "properties": {"kind": {"const": "skill"}}},
    ]
    assert rules["position_reference"]["properties"]["kind"] == {"const": "position"}
    assert rules["plan"]["items"]["properties"]["capability"]["properties"]["kind"] == {
        "enum": ["skill", "tool"]
    }
    assert validator.schema_bytes == before and "allOf" not in original


@pytest.mark.parametrize("kind", ["tool", "connector", "position"])
def test_selected_skill_kinds_in_the_view_are_already_rejected_by_the_real_parser(
    kind: str,
) -> None:
    f = role_v2_fixture(publication=True)
    assert AcceptanceAgentDecisionV2.model_validate_json(json.dumps(f.decision), strict=True)
    changed = copy.deepcopy(f.decision)
    changed["selected_skill"]["kind"] = kind
    with pytest.raises(ValidationError, match="typed position and skill references"):
        AcceptanceAgentDecisionV2.model_validate_json(json.dumps(changed), strict=True)
    assert len(STRUCTURAL_REASONS) == 6


def test_v9_uses_only_actual_skill_options_and_reversible_typed_schema_fragments() -> None:
    f = v9_fixture()
    frames = json.loads(
        f.m.composer.compose(
            f.m.request,
            f.m.release,
            f.m.prompt,
            f.m.sources,
            context_profile="gridcrew.model.acceptance-context.v2",
        )
    )
    system = json.loads(frames[0]["content"])
    expected = minimal_schema_context(json.loads(acceptance_decision_validator().schema_bytes))
    assert system["selected_skill_options"] == [
        [str(dep.reference.object_id), dep.reference.version] for dep in f.m.release.content.skills
    ]
    observed = v8_boundary(f, frames)
    assert not observed.violations
    assert system["output_json_schema"] == typed_decision_schema_context(expected)
    encoded = fragment_context(system)
    validate_fragment_context(encoded)
    assert (
        expand_schema_roots([encoded["output_json_schema"]], encoded["schema_fragments"])[0]
        == system["output_json_schema"]
    )
    frames[0]["content"] = json.dumps(encoded)
    assert not v8_boundary(f, frames).violations


@pytest.mark.parametrize(
    "damage", ["schema", "tool_choice", "missing_choice", "extra_choice", "boolean_number"]
)
def test_v9_independent_boundary_rejects_changed_schema_or_skill_options(damage: str) -> None:
    f = v9_fixture()
    frames = json.loads(
        f.m.composer.compose(
            f.m.request,
            f.m.release,
            f.m.prompt,
            f.m.sources,
            context_profile="gridcrew.model.acceptance-context.v2",
        )
    )
    system = json.loads(frames[0]["content"])
    if damage == "schema":
        del system["output_json_schema"]["allOf"]
    elif damage == "boolean_number":
        system["output_json_schema"]["$defs"]["AgentDecisionIdentity"]["properties"][
            "input_revision"
        ]["minimum"] = True
    elif damage == "tool_choice":
        tool = next(
            c["reference"] for c in system["capabilities"] if c["reference"]["kind"] == "tool"
        )
        system["selected_skill_options"][0] = [tool["object_id"], tool["version"]]
    elif damage == "missing_choice":
        del system["selected_skill_options"]
    else:
        system["selected_skill_options"].append(system["selected_skill_options"][0])
    frames[0]["content"] = json.dumps(system)
    assert "system_instructions" in v8_boundary(f, frames).violations


def test_structure_role_uses_its_new_real_file_contract_and_preserves_old_layouts() -> None:
    from dataclasses import replace
    from typing import Any, cast
    from uuid import UUID

    from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
    from gridcrew_application.position_blueprints import platform_position_templates
    from gridcrew_contracts.assembly import AssetVersionContract
    from gridcrew_contracts.file_inspection_v2 import (
        FILE_SKILL_BINDING_V2,
        FILE_TOOL_BINDING_V2,
    )

    f = DecisionFixture(semantic_v2=True)
    from gridcrew_tool_gateway.agent_contracts import file_inspection_v2_agent_contracts

    f.contracts = (*f.contracts, *file_inspection_v2_agent_contracts())
    tool = f.version(FILE_TOOL_BINDING_V2, UUID(int=300))
    skill = f.version(FILE_SKILL_BINDING_V2, UUID(int=301))
    skill = f.finish_version(
        skill.reference, replace(skill.definition, dependencies=(tool.descriptor(),))
    )
    f.m.body["content"]["skills"] = [skill.descriptor().to_payload()]
    f.m.body["dependency_manifest"]["nodes"] = [
        n
        for n in f.m.body["dependency_manifest"]["nodes"]
        if n["descriptor"]["reference"]["kind"] not in {"skill", "tool"}
    ] + [
        {
            "descriptor": skill.descriptor().to_payload(),
            "dependencies": [tool.descriptor().to_payload()],
        },
        {"descriptor": tool.descriptor().to_payload(), "dependencies": []},
    ]
    f.skill = AssetVersionContract.model_validate(skill.reference.to_payload())
    role = next(r for r in platform_position_templates(version=3) if r.key == "file_verify")
    for field in ("responsibilities", "prohibited_goals", "escalation_rules"):
        f.m.body["content"][field] = list(getattr(role, field))
    snapshot = f.m.prompt.snapshot.model_copy(
        update={"definition": acceptance_prompt_definition(version=9)}
    )
    f.m.prompt = RuntimePolicyVersionRecord(
        snapshot, payload_checksum(snapshot.model_dump(mode="json"))
    )
    validator = acceptance_decision_validator()
    f.m.validator = cast(Any, validator)
    f.m.composer = ModelMessageComposer(
        (CompiledModelOutput(validator.contract, validator.schema_bytes),),
        agent_capabilities=f.contracts,
        compact_schema_annotations=True,
    )
    f.rebind()
    for profile in (
        "gridcrew.model.acceptance-context.v2",
        "gridcrew.model.acceptance-context.v3",
        "gridcrew.model.acceptance-context.v4",
    ):
        raw = f.m.composer.compose(
            f.m.request, f.m.release, f.m.prompt, f.m.sources, context_profile=profile
        )
        frames = json.loads(raw)
        system, user = [json.loads(frame["content"]) for frame in frames]
        assert system["capabilities"][0]["binding_id"] == FILE_SKILL_BINDING_V2
        assert system["semantic_catalog"]["catalog_version"] == 3
        assert system["selected_skill_options"] == [[str(f.skill.object_id), f.skill.version]]
        assert len(user["sources"]) == 1 and "task_request" in user
        assert not v8_boundary(f, frames).violations


@pytest.mark.parametrize("legacy_vocabulary", [False, True])
def test_v9_default_view_roundtrips_and_is_independently_checked(
    legacy_vocabulary: bool,
) -> None:
    import hashlib

    f = v9_fixture()
    from gridcrew_contracts.runtime_policies import PromptTemplateDefinition

    definition = f.m.prompt.snapshot.definition
    assert isinstance(definition, PromptTemplateDefinition)
    assert len(definition.instructions.encode()) == 408
    assert hashlib.sha256(definition.instructions.encode()).hexdigest() == (
        "cab81a70fb65e8512fd64744ca150f8b60c6b6a6bc1b08c19d258affb702aff2"
    )
    frames = json.loads(
        f.m.composer.compose(
            f.m.request,
            f.m.release,
            f.m.prompt,
            f.m.sources,
            context_profile="gridcrew.model.acceptance-context.v4",
        )
        if legacy_vocabulary
        else f.m.compose()
    )
    encoded = json.loads(frames[0]["content"])
    assert encoded["profile"] == (
        "gridcrew.model.acceptance-context.v4"
        if legacy_vocabulary
        else "gridcrew.model.acceptance-context.v5"
    )
    decoded = (
        expand_vocabulary_context(encoded)
        if legacy_vocabulary
        else expand_ordered_schema_context(encoded)
    )
    assert decoded["profile"] == "gridcrew.model.acceptance-context.v3"
    assert not v8_boundary(f, frames).violations
    frames[0]["content"] = json.dumps(decoded)
    assert not v8_boundary(f, frames).violations
    user = json.loads(frames[1]["content"])
    user["sources"][0]["line_count"] = True
    frames[1]["content"] = json.dumps(user)
    assert "source_payload" in v8_boundary(f, frames).violations


@pytest.mark.parametrize("repair", [False, True])
async def test_vocabulary_history_and_bounded_repair_reconstruct_exactly_without_execution(
    monkeypatch: pytest.MonkeyPatch,
    repair: bool,
) -> None:
    from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture

    monkeypatch.setattr("tests.fixtures.m3_agent_evidence_store.DecisionFixture", v9_fixture)
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, estimated_inputs=True, repair=repair
    )
    before = f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts)
    f.deny_authority = True
    f.reader._observe_input_boundaries = True
    result = await f.read_decisions()
    assert result.message_sources is not None and result.message_sources.messages
    assert all(v.verification == "reconstructed_exact" for v in result.message_sources.messages)
    captures = [a.input for c in result.models.calls for a in c.attempts if a.sent_at is not None]
    assert captures and all(
        v is not None and v.boundary is not None and not v.boundary.violations for v in captures
    )
    assert before == (f.posts, len(f.audit), f.blobs.writes, len(f.evidence), len(f.receipts))


@pytest.mark.parametrize("role_key", ["source_cite", "delivery_review"])
def test_v9_metadata_is_used_for_every_role_and_rejects_raw_content_substitution(
    role_key: str,
) -> None:
    from uuid import uuid4

    from gridcrew_application.position_blueprints import CITE, platform_position_templates

    f = v9_fixture()
    role = next(r for r in platform_position_templates(version=2) if r.key == role_key)
    cite = f.version(CITE, uuid4())
    descriptor = cite.descriptor().to_payload()
    f.m.body["content"]["skills"].append(descriptor)
    f.m.body["dependency_manifest"]["nodes"].append({"descriptor": descriptor, "dependencies": []})
    for key in ("responsibilities", "prohibited_goals", "escalation_rules"):
        f.m.body["content"][key] = list(getattr(role, key))
    f.rebind()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    assert len(user["sources"]) == 1
    row = user["sources"][0]
    assert row["raw_content_exported"] is False
    assert "content_utf8" not in row and "line_count" in row
    assert not v8_boundary(f, frames).violations
    row["content_utf8"] = f.m.sources[1].content.decode()
    frames[1]["content"] = json.dumps(user)
    assert "source_payload" in v8_boundary(f, frames).violations
