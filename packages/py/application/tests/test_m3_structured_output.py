"""String-response software tests; no model was contacted or decision executed."""

import hashlib
import json
from typing import Annotated, Literal

import pytest
from gridcrew_application.gateways import StructuredOutputError, StructuredOutputValidator
from gridcrew_contracts.assembly import FrozenContract
from pydantic import ConfigDict, Field


class SampleDecision(FrozenContract):
    disposition: Literal["execute", "refuse", "request_input"]
    count: Annotated[int, Field(strict=True, ge=0)]
    explanation: Annotated[str, Field(max_length=100)]


def validator(**limits: int) -> StructuredOutputValidator[SampleDecision]:
    return StructuredOutputValidator(SampleDecision, schema_key="test.decision", **limits)


def test_typed_result_preserves_original_bytes_and_schema_identity() -> None:
    raw = '{"disposition":"execute", "count":2,"explanation":"合成样本"}'
    result = validator().validate(raw)
    assert result.value.count == 2
    assert result.response_checksum == hashlib.sha256(raw.encode()).hexdigest()
    assert result.contract == validator().contract
    assert result.contract.schema_version == 1


@pytest.mark.parametrize(
    "raw,reason",
    [
        ('{"disposition":"execute","count":1,"count":2,"explanation":"x"}', "duplicate_key"),
        ('{"disposition":"execute","count":NaN,"explanation":"x"}', "nonfinite_number"),
        ('{"disposition":"execute","count":1e999,"explanation":"x"}', "nonfinite_number"),
        ("[]", "object_required"),
        ("```json\n{}\n```", "invalid_json"),
        ('{"disposition":"execute","count":1,"explanation":"\\ud800"}', "invalid_unicode"),
        ('{"\\ud800":1}', "invalid_unicode"),
        ('{"disposition":"execute","count":true,"explanation":"x"}', "schema_validation"),
        ('{"disposition":"execute","count":"1","explanation":"x"}', "schema_validation"),
        ('{"disposition":"approve","count":1,"explanation":"x"}', "schema_validation"),
        (
            '{"disposition":"execute","count":1,"explanation":"x","authorized":true}',
            "schema_validation",
        ),
    ],
)
def test_invalid_response_is_rejected(raw: str, reason: str) -> None:
    with pytest.raises(StructuredOutputError) as caught:
        validator().validate(raw)
    assert caught.value.reason_code == reason


def test_size_depth_node_and_utf8_limits() -> None:
    with pytest.raises(StructuredOutputError, match="byte_limit"):
        validator(max_bytes=5).validate('{"x":1}')
    with pytest.raises(StructuredOutputError, match="depth_limit"):
        validator(max_depth=2).validate('{"x":[[[0]]]}')
    with pytest.raises(StructuredOutputError, match="node_limit"):
        validator(max_nodes=2).validate('{"x":[0,1]}')
    with pytest.raises(StructuredOutputError, match="invalid_json"):
        validator().validate(b"\xff")


def test_failure_does_not_echo_provider_content() -> None:
    private_text = "synthetic-private-response"
    raw = json.dumps({"count": private_text})
    with pytest.raises(StructuredOutputError) as caught:
        validator().validate(raw)
    assert private_text not in str(caught.value)
    assert caught.value.__suppress_context__ is True


def test_contract_version_and_field_changes_change_schema_identity() -> None:
    class RevisedDecision(SampleDecision):
        source: str

    first = validator().contract
    revised = StructuredOutputValidator(RevisedDecision, schema_key="test.decision").contract
    versioned = StructuredOutputValidator(
        SampleDecision, schema_key="test.decision", schema_version=2
    ).contract
    assert first.checksum != revised.checksum
    assert first != versioned


def test_validator_rejects_contracts_that_silently_drop_extra_fields() -> None:
    class UnsafeDecision(SampleDecision):
        model_config = ConfigDict(extra="ignore", frozen=True)

    with pytest.raises(ValueError, match="reject extra fields"):
        StructuredOutputValidator(UnsafeDecision, schema_key="test.unsafe")
