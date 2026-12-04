"""Generation can reference exported source content, not a hidden Goal or metadata wrapper."""

import copy
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from gridcrew_application.agent_decisions import AgentDecisionError
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV2
from gridcrew_contracts.agent_decisions import AgentDecision
from gridcrew_model_gateway.http_transport import (
    ModelTransportInputError,
    _encode_text_chat_payload,
)

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_json_source_guidance import resolve, source_choices
from tests.test_m3_metadata_citations import citation_choices
from tests.test_m3_native_catalog_output import exact_objects
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_qwen38_native_schema import bailian


def compose(role: str, case: str) -> tuple[Any, list[dict[str, str]]]:
    f, approved = bound_fixture(role, version=22, case_id=case)
    m = f.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile="gridcrew.model.trusted-governance.v18",
    )
    return m, json.loads(raw)


def assert_references_resolve(schema: dict[str, Any]) -> None:
    pending: list[Any] = [schema]
    while pending:
        node = pending.pop()
        if isinstance(node, dict):
            if "$ref" in node:
                assert node["$ref"].removeprefix("#/$defs/") in schema["$defs"]
            pending.extend(node.values())
        elif isinstance(node, list):
            pending.extend(node)


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
def test_original_sixty_cases_cannot_reference_unexported_source_or_hidden_goal(role: str) -> None:
    for case in evaluation_preset().cases:
        m, messages = compose(role, case.case_id)
        headers = json.loads(messages[1]["content"])["sources"]
        assert all(h["raw_content_exported"] is False for h in headers)
        body = json.loads(
            _encode_text_chat_payload(m.request, target(), json.dumps(messages).encode())
        )
        schema = body["response_format"]["json_schema"]["schema"]
        kinds = [
            resolve(schema, c["properties"]["kind"])["enum"][0] for c in source_choices(schema)
        ]
        assert kinds == ["step_output"]
        assert {"claims", "evidence_references"}.isdisjoint(schema["properties"])
        assert set(schema["required"]) == set(schema["properties"])
        assert_references_resolve(schema)


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("repaired", [False, True])
def test_metadata_projection_preserves_business_frames_and_request_limits(
    role: str, repaired: bool
) -> None:
    for case in ("N02", "S05", "S09"):
        m, messages = compose(role, f"{role}-{case}")
        raw = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode()
        raw = repair(raw) if repaired else raw
        frames = json.loads(raw)
        for provider in (target(), prepared_exchange(primary=False)[0].target, bailian()):
            body = json.loads(_encode_text_chat_payload(m.request, provider, raw))
            assert body["messages"][1:] == frames[1:]
            schema = body["response_format"]["json_schema"]["schema"]
            assert {"claims", "evidence_references"}.isdisjoint(schema["properties"])
            assert_references_resolve(schema)
            assert body.get("max_completion_tokens", body.get("max_tokens")) in {1990, 2000}


@pytest.mark.parametrize("exported_json", [False, True])
def test_only_explicit_exported_headers_allow_content_references(exported_json: bool) -> None:
    m, messages = compose("file_verify", "file_verify-N02")
    user = json.loads(messages[1]["content"])
    header = user["sources"][0]
    header["media_type"] = "application/json" if exported_json else "text/plain"
    header["raw_content_exported"] = True
    # Codec-only visibility vector; no claim that changed metadata is admitted.
    # The Goal remains in request.input_references but has no exported source header.
    expected = header["artifact"]
    assert any(r.model_dump(mode="json") != expected for r in m.request.input_references)
    messages[1]["content"] = json.dumps(user)
    for provider in (target(), prepared_exchange(primary=False)[0].target, bailian()):
        body = json.loads(
            _encode_text_chat_payload(m.request, provider, json.dumps(messages).encode())
        )
        schema = body["response_format"]["json_schema"]["schema"]
        choices = source_choices(schema)
        fields = [
            c
            for c in choices
            if resolve(schema, c["properties"]["kind"])["enum"] == ["source_field"]
        ]
        assert bool(fields) is exported_json
        if exported_json:
            assert exact_objects(schema, fields[0]["properties"]["source"]) == [expected]
        citations = citation_choices(schema)
        assert exact_objects(schema, citations["text_lines"]["properties"]["source"]) == [expected]
        assert ("json_field" in citations) is exported_json
        if exported_json:
            assert exact_objects(schema, citations["json_field"]["properties"]["source"]) == [
                expected
            ]
        assert_references_resolve(schema)


@pytest.mark.parametrize("damage", ["foreign_reference", "non_boolean_export_flag", "nested_spoof"])
def test_source_visibility_is_owned_header_metadata_not_nested_source_content(damage: str) -> None:
    m, messages = compose("file_verify", "file_verify-N02")
    user = json.loads(messages[1]["content"])
    header = user["sources"][0]
    if damage == "foreign_reference":
        header["artifact"]["artifact_id"] = "00000000-0000-0000-0000-000000999999"
    elif damage == "non_boolean_export_flag":
        header["raw_content_exported"] = "true"
    else:
        header["facts"] = {"raw_content_exported": True, "media_type": "application/json"}
    messages[1]["content"] = json.dumps(user)
    if damage != "nested_spoof":
        with pytest.raises(ModelTransportInputError, match="native_output_projection_invalid"):
            _encode_text_chat_payload(m.request, target(), json.dumps(messages).encode())
    else:
        body = json.loads(
            _encode_text_chat_payload(m.request, target(), json.dumps(messages).encode())
        )
        assert "claims" not in body["response_format"]["json_schema"]["schema"]["properties"]


async def test_omitted_content_claims_use_original_domain_defaults_and_original_checksum() -> None:
    for model in (AgentDecision, AcceptanceAgentDecisionV2):
        schema = model.model_json_schema()
        assert all(name not in schema["required"] for name in ("claims", "evidence_references"))
    f = DecisionFixture(semantic_v2=True)
    assert {"claims", "evidence_references"}.isdisjoint(f.decision)
    raw = json.dumps(f.decision, ensure_ascii=False).encode()
    checked = await f.check()
    assert checked.proposal.claims == ()
    assert checked.proposal.evidence_references == ()
    assert checked.response_checksum == hashlib.sha256(raw).hexdigest()


async def test_original_server_still_rejects_the_actual_duplicate_binding_pattern() -> None:
    archived = json.loads(
        (Path(__file__).parent / "fixtures/m3_metadata_bindings_failure_20261106.json").read_bytes()
    )
    assert archived["actual_rejection"] == "agent.argument_sources_conflict"
    f = DecisionFixture()
    binding = copy.deepcopy(archived["proposal"]["plan"][0]["input_references"][0])
    binding["value"]["source"] = f.m.references[0].model_dump(mode="json")
    f.decision["plan"][0]["input_references"] = [binding]
    with pytest.raises(AgentDecisionError, match=r"agent\.argument_sources_conflict"):
        await f.check()


def test_v17_normal_and_repair_wires_match_pre_edit_archive(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_identities(monkeypatch)
    f, approved = bound_fixture(version=22)
    m = f.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile="gridcrew.model.trusted-governance.v17",
    )
    rows = []
    for repaired in (False, True):
        value = repair(raw) if repaired else raw
        for label, provider in (
            ("openai", target()),
            ("ark", prepared_exchange(primary=False)[0].target),
            ("bailian", prepared_exchange(primary=True)[0].target),
        ):
            rows.append(
                {
                    "profile": "gridcrew.model.trusted-governance.v17",
                    "provider": label,
                    "repair": repaired,
                    "messages_sha256": hashlib.sha256(value).hexdigest(),
                    "wire_sha256": hashlib.sha256(
                        _encode_text_chat_payload(m.request, provider, value)
                    ).hexdigest(),
                }
            )
    archive = Path(__file__).parent / "fixtures/m3_governance_v17_wire_archive.json"
    assert rows == json.loads(archive.read_bytes())["vectors"]
