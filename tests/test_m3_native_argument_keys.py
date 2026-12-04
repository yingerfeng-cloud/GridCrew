"""Provider key constraints from bound schemas; no model, database or network I/O."""

import copy
import hashlib
import json
from typing import Any, cast

import pytest
from gridcrew_application.acceptance_decisions import native_argument_decision_validator
from gridcrew_application.model_context_v5 import expand_native_argument_context
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_contracts.acceptance_wire_v3 import wire_schema
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_model_gateway.native_arguments import constrain_native_argument_keys

from tests.test_m3_governance_v19_input_capacity import TARGETS
from tests.test_m3_native_argument_decision_v3 import proposal
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair


def fixture(role: str = "source_cite") -> Any:
    f, approved = bound_fixture(role, version=27, case_id=f"{role}-S01")
    old, validator = f.m.composer, native_argument_decision_validator()
    f.m.validator = cast(Any, validator)
    f.m.composer = ModelMessageComposer(
        (CompiledModelOutput(validator.contract, validator.schema_bytes),),
        agent_capabilities=tuple(old._agent_contracts.values()),
        compact_schema_annotations=True,
        governance_profile="gridcrew.model.trusted-governance.v25",
    )
    f.rebind()
    return f, approved


def compose(f: Any, approved: Any, **kwargs: Any) -> bytes:
    return cast(
        bytes,
        f.m.composer.compose(
            f.m.request,
            f.m.release,
            f.m.prompt,
            f.m.sources,
            approved_case_input=approved,
            autonomy_policy=f.policy,
            **kwargs,
        ),
    )


def resolve(schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        node = schema["$defs"][node["$ref"].removeprefix("#/$defs/")]
    return node


@pytest.mark.parametrize("descriptor", TARGETS, ids=lambda t: t["target_key"])
@pytest.mark.parametrize("repaired", [False, True])
def test_new_context_uses_declared_argument_keys_and_preserves_nested_business_members(
    descriptor: dict[str, Any],
    repaired: bool,
) -> None:
    f, approved = fixture()
    raw = compose(f, approved)
    context = json.loads(json.loads(raw)[0]["content"])
    assert context["profile"] == "gridcrew.model.acceptance-context.v6"
    assert context["_gridcrew_output_mode"] == "protocol_native_v2"
    decoded = expand_native_argument_context(context)
    assert decoded["profile"] == "gridcrew.model.acceptance-context.v3"
    body = json.loads(
        _encode_text_chat_payload(
            f.m.request,
            ModelTargetDescriptor.model_validate(descriptor),
            repair(raw) if repaired else raw,
        )
    )
    schema = body["response_format"]["json_schema"]["schema"]
    step = resolve(schema, schema["properties"]["plan"]["items"])
    argument = resolve(schema, step["properties"]["args"]["items"])
    keys = resolve(schema, argument["properties"]["k"])["enum"]
    assert {"document", "start_line", "end_line"} <= set(keys)
    # Exact legacy wrapper observed in the failed real S01 response is excluded.
    assert "arguments_json" not in keys
    json_value = resolve(schema, argument["properties"]["j"])
    nested = next(node for node in json_value["anyOf"] if node.get("type") == "object")
    member = resolve(schema, nested["properties"]["m"]["items"])
    assert resolve(schema, member["properties"]["k"]) == {"type": "string"}
    # No model output is rewritten and no business key gets aliased or normalized.
    original = proposal({"document": {"arguments_json": {"tenant_id": "literal"}}})
    from gridcrew_contracts.acceptance_wire_v3 import encode_decision

    encoded = json.dumps(encode_decision(original)).encode()
    checked = native_argument_decision_validator().validate(encoded)
    assert json.loads(checked.value.plan[0].arguments_json) == {
        "document": {"arguments_json": {"tenant_id": "literal"}}
    }


def test_declared_parameter_named_arguments_json_remains_legal_without_mutating_catalog() -> None:
    schema = wire_schema()
    system = {
        "schema_node_encoding": {"keys": ["properties"]},
        "schema_fragments": {},
        "capabilities": [{"input_json_schema": ["0", {"arguments_json": True}]}],
    }
    before = copy.deepcopy((schema, system))
    result = constrain_native_argument_keys(schema, system)
    assert result["$defs"]["Ja"]["properties"]["k"]["enum"] == ["arguments_json"]
    assert result["$defs"]["Jm"]["properties"]["k"] == {"type": "string"}
    assert (schema, system) == before


def test_original_v3_provider_bodies_rebuild_byte_for_byte_under_explicit_v5(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Captured from a8614a3 before this change, with fixed software identities.
    goldens = [
        "3678160b8df95b0d20be3bcd4de884ddf81556727af615f53fe42181d18ffe68",
        "c136ac1be8bdf0fa192c353a33fba573ced5791e94e2e9d350c065419a5f61bd",
        "78e7f52478f63376d9d74b809246f8f8e88e307eb5a25a91967800a9a52d5c91",
        "b8b4b27be525e3d55af2b6d1b9067420c4cf015959769ab950558127baf7b2cb",
        "2d83106b3220e9e6d3b3ca2c16c48900f0c309aa7dd3216a6884fb0a4cc4d293",
        "f0476279c21f72fdff2e5e42553af72c013f900c9f69fb7fd4e50ca623e6d73d",
    ]
    fixed_identities(monkeypatch)
    target = ModelTargetDescriptor.model_validate(
        next(descriptor for descriptor in TARGETS if descriptor["target_key"].startswith("openai."))
    )
    hashes = []
    for role in ("file_verify", "source_cite", "delivery_review"):
        f, approved = fixture(role)
        raw = compose(f, approved, context_profile="gridcrew.model.acceptance-context.v5")
        for repaired in (False, True):
            wire = _encode_text_chat_payload(
                f.m.request,
                target,
                repair(raw) if repaired else raw,
                regular_service_tier=True,
            )
            hashes.append(hashlib.sha256(wire).hexdigest())
    assert hashes == goldens


@pytest.mark.parametrize("damage", ["downgrade_marker", "wrong_profile", "wrong_contract"])
def test_mixed_context_cannot_silently_disable_the_catalog_constraint(damage: str) -> None:
    f, approved = fixture()
    frames = json.loads(compose(f, approved))
    system = json.loads(frames[0]["content"])
    if damage == "downgrade_marker":
        system["_gridcrew_output_mode"] = "protocol_native_v1"
    elif damage == "wrong_profile":
        system["profile"] = "gridcrew.model.acceptance-context.v5"
    else:
        system["output_contract"]["schema_key"] = "gridcrew.agent.acceptance-decision.v2"
    with pytest.raises(ValueError):
        expand_native_argument_context(system)
