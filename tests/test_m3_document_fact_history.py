"""Actual historical content reader; SQL/History/result envelopes are explicit software ports."""

import json

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.model_input_exports import approved_model_payloads
from gridcrew_contracts.document_facts import DOCUMENT_FACT_SKILL_BINDING, DocumentFactsOutput

from tests.fixtures.m3_document_facts import install_fact_graph
from tests.fixtures.m3_evaluation_contents import EvaluationContentFixture


async def fixture(monkeypatch: pytest.MonkeyPatch) -> EvaluationContentFixture:
    install_fact_graph(monkeypatch, ("$record_count", "records.0.name"))
    payloads = approved_model_payloads()
    source = next(
        p
        for p in payloads
        if p.fixture and (p.fixture.fixture_key, p.fixture.version) == ("file.records", 1)
    )
    goal = next(p for p in payloads if p.case_id == "file_verify-N04")
    monkeypatch.setattr(
        "tests.fixtures.m3_model_messages.approved_model_payloads",
        lambda: (source, goal, *[p for p in payloads if p not in (source, goal)]),
    )
    return await EvaluationContentFixture.create(monkeypatch, document=True)


async def test_historical_fact_skill_is_independently_rebuilt_from_original_tool_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await fixture(monkeypatch)
    assert isinstance(x.f.out.expected, DocumentFactsOutput)
    assert [f.value_json for f in x.f.out.expected.facts] == ["2", '"甲"']
    source = await x.collect()
    assert len(source.contents) == 2 and all(v.verification == "verified" for v in source.contents)
    assert source.assessment == "not_scored"
    assert all(v.service_journal_verification == "not_verified" for v in source.contents)
    assert (
        '"甲"' not in source.model_dump_json() and "content_base64" not in source.model_dump_json()
    )


@pytest.mark.parametrize("value", ["999", '"伪造姓名"'])
async def test_historical_fact_output_cannot_be_forged_by_coherent_rehashing(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    x = await fixture(monkeypatch)
    body = json.loads(x.f.out.outputs[x.f.out.result.output_artifact_id][2].content)
    body["facts"][0]["value_json"] = value
    x.rewrite(x.f.out.result, body)
    with pytest.raises(InvalidMutation, match="Skill content"):
        await x.collect()


async def test_historical_fact_content_requires_current_skill_read_permission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await fixture(monkeypatch)
    x.f.denied.add("skill:read")
    with pytest.raises(AuthorizationDenied):
        await x.collect()


async def test_absent_fact_implementation_remains_unrecheckable_without_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    x = await fixture(monkeypatch)
    x.reader._contracts = tuple(
        c for c in x.reader._contracts if c.binding.binding_id != DOCUMENT_FACT_SKILL_BINDING
    )
    result = await x.collect()
    assert any(
        v.result_id == x.f.out.result.id and v.verification == "not_recheckable"
        for v in result.contents
    )
    assert result.assessment == "not_scored"
