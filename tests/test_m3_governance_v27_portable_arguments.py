"""Equivalent provider regex spelling; no response repair or business relaxation."""

import json
import re
from typing import Any, cast

import pytest
from gridcrew_application.model_messages import TrustedGovernanceProfile
from gridcrew_contracts.json_values import JsonShapeError, decode_json
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_model_gateway.native_arguments import (
    JSON_ARGUMENT_LEXEMES,
    PORTABLE_JSON_ARGUMENT_LEXEMES,
)

from tests.test_m3_governance_v19_input_capacity import TARGETS
from tests.test_m3_governance_v25_wire_metadata import expand
from tests.test_m3_governance_v26_argument_syntax import expanded
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair


@pytest.mark.parametrize(
    "value",
    [
        {},
        {"record": 'quotes " and \\ and\nnewline'},
        {"nested": [None, True, -1.23e12, {"text": "中文\x00\x1f"}]},
        {"locator": ["records.0.value", "record_count"]},
    ],
)
@pytest.mark.parametrize("escaped", [True, False])
def test_portable_pattern_preserves_valid_json_values(value: Any, escaped: bool) -> None:
    raw = " \n" + json.dumps(value, ensure_ascii=escaped, allow_nan=False) + "\t"
    assert re.fullmatch(JSON_ARGUMENT_LEXEMES, raw)
    assert re.fullmatch(PORTABLE_JSON_ARGUMENT_LEXEMES, raw)
    assert decode_json(raw) == value


@pytest.mark.parametrize(
    "raw",
    [
        '{"locators":["records.0.value",""record_count"]}',
        '{"text":"bad\\q"}',
        '{"text":unquoted}',
        '{"text":"literal\nnewline"}',
        "[]",
    ],
)
def test_portable_pattern_still_excludes_known_bad_lexemes(raw: str) -> None:
    assert re.fullmatch(JSON_ARGUMENT_LEXEMES, raw) is None
    assert re.fullmatch(PORTABLE_JSON_ARGUMENT_LEXEMES, raw) is None


def test_lexer_still_does_not_replace_the_server_json_parser() -> None:
    raw = '{"a":1 "b":2}'
    assert re.fullmatch(PORTABLE_JSON_ARGUMENT_LEXEMES, raw)
    with pytest.raises(JsonShapeError):
        decode_json(raw)


@pytest.mark.parametrize("role", ["source_cite", "file_verify", "delivery_review"])
@pytest.mark.parametrize("descriptor", TARGETS, ids=lambda target: target["target_key"])
@pytest.mark.parametrize("repaired", [False, True])
def test_only_provider_pattern_spelling_changes(
    role: str, descriptor: dict[str, Any], repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=27, case_id=f"{role}-N07")
    m = fixture.m

    def encode(version: int) -> dict[str, Any]:
        messages = m.composer.compose(
            m.request,
            m.release,
            m.prompt,
            m.sources,
            approved_case_input=approved,
            autonomy_policy=fixture.policy,
            governance_profile=cast(
                TrustedGovernanceProfile, f"gridcrew.model.trusted-governance.v{version}"
            ),
        )
        return cast(
            dict[str, Any],
            json.loads(
                _encode_text_chat_payload(
                    m.request,
                    ModelTargetDescriptor.model_validate(descriptor),
                    repair(messages) if repaired else messages,
                    regular_service_tier=True,
                )
            ),
        )

    before, after = encode(26), encode(27)
    left, right = expand(before["messages"]), expand(after["messages"])
    a, b = json.loads(left[0]["content"]), json.loads(right[0]["content"])
    a["governance"]["profile"] = "gridcrew.model.trusted-governance.v27"
    assert a == b and left[1:] == right[1:]
    before_format, after_format = before["response_format"], after["response_format"]
    if descriptor["target_key"].startswith("openai."):
        old, new = (v["json_schema"]["schema"] for v in (before_format, after_format))
        old_expanded, new_expanded = expanded(old), expanded(new)
        old_argument = old_expanded["properties"]["plan"]["items"]["properties"]["arguments_json"]
        new_argument = new_expanded["properties"]["plan"]["items"]["properties"]["arguments_json"]
        assert old_argument.pop("pattern") == JSON_ARGUMENT_LEXEMES
        assert new_argument.pop("pattern") == PORTABLE_JSON_ARGUMENT_LEXEMES
        assert old_expanded == new_expanded
    else:
        assert before_format == after_format
