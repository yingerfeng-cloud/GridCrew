"""Versioned context size and complete schema constraints, without model/provider I/O."""

import json

import pytest
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.model_schema_context import schema_context
from gridcrew_model_gateway.input_estimates import estimate_chat_input

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_model_sending import prepared_exchange


def test_schema_compaction_preserves_constraints_named_title_properties_and_literal_data() -> None:
    schema = {
        "title": "Presentation label",
        "type": "object",
        "required": ["title"],
        "properties": {
            "title": {"title": "Name", "type": "string", "maxLength": 12},
            "object": {"type": "object", "default": {"title": "literal data"}},
        },
        "$defs": {"title": {"title": "Reference label", "type": "integer", "minimum": 1}},
        "additionalProperties": False,
        "examples": [{"title": "literal example"}],
    }
    before = json.dumps(schema)
    result = schema_context(schema)
    assert result == {
        "type": "object",
        "required": ["title"],
        "properties": {
            "title": {"type": "string", "maxLength": 12},
            "object": {"type": "object", "default": {"title": "literal data"}},
        },
        "$defs": {"title": {"type": "integer", "minimum": 1}},
        "additionalProperties": False,
        "examples": [{"title": "literal example"}],
    }
    assert json.dumps(schema) == before


@pytest.mark.parametrize("semantic", [False, True])
def test_real_complete_decision_context_fits_original_cap_with_the_same_business_inputs(
    semantic: bool,
) -> None:
    f = DecisionFixture(semantic_v2=semantic)
    m, output = f.m, f.m.validator
    composer = ModelMessageComposer(
        (CompiledModelOutput(output.contract, output.schema_bytes),),
        agent_capabilities=f.contracts,
        compact_schema_annotations=True,
    )
    old = m.compose()
    new = composer.compose(m.request, m.release, m.prompt, m.sources)
    old_messages, new_messages = json.loads(old), json.loads(new)
    old_system, new_system = (
        json.loads(old_messages[0]["content"]),
        json.loads(new_messages[0]["content"]),
    )
    assert new_messages[1] == old_messages[1]
    assert old_system["profile"] == "gridcrew.model.acceptance-context.v1"
    assert new_system["profile"] == "gridcrew.model.acceptance-context.v2"
    assert new_system["output_json_schema"] == schema_context(json.loads(output.schema_bytes))
    for key in old_system.keys() - {"profile", "output_json_schema", "capabilities"}:
        assert new_system[key] == old_system[key]
    for old_capability, new_capability in zip(
        old_system["capabilities"], new_system["capabilities"], strict=True
    ):
        for key in old_capability:
            assert new_capability[key] == (
                schema_context(old_capability[key])
                if key in {"input_json_schema", "output_json_schema"}
                else old_capability[key]
            )
    assert m.compose() == old
    target = prepared_exchange()[0].target
    assert (
        estimate_chat_input(m.request, target, new).estimated_input_tokens
        <= m.request.max_input_tokens
    )
    assert len(new) < len(old)
