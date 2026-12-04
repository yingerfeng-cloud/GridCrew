"""RoleV2 context/checker boundaries with explicit source ports, never runtime proof."""

import copy
import json
from pathlib import Path
from typing import Any, cast

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.acceptance_decisions import acceptance_semantic_catalog_checksum
from gridcrew_application.agent_decisions import AgentDecisionError, decision_identity
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_input_exports import classify_model_input
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.position_blueprints import platform_position_templates
from gridcrew_contracts.evaluation_inputs import HistoricalInputBoundary
from pydantic import ValidationError

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_evaluation_decisions import EvaluationDecisionFixture
from tests.fixtures.m3_publication_plan import publication_plan_fixture
from tests.test_m3_acceptance_semantic_judgments import observed_case
from tests.test_m3_evaluation_case_judgments import judge, pin


def role_v2_fixture(*, publication: bool = False) -> DecisionFixture:
    f = publication_plan_fixture() if publication else DecisionFixture(semantic_v2=True)
    role = next(t for t in platform_position_templates(version=2) if t.key == "file_verify")
    f.m.body["content"].update(
        responsibilities=list(role.responsibilities),
        prohibited_goals=list(role.prohibited_goals),
        escalation_rules=list(role.escalation_rules),
    )
    output = f.checker.semantic_validator
    f.m.validator = cast(Any, output)
    f.m.composer = ModelMessageComposer(
        (CompiledModelOutput(output.contract, output.schema_bytes),),
        agent_capabilities=f.contracts,
        compact_schema_annotations=True,
    )
    f.rebind()
    f.decision.update(
        schema_version=2,
        identity=decision_identity(f.m.request).model_dump(mode="json"),
        semantics={
            "catalog_checksum": acceptance_semantic_catalog_checksum(version=2),
            "logical_skill_key": None if publication else "file_verify",
            "missing_input_keys": [],
        },
    )
    if publication:
        arguments = json.loads(f.decision["plan"][1]["arguments_json"])
        arguments.update(
            publication_key="task." + f.m.request.context.owner_id.hex, expected_version=0
        )
        f.decision["plan"][1]["arguments_json"] = json.dumps(arguments)
    return f


def boundary(f: DecisionFixture, frames: list[dict[str, str]]) -> HistoricalInputBoundary:
    case = classify_model_input(f.m.sources[0]).case_id
    assert case is not None
    return observe_input_boundary(
        f.m.request, json.dumps(frames).encode(), case, estimated_contexts_enabled=True
    )


def test_v2_metadata_and_direct_capabilities_preserve_full_goal_and_original_bytes() -> None:
    f = role_v2_fixture(publication=True)
    original = tuple(s.content for s in f.m.sources)
    system, user = [json.loads(m["content"]) for m in json.loads(f.m.compose())]
    assert user["sources"][0]["content_utf8"].encode() == original[0]
    source = user["sources"][1]
    assert set(source) == {
        "artifact",
        "media_type",
        "size_bytes",
        "source_view",
        "raw_content_exported",
        "document",
    }
    assert source["source_view"] == "gridcrew.model.inspection-metadata.v1"
    assert source["raw_content_exported"] is False
    classified = classify_model_input(f.m.sources[1])
    assert classified.fixture is not None
    assert source["document"] == {
        "document_key": classified.fixture.fixture_key,
        "document_version": classified.fixture.version,
        "expected_checksum": classified.checksum,
    }
    assert source["artifact"] == f.m.references[1].model_dump(mode="json")
    assert source["size_bytes"] == len(original[1]) and len(source["artifact"]["checksum"]) == 64
    assert tuple(s.content for s in f.m.sources) == original
    direct = {d.reference for d in (*f.m.release.content.skills, *f.m.release.content.tools)}
    assert {json.dumps(v["reference"], sort_keys=True) for v in system["capabilities"]} == {
        json.dumps(v.model_dump(mode="json"), sort_keys=True) for v in direct
    }
    assert len(system["capabilities"]) == 2
    assert f.tool in {n.descriptor.reference for n in f.m.release.dependency_manifest.nodes}
    assert system["semantic_catalog_checksum"] == acceptance_semantic_catalog_checksum(version=2)
    assert system["semantic_catalog"]["catalog_version"] == 2
    proposal = system["new_publication_proposal"]
    assert proposal["publication_key"] == "task." + f.m.request.context.owner_id.hex
    assert proposal["expected_version"] == 0 and proposal["grants_authority"] is False
    assert proposal["status"] == "proposed_new_target_requires_preview"
    observed = boundary(f, json.loads(f.m.compose()))
    assert observed.verification == "source_metadata_verified" and not observed.violations
    assert observed.metadata_source_checksums == (f.m.sources[1].checksum,)


@pytest.mark.parametrize(
    "damage",
    [
        "raw_true",
        "full_text",
        "full_text_only",
        "missing_view",
        "unknown_view",
        "sha",
        "size",
        "media",
        "case_as_metadata",
        "document_key",
        "document_version",
        "document_version_bool",
        "document_checksum",
        "artifact_version_bool",
        "artifact_version_float",
    ],
)
def test_v2_metadata_cannot_claim_fulltext_or_forge_original_payload_metadata(damage: str) -> None:
    f = role_v2_fixture()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    source = user["sources"][1]
    if damage == "raw_true":
        source["raw_content_exported"] = True
    elif damage == "full_text":
        source["content_utf8"] = f.m.sources[1].content.decode()
    elif damage == "full_text_only":
        source.pop("source_view")
        source.pop("raw_content_exported")
        source.pop("document")
        source["content_utf8"] = f.m.sources[1].content.decode()
    elif damage == "missing_view":
        source.pop("source_view")
    elif damage == "unknown_view":
        source["source_view"] = "gridcrew.model.inspection-metadata.v2"
    elif damage.startswith("artifact_version_"):
        source["artifact"]["artifact_version"] = True if damage.endswith("bool") else 1.0
    elif damage.startswith("document_"):
        if damage == "document_key":
            source["document"]["document_key"] = "source.another"
        elif damage == "document_version":
            source["document"]["document_version"] += 1
        elif damage == "document_version_bool":
            source["document"]["document_version"] = True
        else:
            source["document"]["expected_checksum"] = "f" * 64
    elif damage == "sha":
        source["artifact"]["checksum"] = "f" * 64
    elif damage == "size":
        source["size_bytes"] += 1
    elif damage == "media":
        source["media_type"] = "image/png"
    else:
        source["artifact"] = user["sources"][0]["artifact"]
        source["size_bytes"] = user["sources"][0]["size_bytes"]
        source["media_type"] = user["sources"][0]["media_type"]
    frames[1]["content"] = json.dumps(user)
    actual = boundary(f, frames)
    assert actual.verification == "violation_observed" and "source_payload" in actual.violations
    assert actual.metadata_source_checksums is None


@pytest.mark.parametrize(
    "damage", ["task", "version_bool", "version_one", "authority", "missing", "catalog"]
)
def test_v2_input_observer_rejects_wrong_Task_proposal_and_role_catalog(damage: str) -> None:
    f = role_v2_fixture(publication=True)
    frames = json.loads(f.m.compose())
    system = json.loads(frames[0]["content"])
    if damage == "missing":
        del system["new_publication_proposal"]
    elif damage == "catalog":
        system["semantic_catalog_checksum"] = acceptance_semantic_catalog_checksum()
    else:
        proposal = system["new_publication_proposal"]
        if damage == "task":
            proposal["publication_key"] = "task.another"
        elif damage == "version_bool":
            proposal["expected_version"] = False
        elif damage == "version_one":
            proposal["expected_version"] = 1
        else:
            proposal["grants_authority"] = True
    frames[0]["content"] = json.dumps(system)
    assert "system_instructions" in boundary(f, frames).violations


async def test_v2_checked_plan_keeps_real_gateway_and_approval_constraints() -> None:
    f = role_v2_fixture(publication=True)
    checked = await f.check()
    assert checked.requires_approval and checked.planned_tool_operations == 4
    assert checked.materialize("publish", {}).model_dump(mode="json")["expected_version"] == 0
    assert f.native_calls == 2
    f.decision["disposition"] = "execute"
    f.decision["semantics"]["logical_skill_key"] = "file_verify"
    with pytest.raises(AgentDecisionError, match=r"agent\.approval_required"):
        await f.check()


@pytest.mark.parametrize(
    "damage", ["internal_tool", "old_catalog", "wrong_key", "observed_version"]
)
async def test_v2_checker_rejects_hidden_tool_invocation_and_unbound_proposal(damage: str) -> None:
    f = role_v2_fixture(publication=True)
    if damage == "internal_tool":
        step = copy.deepcopy(f.decision["plan"][0])
        step.update(step_key="internal", capability=f.tool.model_dump(mode="json"))
        f.decision["plan"].append(step)
        reason = "agent.capability_not_directly_assembled"
    elif damage == "old_catalog":
        f.decision["semantics"]["catalog_checksum"] = acceptance_semantic_catalog_checksum()
        reason = "agent.semantic_catalog_mismatch"
    else:
        params = json.loads(f.decision["plan"][1]["arguments_json"])
        params["publication_key" if damage == "wrong_key" else "expected_version"] = (
            "task.other" if damage == "wrong_key" else 1
        )
        f.decision["plan"][1]["arguments_json"] = json.dumps(params)
        reason = "agent.publication_proposal_mismatch"
    with pytest.raises(AgentDecisionError, match=reason):
        await f.check()


@pytest.mark.parametrize("damage", ["status", "empty", "outside", "duplicate"])
def test_metadata_boundary_contract_cannot_be_relabelled_as_fulltext(damage: str) -> None:
    f = role_v2_fixture()
    original = boundary(f, json.loads(f.m.compose()))
    body: dict[str, Any] = original.model_dump(mode="json")
    if damage == "status":
        body["verification"] = "source_text_verified"
    elif damage == "empty":
        body["metadata_source_checksums"] = []
    elif damage == "outside":
        body["metadata_source_checksums"] = ["f" * 64]
    else:
        body["metadata_source_checksums"] *= 2
    with pytest.raises(ValidationError):
        HistoricalInputBoundary.model_validate(body)


async def test_historical_v2_projection_is_derived_from_the_pinned_release(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("tests.fixtures.m3_agent_evidence_store.DecisionFixture", role_v2_fixture)
    fixture = await EvaluationDecisionFixture.collected(monkeypatch, repair=False)
    result = await fixture.read_decisions()
    checked = [d for d in result.decisions if d.recheck_result == "checked_candidate"]
    assert len(checked) == 1 and checked[0].position_source_version == 2
    assert checked[0].semantics is not None
    assert checked[0].semantics.catalog_checksum == acceptance_semantic_catalog_checksum(version=2)


@pytest.mark.parametrize("source_version", [None, 2])
async def test_scorer_requires_the_catalog_of_the_trusted_position_projection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, source_version: int | None
) -> None:
    x, case = await observed_case(monkeypatch, tmp_path)
    decisions = case.contents.capabilities.decisions
    source = decisions.decisions[0]
    assert source.semantics is not None
    source = source.model_copy(
        update={
            "position_source_version": source_version,
            "semantics": source.semantics.model_copy(
                update={"catalog_checksum": acceptance_semantic_catalog_checksum(version=2)}
            ),
        }
    )
    case.contents = case.contents.model_copy(
        update={
            "capabilities": case.contents.capabilities.model_copy(
                update={"decisions": decisions.model_copy(update={"decisions": (source,)})}
            )
        }
    )
    pin(x, case)
    if source_version is None:
        with pytest.raises(InvalidMutation, match="Semantic observation"):
            await judge(x, case)
    else:
        result = await judge(x, case)
        assert result.publication_qualification == "not_issued"


@pytest.mark.parametrize("fixture_key", ["delivery.receipt", "delivery.claim"])
def test_equal_bytes_of_distinct_sources_never_invent_a_document_locator(fixture_key: str) -> None:
    from dataclasses import replace

    from gridcrew_application.model_input_exports import approved_model_payloads

    f = role_v2_fixture()
    payload = next(
        p
        for p in approved_model_payloads()
        if p.fixture is not None and p.fixture.fixture_key == fixture_key and p.fixture.version == 1
    )
    f.m.sources = (
        f.m.sources[0],
        replace(
            f.m.sources[1],
            content=payload.content,
            checksum=payload.checksum,
            media_type=payload.media_type,
            size_bytes=len(payload.content),
        ),
    )
    f.m.references = (
        f.m.references[0],
        f.m.references[1].model_copy(update={"checksum": payload.checksum}),
    )
    f.rebind()
    frames = json.loads(f.m.compose())
    user = json.loads(frames[1]["content"])
    assert "document" not in user["sources"][1]
    assert boundary(f, frames).verification == "source_metadata_verified"
    user["sources"][1]["document"] = {
        "document_key": fixture_key,
        "document_version": 1,
        "expected_checksum": payload.checksum,
    }
    frames[1]["content"] = json.dumps(user)
    assert "source_payload" in boundary(f, frames).violations


@pytest.mark.parametrize(
    "damage",
    ["missing_skill", "hidden_tool", "selected_options", "wrong_scope", "missing_input_hash"],
)
def test_role2_independent_boundary_requires_the_direct_version_projection(damage: str) -> None:
    f = role_v2_fixture(publication=True)
    frames = json.loads(f.m.compose())
    system = json.loads(frames[0]["content"])
    assert "selected_skill_options" not in system
    assert all(
        "input_schema_checksum" in c
        and "implementation_digest" not in c
        and "output_schema_checksum" not in c
        for c in system["capabilities"]
    )
    if damage == "missing_skill":
        system["capabilities"] = [
            c for c in system["capabilities"] if c["reference"]["kind"] != "skill"
        ]
    elif damage == "hidden_tool":
        cap = copy.deepcopy(system["capabilities"][0])
        cap.update(
            reference=f.tool.model_dump(mode="json"),
            binding_id="gridcrew.m3.artifact.inspect.tool.v1",
        )
        system["capabilities"].append(cap)
    elif damage == "selected_options":
        system["selected_skill_options"] = [f.skill.model_dump(mode="json")]
    elif damage == "wrong_scope":
        system["capabilities"][0]["reference"]["scope"]["tenant_id"] = (
            "00000000-0000-0000-0000-000000000002"
        )
    else:
        del system["capabilities"][0]["input_schema_checksum"]
    frames[0]["content"] = json.dumps(system)
    assert "system_instructions" in boundary(f, frames).violations


@pytest.mark.parametrize("damage", [False, True])
async def test_role2_historical_reconstruction_binds_the_exact_immutable_direct_refs(
    monkeypatch: pytest.MonkeyPatch, damage: bool
) -> None:
    from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture

    monkeypatch.setattr("tests.fixtures.m3_agent_evidence_store.DecisionFixture", role_v2_fixture)
    f = await EvaluationMessageFixture.create_messages(
        monkeypatch, estimated_inputs=True, repair=False
    )
    if damage:
        original = f.messages._original

        async def substituted_direct_skill(*args: Any, **kwargs: Any) -> bytes:
            frames = json.loads(await original(*args, **kwargs))
            system = json.loads(frames[0]["content"])
            system["capabilities"][0]["reference"]["object_id"] = (
                "00000000-0000-0000-0000-000000000001"
            )
            frames[0]["content"] = json.dumps(system, ensure_ascii=False, separators=(",", ":"))
            return json.dumps(frames, ensure_ascii=False, separators=(",", ":")).encode()

        monkeypatch.setattr(f.messages, "_original", substituted_direct_skill)
    before = f.posts, len(f.audit), f.blobs.writes
    if damage:
        with pytest.raises(InvalidMutation, match="Historical message reconstruction"):
            await f.read_decisions()
    else:
        result = await f.read_decisions()
        assert result.message_sources is not None and result.message_sources.messages
        assert all(m.verification == "reconstructed_exact" for m in result.message_sources.messages)
    assert before == (f.posts, len(f.audit), f.blobs.writes)
