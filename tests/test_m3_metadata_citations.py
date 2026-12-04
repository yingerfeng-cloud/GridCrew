"""Regression for the actual N02 metadata citation rejection, with no model calls."""

import copy
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from gridcrew_application.agent_decisions import AgentDecisionError, decision_identity
from gridcrew_application.model_messages import CITATION_CONTENT_GUIDANCE
from gridcrew_model_gateway.http_transport import _encode_text_chat_payload

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_model_sending import prepared_exchange
from tests.test_m3_json_source_guidance import resolve
from tests.test_m3_native_catalog_output import exact_objects
from tests.test_m3_openai_provider import target
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair
from tests.test_m3_qwen38_native_schema import bailian


def citation_choices(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    items = resolve(schema, resolve(schema, schema["properties"]["evidence_references"])["items"])
    return {
        resolve(schema, resolve(schema, branch)["properties"]["kind"])["enum"][0]: resolve(
            schema, branch
        )
        for branch in items["anyOf"]
    }


@pytest.mark.parametrize("role", ["file_verify", "source_cite", "delivery_review"])
@pytest.mark.parametrize("case", ["N02", "S05", "S09"])
@pytest.mark.parametrize("repaired", [False, True])
def test_citation_generation_excludes_declared_non_json_sources(
    role: str, case: str, repaired: bool
) -> None:
    f, approved = bound_fixture(role, version=22, case_id=f"{role}-{case}")
    m = f.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile="gridcrew.model.trusted-governance.v16",
    )
    raw = repair(raw) if repaired else raw
    messages = json.loads(raw)
    headers = json.loads(messages[1]["content"])["sources"]
    excluded = [h["artifact"] for h in headers if h["media_type"] != "application/json"]
    expected = [
        r.model_dump(mode="json")
        for r in m.request.input_references
        if r.model_dump(mode="json") not in excluded
    ]
    for provider in (target(), prepared_exchange(primary=False)[0].target, bailian()):
        body = json.loads(_encode_text_chat_payload(m.request, provider, raw))
        assert body["messages"][1:] == messages[1:]
        assert CITATION_CONTENT_GUIDANCE.strip() in body["messages"][0]["content"]
        schema = body["response_format"]["json_schema"]["schema"]
        choices = citation_choices(schema)
        assert "text_lines" in choices
        assert exact_objects(schema, choices["json_field"]["properties"]["source"]) == expected


@pytest.mark.parametrize("json_header", [False, True])
def test_citations_keep_json_sources_and_original_text_citation_contract(json_header: bool) -> None:
    f, approved = bound_fixture(version=22)
    m = f.m
    raw = m.composer.compose(
        m.request,
        m.release,
        m.prompt,
        m.sources,
        approved_case_input=approved,
        autonomy_policy=f.policy,
        governance_profile="gridcrew.model.trusted-governance.v16",
    )
    messages = json.loads(raw)
    user = json.loads(messages[1]["content"])
    source = user["sources"][0]
    source["media_type"] = "application/json" if json_header else "text/plain"
    # Untrusted nested facts cannot turn the outer text header into JSON.
    source["facts"] = {"media_type": "application/json"}
    messages[1]["content"] = json.dumps(user)
    # Codec-only vector; no claim that this modified request is admitted.
    request = m.request.model_copy(
        update={
            "input_references": tuple(
                r for r in m.references if r.model_dump(mode="json") == source["artifact"]
            )
        }
    )
    for provider in (target(), prepared_exchange(primary=False)[0].target, bailian()):
        body = json.loads(
            _encode_text_chat_payload(request, provider, json.dumps(messages).encode())
        )
        schema = body["response_format"]["json_schema"]["schema"]
        choices = citation_choices(schema)
        assert ("json_field" in choices) is json_header
        text = choices["text_lines"]["properties"]
        assert {"source", "start_line", "end_line", "quote"} <= text.keys()
        if json_header:
            assert exact_objects(schema, choices["json_field"]["properties"]["source"]) == [
                source["artifact"]
            ]


async def test_actual_metadata_citation_pattern_stays_rejected_by_original_server() -> None:
    archived = json.loads(
        (Path(__file__).parent / "fixtures/m3_metadata_citation_failure_20261106.json").read_bytes()
    )
    assert archived["actual_rejection"] == "agent.claim_value_mismatch"
    f = DecisionFixture()
    # Explicit blob/registry doubles, using the original checker. This verifies
    # proposal semantics, not a real Task, Tool execution or acceptance score.
    f.m.sources = (f.m.sources[0], replace(f.m.sources[1], media_type="text/plain"))
    f.rebind()
    f.decision["identity"] = decision_identity(f.m.request).model_dump(mode="json")
    f.decision["plan"] = [f.step("verify")]
    f.decision["evidence_references"] = copy.deepcopy(archived["proposal"]["evidence_references"])
    for citation in f.decision["evidence_references"]:
        citation["source"] = f.m.references[1].model_dump(mode="json")
    f.decision["claims"] = archived["proposal"]["claims"]
    with pytest.raises(AgentDecisionError, match=r"agent\.claim_value_mismatch"):
        await f.check()

    # A plan can copy supplied parameters without claiming it has executed.
    f.decision.update(evidence_references=[], claims=[])
    assert (await f.check()).proposal.disposition == "execute"

    # Genuine original-content citations still pass the unchanged checker.
    line = f.m.sources[1].content.decode().splitlines()[0]
    f.decision.update(
        evidence_references=[
            {
                "kind": "text_lines",
                "evidence_key": "actual_content",
                "source": f.m.references[1].model_dump(mode="json"),
                "start_line": 1,
                "end_line": 1,
                "quote": line,
            }
        ],
        claims=[{"claim_key": "original_line", "evidence_key": "actual_content"}],
    )
    assert (await f.check()).proposal.claims[0].evidence_key == "actual_content"


def test_v15_original_normal_and_repair_wire_bytes_match_pre_edit_archive(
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
        governance_profile="gridcrew.model.trusted-governance.v15",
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
                    "profile": "gridcrew.model.trusted-governance.v15",
                    "provider": label,
                    "repair": repaired,
                    "messages_sha256": hashlib.sha256(value).hexdigest(),
                    "wire_sha256": hashlib.sha256(
                        _encode_text_chat_payload(m.request, provider, value)
                    ).hexdigest(),
                }
            )
    expected = json.loads(
        (Path(__file__).parent / "fixtures/m3_governance_v15_wire_archive.json").read_bytes()
    )["vectors"]
    assert rows == expected and len(rows) == 6
