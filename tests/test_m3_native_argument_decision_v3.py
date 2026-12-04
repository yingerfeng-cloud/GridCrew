"""Native argument decoding, real checker boundaries and immutable legacy formats.

Registry/native/provider I/O in these tests uses explicit software doubles.
"""

import copy
import hashlib
import json
from typing import Any, cast

import httpx
import pytest
from gridcrew_application.acceptance_decisions import native_argument_decision_validator
from gridcrew_application.agent_decisions import (
    AgentDecisionError,
    decision_identity,
    installed_decision_validator,
)
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.gateways import StructuredOutputError
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV3
from gridcrew_contracts.acceptance_wire_v3 import NOTE, encode_decision
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_targets import ModelTargetDescriptor
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload
from gridcrew_worker_tool.factory import task_control_activities
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncEngine

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_cognitive_invocation import SoftwareBody
from tests.fixtures.m3_model_repairs import RepairFixture
from tests.test_m3_governance_v19_input_capacity import TARGETS
from tests.test_m3_governance_v25_wire_metadata import expand
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_prompt_v15_history_compatibility import history_fixture
from tests.test_m3_prompt_v15_history_compatibility import (
    test_current_and_historical_observation_prompt_rebuild_is_read_only as check_history,
)


def proposal(arguments: dict[str, Any]) -> AcceptanceAgentDecisionV3:
    f = DecisionFixture(semantic_v2=True)
    f.decision["schema_version"] = 3
    f.decision["plan"][0]["arguments_json"] = json.dumps(arguments, ensure_ascii=False)
    return AcceptanceAgentDecisionV3.model_validate_json(json.dumps(f.decision), strict=True)


@pytest.mark.parametrize("profile,version", [("core", 2), ("m3", 3)])
def test_formal_task_factory_selects_explicit_contract_without_model_or_database_io(
    profile: str,
    version: int,
) -> None:
    settings = generated_settings().model_copy(update={"runtime_profile": profile})
    activities = task_control_activities(settings, cast(AsyncEngine, None))
    assert activities._agent_preparer is not None
    assert activities._agent_preparer._output_contract.schema_version == version


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"locators": ["records.0.value", "record_count"]},
        {"text": '中文 " \\ \n\x00', "list": [True, None, -0.25e10]},
        {"@v": {"schema_version": 9, "m": [{"k": "literal", "j": {"@t": 1}}]}},
        {"arguments_json": {"args": {"tenant_id": "literal"}}},
    ],
)
def test_original_values_types_and_candidate_checksum_survive_explicit_codec(
    arguments: dict[str, Any],
) -> None:
    original = proposal(arguments)
    wire = json.dumps(encode_decision(original), ensure_ascii=False, indent=2).encode()
    validator = native_argument_decision_validator()
    result = validator.validate(wire)
    assert decode_json(result.value.plan[0].arguments_json) == arguments
    before, after = original.model_dump(mode="json"), result.value.model_dump(mode="json")
    before["plan"][0]["arguments_json"] = after["plan"][0]["arguments_json"]
    assert before == after
    assert result.response_checksum == hashlib.sha256(wire).hexdigest()
    assert result.contract == validator.contract
    assert hashlib.sha256(validator.schema_bytes).hexdigest() == validator.contract.checksum


@pytest.mark.parametrize(
    "damage",
    [
        "duplicate_member",
        "extra_member_field",
        "missing_value",
        "bare_object",
        "wrapper_extra",
        "canonical_root",
        "mixed_root",
        "canonical_scope",
        "mixed_scope",
        "legacy_arguments",
        "missing_arguments",
        "string_arguments",
        "wrong_version",
        "bool_version",
        "oversize_argument",
        "deep_argument",
    ],
)
def test_ambiguous_mixed_missing_and_over_limit_forms_fail_without_echo(damage: str) -> None:
    value = encode_decision(proposal({"text": "private-source"}))
    step = value["plan"][0]
    if damage == "duplicate_member":
        step["args"].append(copy.deepcopy(step["args"][0]))
    elif damage == "extra_member_field":
        step["args"][0]["unexpected"] = True
    elif damage == "missing_value":
        del step["args"][0]["j"]
    elif damage == "bare_object":
        step["args"][0]["j"] = {"text": "private-source"}
    elif damage == "wrapper_extra":
        step["args"][0]["j"] = {"m": [], "extra": True}
    elif damage in {"canonical_root", "mixed_root"}:
        value["schema_version"] = value["@v"]
        if damage == "canonical_root":
            del value["@v"]
    elif damage in {"canonical_scope", "mixed_scope"}:
        scope = step["capability"]["scope"]
        scope["tenant_id"] = scope["@t"]
        if damage == "canonical_scope":
            del scope["@t"]
    elif damage == "legacy_arguments":
        step["arguments_json"] = "{}"
        del step["args"]
    elif damage == "missing_arguments":
        del step["args"]
    elif damage == "string_arguments":
        step["args"] = "{}"
    elif damage == "wrong_version":
        value["@v"] = 2
    elif damage == "bool_version":
        value["@v"] = True
    elif damage == "oversize_argument":
        step["args"][0]["j"] = "private-source" * 1500
    elif damage == "deep_argument":
        nested: Any = "private-source"
        for _ in range(17):
            nested = [nested]
        step["args"][0]["j"] = nested
    with pytest.raises(StructuredOutputError) as error:
        native_argument_decision_validator().validate(json.dumps(value))
    assert "private-source" not in str(error.value)


@pytest.mark.parametrize("invalid", [b'{"@v":3,"@v":3}', b'{"@v":NaN}', b'{"@v":3e999}'])
def test_raw_duplicate_and_nonfinite_tokens_are_rejected(invalid: bytes) -> None:
    with pytest.raises(StructuredOutputError):
        native_argument_decision_validator().validate(invalid)


async def test_current_and_historical_checker_keep_execution_and_source_checks() -> None:
    f = DecisionFixture(semantic_v2=True)
    validator = native_argument_decision_validator()
    f.m.validator = cast(Any, validator)
    f.rebind()
    f.decision.update(
        schema_version=3, identity=decision_identity(f.m.request).model_dump(mode="json")
    )
    logical = AcceptanceAgentDecisionV3.model_validate_json(json.dumps(f.decision), strict=True)
    response = json.dumps(encode_decision(logical)).encode()
    current = await f.checker.check(
        subject=f.subject,
        binding=f.binding,
        request=f.m.request,
        release=f.m.release,
        response=response,
    )
    historical = await f.checker.recheck_for_evaluation(
        subject=f.subject, request=f.m.request, release=f.m.release, response=response
    )
    assert current.proposal == historical.proposal
    assert (
        current.response_checksum
        == historical.response_checksum
        == hashlib.sha256(response).hexdigest()
    )
    assert current.planned_tool_operations > 0 and f.native_calls > 0
    value = json.loads(response)
    value["identity"]["input_digest"] = "f" * 64
    with pytest.raises(AgentDecisionError, match="context_mismatch"):
        await f.checker.check(
            subject=f.subject,
            binding=f.binding,
            request=f.m.request,
            release=f.m.release,
            response=json.dumps(value).encode(),
        )
    with pytest.raises(AgentDecisionError, match="context_mismatch"):
        installed_decision_validator(validator.contract.model_copy(update={"checksum": "f" * 64}))


@pytest.mark.parametrize("role", ["source_cite", "file_verify", "delivery_review"])
@pytest.mark.parametrize("descriptor", TARGETS, ids=lambda target: target["target_key"])
@pytest.mark.parametrize("repaired", [False, True])
def test_native_provider_schema_and_independent_input_boundary(
    role: str,
    descriptor: dict[str, Any],
    repaired: bool,
) -> None:
    f, approved = bound_fixture(role, version=27, case_id=f"{role}-N07")
    old = f.m.composer
    validator = native_argument_decision_validator()
    f.m.validator = cast(Any, validator)
    f.m.composer = ModelMessageComposer(
        (CompiledModelOutput(validator.contract, validator.schema_bytes),),
        agent_capabilities=tuple(old._agent_contracts.values()),
        compact_schema_annotations=True,
        governance_profile="gridcrew.model.trusted-governance.v25",
    )
    f.rebind()
    messages = f.m.composer.compose(
        f.m.request,
        f.m.release,
        f.m.prompt,
        f.m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
    )
    raw = repair(messages) if repaired else messages
    assert approved.case_id is not None
    boundary = observe_input_boundary(
        f.m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not boundary.violations
    target = ModelTargetDescriptor.model_validate(descriptor)
    body = json.loads(
        _encode_text_chat_payload(f.m.request, target, raw, regular_service_tier=True)
    )
    schema = body["response_format"]["json_schema"]["schema"]
    assert "@v" in schema["properties"] and "schema_version" not in schema["properties"]
    serialized = json.dumps(schema)
    assert '"args"' in serialized and '"arguments_json"' not in serialized
    assert '"Jv"' not in serialized  # Factored names, not removed recursive validation.
    assert '"anyOf"' in serialized and '"additionalProperties": false' in serialized
    restored = expand(body["messages"])
    assert json.loads(restored[0]["content"])["wire_args"] == NOTE
    # Source/goal text remains exactly the original composed business input.
    assert json.loads(restored[1]["content"]) == json.loads(json.loads(raw)[1]["content"])


@pytest.mark.parametrize("repaired", [False, True])
async def test_gateway_capture_repair_and_independent_history_keep_original_wire(
    monkeypatch: pytest.MonkeyPatch,
    repaired: bool,
) -> None:
    constructor = ModelMessageComposer.__init__

    def initialize(self: ModelMessageComposer, outputs: Any, **kwargs: Any) -> None:
        if any(v.reference.schema_version == 3 for v in outputs):
            kwargs.setdefault("governance_profile", "gridcrew.model.trusted-governance.v25")
        constructor(self, outputs, **kwargs)

    monkeypatch.setattr(ModelMessageComposer, "__init__", initialize)

    def configured(*, version: int) -> Any:
        fixture, approved = history_fixture(version=version)
        old = fixture.m.composer
        validator = native_argument_decision_validator()
        fixture.m.validator = cast(Any, validator)
        fixture.m.composer = ModelMessageComposer(
            (
                *[CompiledModelOutput(ref, raw.encode()) for ref, raw in old._schemas.items()],
                CompiledModelOutput(validator.contract, validator.schema_bytes),
            ),
            agent_capabilities=tuple(old._agent_contracts.values()),
            compact_schema_annotations=True,
        )
        fixture.rebind()
        fixture.decision.update(
            schema_version=3,
            identity=decision_identity(fixture.m.request).model_dump(mode="json"),
        )
        return fixture, approved

    monkeypatch.setattr(
        "tests.test_m3_prompt_v15_history_compatibility.history_fixture", configured
    )
    original_reply = RepairFixture.reply

    async def provider(self: RepairFixture, request: httpx.Request) -> httpx.Response:
        response = await original_reply(self, request)
        body = json.loads(await response.aread())
        content = body["choices"][0]["message"]["content"]
        try:
            logical = AcceptanceAgentDecisionV3.model_validate_json(content, strict=True)
        except ValidationError:
            pass  # Preserve the intentionally invalid first software response.
        else:
            body["choices"][0]["message"]["content"] = json.dumps(encode_decision(logical))
        await response.aclose()
        encoded = json.dumps(body).encode()
        return httpx.Response(
            200,
            stream=SoftwareBody(encoded),
            headers={"content-type": "application/json", "content-length": str(len(encoded))},
        )

    monkeypatch.setattr(RepairFixture, "reply", provider)
    await check_history(monkeypatch, repaired, 27)
