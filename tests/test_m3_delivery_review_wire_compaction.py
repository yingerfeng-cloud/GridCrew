"""Software-only review wire checks; no Task, model, database or account access."""

import copy
import json
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.position_blueprints import platform_position_templates
from gridcrew_domain.assembly import payload_checksum
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_model_gateway.native_context import (
    REVIEW_DECODE,
    SYMBOLS,
    compact_context,
    compact_review_context,
    review_required_indices,
)
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.delivery_review_bindings import delivery_review_binding

from tests.test_m3_native_argument_keys import compose, fixture
from tests.test_m3_openai_provider import target


def review_fixture() -> tuple[Any, Any]:
    f, approved = fixture("delivery_review")
    role = next(r for r in platform_position_templates(version=6) if r.key == "delivery_review")
    body = f.m.body
    file_binding = next(
        c.binding
        for c in deployed_agent_contracts()
        if c.binding.binding_id == "gridcrew.m3.file.verify.skill.v3"
    )
    # Role6 requires FileV3; the older fixture starts with Role2's FileV2.
    for descriptor in (
        *body["content"]["skills"],
        *(node["descriptor"] for node in body["dependency_manifest"]["nodes"]),
    ):
        if descriptor["binding_id"] == "gridcrew.m3.file.verify.skill.v2":
            descriptor.update(
                binding_id=file_binding.binding_id,
                implementation_digest=file_binding.implementation_digest,
                input_schema_checksum=file_binding.input_schema_checksum,
                output_schema_checksum=file_binding.output_schema_checksum,
            )
    body["content"].update(
        responsibilities=list(role.responsibilities),
        prohibited_goals=list(role.prohibited_goals),
        escalation_rules=list(role.escalation_rules),
    )
    binding = delivery_review_binding()
    dep = copy.deepcopy(body["content"]["skills"][0])
    dep["reference"]["object_id"] = str(uuid4())
    dep.update(
        binding_id=binding.binding_id,
        implementation_digest=binding.implementation_digest,
        input_schema_checksum=binding.input_schema_checksum,
        output_schema_checksum=binding.output_schema_checksum,
    )
    body["content"]["skills"].append(dep)
    body["dependency_manifest"]["nodes"].append({"descriptor": dep, "dependencies": []})
    read_binding = next(
        c.binding
        for c in deployed_agent_contracts()
        if c.binding.binding_id == "gridcrew.m3.document.read.tool.v1"
    )
    read = copy.deepcopy(dep)
    read["reference"].update(kind="tool", object_id=str(uuid4()))
    read.update(
        binding_id=read_binding.binding_id,
        implementation_digest=read_binding.implementation_digest,
        input_schema_checksum=read_binding.input_schema_checksum,
        output_schema_checksum=read_binding.output_schema_checksum,
    )
    body["content"]["tools"].append(read)
    body["dependency_manifest"]["nodes"].append({"descriptor": read, "dependencies": []})
    body["dependency_checksum"] = payload_checksum(body["dependency_manifest"])
    f.m.composer = ModelMessageComposer(
        (CompiledModelOutput(f.m.validator.contract, f.m.validator.schema_bytes),),
        agent_capabilities=deployed_agent_contracts(),
        compact_schema_annotations=True,
        governance_profile="gridcrew.model.trusted-governance.v25",
    )
    f.rebind()
    return f, approved


def schema_frame() -> dict[str, Any]:
    f, approved = review_fixture()
    system = json.loads(json.loads(compose(f, approved))[0]["content"])
    return compact_context(system)


def test_required_indices_preserve_every_expanded_schema_and_business_literal() -> None:
    original = schema_frame()
    before = copy.deepcopy(original)
    encoded = review_required_indices(original)
    physical = json.loads(json.dumps(encoded, ensure_ascii=False, sort_keys=True))
    assert encoded["schema_node_encoding"]["profile"].endswith(".v4")
    assert encoded["schema_node_encoding"]["decode"] == REVIEW_DECODE
    assert review_required_indices(physical, expand=True) == original
    # Exact context equality also retains recursive $ref graphs; do not inline
    # recursive JSON-value schemas into an unbounded tree.
    assert original == before


def test_required_indices_reject_out_of_range_and_preserve_unknown_metadata() -> None:
    original = schema_frame()
    unknown = copy.deepcopy(original)
    unknown["schema_node_encoding"]["profile"] = "unrecognized"
    assert review_required_indices(unknown) == unknown
    unsupported_refs = copy.deepcopy(original)
    unsupported_refs["schema_node_encoding"]["refs"][0] = "#/definitions/literal"
    assert review_required_indices(unsupported_refs) == unsupported_refs
    encoded = review_required_indices(original)
    keys = encoded["schema_node_encoding"]["keys"]
    code = SYMBOLS[keys.index("required")]
    properties = SYMBOLS[keys.index("properties")]
    encoded["schema_fragments"]["invalid-required-index"] = [
        properties + code,
        {"0": True, "a/~": False},
        [2],
    ]
    with pytest.raises(ValueError, match="required_index_invalid"):
        review_required_indices(encoded, expand=True)


def test_required_indices_follow_sorted_literal_names_after_json_transport() -> None:
    original = schema_frame()
    keys = original["schema_node_encoding"]["keys"]
    properties = SYMBOLS[keys.index("properties")]
    required = SYMBOLS[keys.index("required")]
    original["schema_fragments"]["literal-names"] = [
        properties + required,
        {"中文": True, "properties": False, "a/~": True, "0": False},
        ["中文", "a/~", "0"],
    ]
    encoded = review_required_indices(original)
    assert (
        encoded["schema_fragments"]["literal-names"][1]
        == original["schema_fragments"]["literal-names"][1]
    )
    assert encoded["schema_fragments"]["literal-names"][2] == [3, 1, 0]
    physical = json.loads(json.dumps(encoded, sort_keys=True, ensure_ascii=False))
    assert review_required_indices(physical, expand=True) == original


def test_review_wire_preserves_strict_output_and_all_nontechnical_capability_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, approved = review_fixture()
    messages = compose(f, approved)
    actual = json.loads(_encode_text_chat_payload(f.m.request, target(), messages))
    from gridcrew_model_gateway import native_context

    # Compare the production encoder with only this late projection disabled;
    # canonical schema, request, catalog and source compilation all stay real.
    monkeypatch.setattr(
        native_context, "compact_review_context", lambda value: copy.deepcopy(value)
    )
    control = json.loads(_encode_text_chat_payload(f.m.request, target(), messages))
    assert actual["response_format"] == control["response_format"]
    assert actual["messages"][1:] == control["messages"][1:]
    assert len(json.dumps(actual)) < len(json.dumps(control))
    current = json.loads(actual["messages"][0]["content"])
    old = json.loads(control["messages"][0]["content"])
    assert current["review_refs"] == old["review_refs"] == "full delivery JSON, declared pairs"
    assert current["schema_node_encoding"]["profile"].endswith(".v4")
    assert "schema_encoding" not in current and "schema_encoding" not in old
    assert current["schema_node_encoding"]["property_names"]
    assert current["role"] == old["role"]
    expected_governance = copy.deepcopy(old["governance"])
    del expected_governance["profile"], expected_governance["policy_checksum"]
    assert current["governance"] == expected_governance
    expected_catalog = copy.deepcopy(old["semantic_catalog"])
    del expected_catalog["profile"], expected_catalog["catalog_version"]
    assert current["semantic_catalog"] == expected_catalog
    assert current.get("new_publication_proposal") == old.get("new_publication_proposal")
    assert current["instructions"] == old["instructions"]
    decoded = review_required_indices(current, expand=True)
    before_caps = [
        dict(zip(old["capabilities"]["columns"], row, strict=True))
        for row in old["capabilities"]["rows"]
    ]
    actual_caps = [
        dict(zip(decoded["capabilities"]["columns"], row, strict=True))
        for row in decoded["capabilities"]["rows"]
    ]
    for capability in before_caps:
        if isinstance(capability["reference"], list):
            capability["reference"] = dict(
                zip(
                    ("kind", "object_id", "version", "checksum"),
                    capability["reference"],
                    strict=True,
                )
            )
    for capability in actual_caps:
        if isinstance(capability["reference"], list):
            capability["reference"] = dict(
                zip(
                    ("kind", "object_id", "version", "checksum"),
                    capability["reference"],
                    strict=True,
                )
            )
    assert actual_caps == before_caps
    assert all(len(capability["reference"]["checksum"]) == 64 for capability in actual_caps)
    assert all(len(capability["input_schema_checksum"]) == 64 for capability in actual_caps)
    assert decoded["schema_fragments"] == old["schema_fragments"]


def test_review_projection_preserves_a_supplied_publication_proposal() -> None:
    original = schema_frame()
    original["new_publication_proposal"] = {
        "publication_key": "task." + uuid4().hex,
        "expected_version": 0,
        "status": "proposed_new_target_requires_preview",
        "grants_authority": False,
    }
    projected = compact_review_context(original)
    assert projected["new_publication_proposal"] == original["new_publication_proposal"]


def test_legacy_role_wire_never_selects_review_projection() -> None:
    f, approved = fixture("delivery_review")
    body = json.loads(_encode_text_chat_payload(f.m.request, target(), compose(f, approved)))
    context = json.loads(body["messages"][0]["content"])
    assert context["schema_node_encoding"]["profile"].endswith(".v3")
    assert "input_schema_checksum" in context["capabilities"]["columns"]
    reference = context["capabilities"]["columns"].index("reference")
    assert all("checksum" in row[reference] for row in context["capabilities"]["rows"])


def test_review_compares_the_supplied_pair_without_assuming_it_requires_a_receipt() -> None:
    f, inputs = review_fixture()
    previous = json.loads(compose(f, inputs))
    current = json.loads(
        compose(f, inputs, governance_profile="gridcrew.model.trusted-governance.v28")
    )
    assert previous[1:] == current[1:]
    old_system, system = (json.loads(messages[0]["content"]) for messages in (previous, current))
    old, new = old_system.pop("governance"), system.pop("governance")
    assert old_system == system
    assert old.pop("profile").endswith(".v25") and new.pop("profile").endswith(".v28")
    previous_rules, rules = old.pop("instructions"), new.pop("instructions")
    assert old == new
    assert "For pair checks use both docs, no extra receipt. If missing:" in rules
    assert rules.startswith(previous_rules.partition("Missing:Schema fields;")[0])
    assert rules.endswith(previous_rules.partition("Supplied/tool fields add none.")[2])
    assert "review=>delivery_receipt" in rules
    f, inputs = fixture("file_verify")
    previous = json.loads(json.loads(compose(f, inputs))[0]["content"])["governance"]
    current = json.loads(
        json.loads(compose(f, inputs, governance_profile="gridcrew.model.trusted-governance.v28"))[
            0
        ]["content"]
    )["governance"]
    assert current == {**previous, "profile": "gridcrew.model.trusted-governance.v28"}


def test_pending_review_fields_come_from_the_selected_skill_and_survive_both_wire_frames() -> None:
    from types import SimpleNamespace
    from typing import cast

    from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
    from gridcrew_application.model_repairs import repair_messages
    from gridcrew_contracts.delivery_review import DeliveryReviewInput
    from gridcrew_contracts.model_repairs import ModelRepairDocument

    f, approved = review_fixture()
    old = compose(f, approved, governance_profile="gridcrew.model.trusted-governance.v28")
    current = compose(f, approved, governance_profile="gridcrew.model.trusted-governance.v29")
    original, updated = json.loads(old), json.loads(current)
    assert original[1:] == updated[1:]
    lhs, rhs = (json.loads(frames[0]["content"]) for frames in (original, updated))
    hint = rhs.pop("pending_review")
    assert hint["required"] == DeliveryReviewInput.model_json_schema()["required"]
    assert "source_step" in hint["required"] and "delivery_step" in hint["required"]
    assert rhs["governance"].pop("profile").endswith(".v29")
    assert lhs["governance"].pop("profile").endswith(".v28") and lhs == rhs
    repair = cast(
        ModelRepairDocument,
        SimpleNamespace(
            feedback_version=2,
            source=SimpleNamespace(reason_code="agent.structure.schema_validation"),
        ),
    )
    for messages in (current, repair_messages(current, repair)):
        wire = json.loads(_encode_text_chat_payload(f.m.request, target(), messages))
        assert json.loads(wire["messages"][0]["content"])["pending_review"] == hint
        assert not observe_input_boundary(
            f.m.request,
            messages,
            approved.case_id,
            estimated_contexts_enabled=True,
            approved_case_input=approved,
            expected_request_view_version=5,
        ).violations


def test_pending_guidance_keeps_supplied_review_and_other_roles_byte_identical() -> None:
    from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin

    from tests.test_m3_review_claim_message_inputs import message_input

    for f, approved in (
        message_input("delivery_review-N02", runtime_binding_pin(version=2)),
        fixture("file_verify"),
        fixture("source_cite"),
    ):
        previous = compose(f, approved, governance_profile="gridcrew.model.trusted-governance.v28")
        current = compose(f, approved, governance_profile="gridcrew.model.trusted-governance.v29")
        assert current == previous


@pytest.mark.parametrize("role", ["file_verify", "delivery_review", "source_cite"])
def test_pending_input_distinguishes_skill_fields_from_missing_business_inputs(role: str) -> None:
    from tests.test_m3_prompt_v12_history_compatibility import repair

    f, approved = review_fixture() if role == "delivery_review" else fixture(role)
    previous = compose(f, approved, governance_profile="gridcrew.model.trusted-governance.v29")
    current = compose(f, approved, governance_profile="gridcrew.model.trusted-governance.v30")
    old, new = json.loads(previous), json.loads(current)
    assert old[1:] == new[1:]
    user = json.loads(new[1]["content"])
    assert not user["sources"] and None in user["task_request"]["parameters"].values()
    hint = json.loads(new[0]["content"])["pending_input"]
    selected = {skill.binding_id for skill in f.m.release.content.skills}
    assert hint["required_by_skill"] == {
        key: contract.input_type.model_json_schema().get("required", [])
        for (kind, key), contract in f.m.composer._agent_contracts.items()
        if kind == "skill" and key in selected
    }
    assert (
        "depends_on=[]" in hint["instructions"]
        and "task_request.parameters" in hint["instructions"]
    )
    for messages in (current, repair(current)):
        wire = json.loads(_encode_text_chat_payload(f.m.request, target(), messages))
        assert json.loads(wire["messages"][0]["content"])["pending_input"] == hint


def test_supplied_review_preserves_original_messages() -> None:
    from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin

    from tests.test_m3_review_claim_message_inputs import message_input

    f, approved = message_input("delivery_review-N02", runtime_binding_pin(version=2))
    assert compose(
        f, approved, governance_profile="gridcrew.model.trusted-governance.v30"
    ) == compose(f, approved, governance_profile="gridcrew.model.trusted-governance.v29")
