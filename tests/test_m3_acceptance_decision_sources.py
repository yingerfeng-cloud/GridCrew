"""Actual Gateway/graph/publication/history algorithms with explicit transport/SQL/blob ports."""

import json
from functools import partial

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_application.acceptance_decisions import acceptance_semantic_catalog_checksum

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_evaluation_decisions import EvaluationDecisionFixture


def missing_decision() -> DecisionFixture:
    d = DecisionFixture(semantic_v2=True)
    args = json.loads(d.decision["plan"][0]["arguments_json"])
    args.pop("artifact")
    d.decision["plan"][0]["arguments_json"] = json.dumps(args)
    d.decision["disposition"] = "request_input"
    binding = d.records[d.skill.object_id].definition.binding
    d.decision["missing_inputs"] = [
        {
            "step_key": "verify",
            "parameter": "artifact",
            "input_schema_checksum": binding.input_schema_checksum,
            "reason": "需要固定文件引用。",
        }
    ]
    d.decision["semantics"].update(
        logical_skill_key=None, missing_input_keys=["artifact_reference"]
    )
    return d


@pytest.mark.parametrize("repair", [False, True])
async def test_original_v2_response_and_parsed_evidence_supply_observed_semantics(
    monkeypatch: pytest.MonkeyPatch, repair: bool
) -> None:
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_evidence_store.DecisionFixture",
        partial(DecisionFixture, semantic_v2=True),
    )
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=repair)
    before = f.posts, len(f.evidence), len(f.audit), f.producer_fixture.native_checks
    result = await f.read_decisions()
    good = [d for d in result.decisions if d.recheck_result == "checked_candidate"]
    assert len(good) == 1 and good[0].agrees_with_recorded
    assert good[0].semantics is not None
    assert good[0].semantics.catalog_checksum == acceptance_semantic_catalog_checksum()
    assert good[0].semantics.logical_skill_key == "file_verify"
    assert not good[0].semantics.missing_input_keys
    assert good[0].input_requirements == ()
    assert (f.posts, len(f.evidence), len(f.audit), f.producer_fixture.native_checks) == before
    assert result.assessment == "not_scored"
    assert (
        "candidate_b64" not in result.model_dump_json()
        and "rationale" not in result.model_dump_json()
    )
    assert all(
        d.semantics is None for d in result.decisions if d.recheck_result != "checked_candidate"
    )


async def test_legacy_history_does_not_acquire_inferred_semantics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=False)
    result = await f.read_decisions()
    assert all(d.semantics is None for d in result.decisions)
    assert '"semantics"' not in result.model_dump_json()
    assert '"input_requirements"' not in result.model_dump_json()


async def test_original_omitted_parameter_produces_independently_recomputed_schema_requirement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tests.fixtures.m3_agent_evidence_store.DecisionFixture", missing_decision)
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=False)
    source = await f.read_decisions()
    row = source.decisions[0]
    assert row.semantics is not None and row.semantics.missing_input_keys == ("artifact_reference",)
    assert row.input_requirements is not None and len(row.input_requirements) == 1
    assert row.input_requirements[0].parameter == "artifact"
    assert (
        row.input_requirements[0].input_schema_checksum
        == f.producer_fixture.d.records[
            f.producer_fixture.d.skill.object_id
        ].definition.binding.input_schema_checksum
    )
    assert row.input_requirements[0].parameter_schema_checksum
    assert source.assessment == "not_scored"


@pytest.mark.parametrize(
    "action", ["task:read", "execution:read", "employee_release:read", "evidence:read"]
)
async def test_new_semantics_still_require_current_source_read_permissions(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    monkeypatch.setattr(
        "tests.fixtures.m3_agent_evidence_store.DecisionFixture",
        partial(DecisionFixture, semantic_v2=True),
    )
    f = await EvaluationDecisionFixture.collected(monkeypatch, repair=False)
    before = f.posts
    f.denied.add(action)
    with pytest.raises(AuthorizationDenied):
        await f.read_decisions()
    assert f.posts == before
