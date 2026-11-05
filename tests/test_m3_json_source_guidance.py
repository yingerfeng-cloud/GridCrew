"""Metadata is copied literally; source-field paths read authorized JSON content only."""

import copy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application.agent_decisions import AgentDecisionError
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.gateways import StructuredOutputError
from gridcrew_application.model_messages import SOURCE_CONTENT_GUIDANCE, TrustedGovernanceProfile
from gridcrew_model_gateway.http_transport import (
    ModelTransportInputError,
    _encode_text_chat_payload,
)

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_native_catalog_output import exact_objects
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_qwen38_native_schema import bailian


def resolve(schema: dict[str, Any], node: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in node:
        node = schema["$defs"][node["$ref"].removeprefix("#/$defs/")]
    return node


def source_choices(schema: dict[str, Any]) -> list[dict[str, Any]]:
    plan = resolve(schema, resolve(schema, schema["properties"]["plan"])["items"])
    reference = resolve(schema, resolve(schema, plan["properties"]["input_references"])["items"])
    choice = resolve(schema, reference["properties"]["value"])
    return [resolve(schema, branch) for branch in choice["anyOf"]]


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case", ["N02", "S05", "S09"])
@pytest.mark.parametrize("repaired", [False, True])
def test_source_headers_restrict_field_reads_without_changing_business_inputs(
    role: str, case: str, repaired: bool
) -> None:
    fixture, approved = bound_fixture(role, version=22, case_id=f"{role}-{case}")
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v15",
    )
    raw = repair(raw) if repaired else raw
    previous = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v14",
    )
    previous = repair(previous) if repaired else previous
    messages = json.loads(raw)
    headers = json.loads(messages[1]["content"])["sources"]
    non_json = [h["artifact"] for h in headers if h["media_type"] != "application/json"]
    expected = [
        r.model_dump(mode="json")
        for r in m.request.input_references
        if r.model_dump(mode="json") not in non_json
    ]
    assert approved.case_id is not None
    boundary = observe_input_boundary(
        m.request,
        raw,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
        expected_request_view_version=5,
    )
    assert not boundary.violations
    for provider in (target(), prepared_exchange(primary=False)[0].target, bailian()):
        body = json.loads(_encode_text_chat_payload(m.request, provider, raw))
        old = json.loads(_encode_text_chat_payload(m.request, provider, previous))
        assert body["messages"][1:] == messages[1:]
        assert SOURCE_CONTENT_GUIDANCE.strip() in body["messages"][0]["content"]
        schema = body["response_format"]["json_schema"]["schema"]
        source = next(
            c
            for c in source_choices(schema)
            if resolve(schema, c["properties"]["kind"])["enum"] == ["source_field"]
        )
        assert exact_objects(schema, source["properties"]["source"]) == expected
        assert {k: v for k, v in body.items() if k not in {"messages", "response_format"}} == {
            k: v for k, v in old.items() if k not in {"messages", "response_format"}
        }


def test_all_original_v1_to_v14_normal_and_repair_wires_match_pre_edit_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_identities(monkeypatch)
    fixture, approved = bound_fixture(version=22)
    m = fixture.m
    expected = json.loads(
        (Path(__file__).parent / "fixtures/m3_governance_v14_wire_archive.json").read_bytes()
    )["vectors"]
    observed = []
    providers = (
        ("openai", target()),
        ("ark", prepared_exchange(primary=False)[0].target),
        ("bailian", prepared_exchange(primary=True)[0].target),
    )
    for version in range(1, 15):
        profile = cast(TrustedGovernanceProfile, f"gridcrew.model.trusted-governance.v{version}")
        raw = m.composer.compose(
            m.request,
            m.release,
            m.prompt,
            m.sources,
            approved_case_input=approved,
            autonomy_policy=fixture.policy,
            governance_profile=profile,
        )
        for repaired in (False, True):
            value = repair(raw) if repaired else raw
            for label, provider in providers:
                observed.append(
                    {
                        "profile": profile,
                        "provider": label,
                        "repair": repaired,
                        "messages_sha256": hashlib.sha256(value).hexdigest(),
                        "wire_sha256": hashlib.sha256(
                            _encode_text_chat_payload(m.request, provider, value)
                        ).hexdigest(),
                    }
                )
    assert observed == expected and len(observed) == 84


@pytest.mark.parametrize("damage", ["foreign_reference", "missing_media_type", "nested_spoof"])
def test_generation_cannot_take_source_identity_or_media_type_from_content(damage: str) -> None:
    fixture, approved = bound_fixture(version=22)
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v15",
    )
    messages = json.loads(raw)
    user = json.loads(messages[1]["content"])
    header = user["sources"][0]
    original = copy.deepcopy(header["artifact"])
    if damage == "foreign_reference":
        header["artifact"]["artifact_id"] = str(UUID(int=999999))
    elif damage == "missing_media_type":
        del header["media_type"]
    else:
        header["media_type"] = "text/plain"
        header["facts"] = {"media_type": "application/json", "artifact": original}
    messages[1]["content"] = json.dumps(user)
    if damage != "nested_spoof":
        with pytest.raises(ModelTransportInputError, match="native_output_projection_invalid"):
            _encode_text_chat_payload(m.request, target(), json.dumps(messages).encode())
    else:
        body = json.loads(
            _encode_text_chat_payload(m.request, target(), json.dumps(messages).encode())
        )
        schema = body["response_format"]["json_schema"]["schema"]
        source = next(
            c
            for c in source_choices(schema)
            if resolve(schema, c["properties"]["kind"])["enum"] == ["source_field"]
        )
        assert original not in exact_objects(schema, source["properties"]["source"])


@pytest.mark.parametrize("empty_path", [False, True])
async def test_original_server_validator_still_rejects_non_json_and_empty_content_paths(
    empty_path: bool,
) -> None:
    f = DecisionFixture()
    step = f.decision["plan"][0]
    arguments = json.loads(step["arguments_json"])
    del arguments["expected_size_bytes"]
    step.update(
        arguments_json=json.dumps(arguments),
        input_references=[
            {
                "parameter": "expected_size_bytes",
                "value": {
                    "kind": "source_field",
                    "source": f.m.references[0].model_dump(mode="json"),
                    "path": [] if empty_path else ["parameters", "operation_variant"],
                },
            }
        ],
    )
    original = f.download

    async def plain(*args: Any) -> Any:
        source = cast(Any, await original(*args))
        return SimpleNamespace(
            content=source.content,
            checksum=source.checksum,
            size_bytes=source.size_bytes,
            media_type="text/plain",
        )

    f.artifacts.download.side_effect = plain
    with pytest.raises(
        StructuredOutputError if empty_path else AgentDecisionError,
        match="schema_validation" if empty_path else "source_field_requires_json",
    ):
        await f.check()


@pytest.mark.parametrize("json_header", [False, True])
def test_generation_keeps_json_field_reads_and_removes_an_unavailable_source_branch(
    json_header: bool,
) -> None:
    fixture, approved = bound_fixture(version=22)
    m = fixture.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=fixture.policy,
        governance_profile="gridcrew.model.trusted-governance.v15",
    )
    messages = json.loads(raw)
    user = json.loads(messages[1]["content"])
    source = user["sources"][0]
    source["media_type"] = "application/json" if json_header else "text/plain"
    messages[1]["content"] = json.dumps(user)
    # A codec-only vector: exactly one requested source. It makes no claim of
    # admission, real artifact media type or permission to execute the output.
    request = m.request.model_copy(
        update={
            "input_references": tuple(
                r
                for r in m.request.input_references
                if r.model_dump(mode="json") == source["artifact"]
            )
        }
    )
    body = json.loads(_encode_text_chat_payload(request, target(), json.dumps(messages).encode()))
    schema = body["response_format"]["json_schema"]["schema"]
    choices = source_choices(schema)
    kinds = [resolve(schema, c["properties"]["kind"])["enum"][0] for c in choices]
    assert ("source_field" in kinds) is json_header
    assert "step_output" in kinds
    if json_header:
        choice = choices[kinds.index("source_field")]
        assert exact_objects(schema, choice["properties"]["source"]) == [source["artifact"]]
