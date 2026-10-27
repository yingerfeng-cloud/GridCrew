"""Pure message/boundary consumption of separately accepted revision source authority."""

import hashlib
import json
from dataclasses import replace
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_input_rechecks import observe_input_boundary
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    AuthorizedEvaluationRevisionSources,
    approved_model_payloads,
    classify_model_input,
)
from gridcrew_application.task_input_revisions import (
    TaskModelInputRevision,
    TaskModelInputRevisions,
    task_agent_revision_digest,
)
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_inputs import HistoricalInputBoundary
from gridcrew_contracts.evaluation_requests import EvaluationRequestSourceBinding
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.task_agent import TaskAgentInputRequirement
from gridcrew_contracts.task_agent_input_values import (
    TaskAgentInputRequestSchema,
    TaskAgentInputValue,
    TaskAgentInputValues,
)
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.test_m3_prompt_v11_history_compatibility import v11_bound_fixture


def revised_fixture(
    fixture_key: str | None = None,
) -> tuple[DecisionFixture, ApprovedModelPayload, TaskModelInputRevisions]:
    fixture, approved = v11_bound_fixture()
    m = fixture.m
    payload = next(
        p
        for p in approved_model_payloads()
        if p.fixture is not None and (fixture_key is None or p.fixture.fixture_key == fixture_key)
    )
    assert payload.fixture is not None
    extra = PayloadReference(
        artifact_id=UUID(int=9901), artifact_version=1, checksum=payload.checksum
    )
    m.sources = (
        *m.sources,
        ArtifactDownload(
            "accepted-extra",
            payload.media_type,
            payload.checksum,
            len(payload.content),
            payload.content,
        ),
    )
    old = m.request
    schema = TaskAgentInputRequestSchema(
        scope=old.context.scope,
        task_id=old.context.owner_id,
        release=old.context.release,
        baseline_input_digest=old.context.input_digest,
        input_revision=1,
        requirements=(
            TaskAgentInputRequirement(
                step_key="inspect",
                capability=fixture.skill,
                parameter="artifact",
                input_schema_checksum="a" * 64,
                parameter_schema_checksum="b" * 64,
            ),
        ),
    )
    values = TaskAgentInputValues(
        fields=(
            TaskAgentInputValue(
                step_key="inspect", parameter="artifact", value_json=extra.model_dump_json()
            ),
        )
    )
    digest = task_agent_revision_digest(old.context.owner_id, 1, schema, values)
    inputs = ModelCallInputs.model_validate(
        {
            **old.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"}),
            "input_references": (*old.input_references, extra),
            "context": {
                **old.context.model_dump(),
                "input_revision": 2,
                "input_digest": digest,
                "logical_step": "accepted-input-plan-2",
            },
        }
    )
    m.request = ModelCallRequest(
        **inputs.model_dump(),
        call_key=model_call_key(inputs),
        request_hash=model_request_hash(inputs),
        budget_reservation_id=old.budget_reservation_id,
    )
    revisions = TaskModelInputRevisions(
        model_request_hash(m.request),
        payload_checksum(m.request.context.model_dump(mode="json")),
        (
            TaskModelInputRevision(
                UUID(int=9902),
                UUID(int=9903),
                1,
                digest,
                schema,
                values,
                submitted_by=UUID(int=9904),
            ),
        ),
        accepted_artifacts=(extra,),
    )
    authority = AuthorizedEvaluationRevisionSources(
        revisions.request_hash,
        revisions.context_checksum,
        payload_checksum(revisions.payload(m.request)),
        (EvaluationRequestSourceBinding(source=payload.fixture.reference(), artifact=extra),),
    )
    return fixture, replace(approved, revision_sources=authority), revisions


def compose(
    f: DecisionFixture, approved: ApprovedModelPayload, revisions: TaskModelInputRevisions
) -> bytes:
    return f.m.composer.compose(
        f.m.request,
        f.m.release,
        f.m.prompt,
        f.m.sources,
        context_profile="gridcrew.model.acceptance-context.v4",
        revisions=revisions,
        approved_case_input=approved,
    )


def boundary(
    f: DecisionFixture, approved: ApprovedModelPayload, messages: bytes
) -> HistoricalInputBoundary:
    assert approved.case_id is not None
    return observe_input_boundary(
        f.m.request,
        messages,
        approved.case_id,
        estimated_contexts_enabled=True,
        approved_case_input=approved,
    )


def test_accepted_artifact_is_transient_and_original_request_bytes_remain_exact() -> None:
    f, approved, revisions = revised_fixture()
    original = replace(approved, revision_sources=None)
    assert classify_model_input(f.m.sources[0], approved_case_input=approved) == approved
    assert approved.content == original.content
    assert hashlib.sha256(approved.content).hexdigest() == approved.checksum
    raw = compose(f, approved, revisions)
    user = json.loads(json.loads(raw)[1]["content"])
    assert user["input_revisions"] == revisions.payload(f.m.request)
    assert "accepted_artifacts" not in json.dumps(user["input_revisions"])
    assert "revision_sources" not in json.dumps(user)
    initial = json.loads(approved.content)
    assert user["task_request"]["goal"] == initial["goal"]
    assert approved.source_bindings == original.source_bindings
    assert approved.revision_sources is not None
    extra = approved.revision_sources.source_bindings[0]
    assert user["sources"][-1]["artifact"] == extra.artifact.model_dump(mode="json")
    assert user["sources"][-1]["document"]["document_key"] == extra.source.fixture_key
    assert user["sources"][-1]["requested_locators"] == []
    assert user["sources"][-1]["raw_content_exported"] is False
    assert "content_utf8" not in user["sources"][-1]
    assert not boundary(f, approved, raw).violations


@pytest.mark.parametrize("damage", ["missing", "request", "context", "revision", "accepted_refs"])
def test_missing_or_other_call_revision_authority_cannot_extend_sources(damage: str) -> None:
    f, approved, revisions = revised_fixture()
    authority = approved.revision_sources
    assert authority is not None
    if damage == "missing":
        approved = replace(approved, revision_sources=None)
    elif damage == "accepted_refs":
        revisions = replace(revisions, accepted_artifacts=())
    else:
        approved = replace(
            approved,
            revision_sources=replace(
                authority,
                request_hash="f" * 64 if damage == "request" else authority.request_hash,
                context_checksum="f" * 64 if damage == "context" else authority.context_checksum,
                revisions_checksum="f" * 64
                if damage == "revision"
                else authority.revisions_checksum,
            ),
        )
    with pytest.raises(InvalidMutation):
        compose(f, approved, revisions)


@pytest.mark.parametrize(
    "damage", ["missing_prefix", "changed_prefix", "wrong_artifact", "extra_locator"]
)
def test_independent_boundary_rejects_wrong_revision_view_or_full_artifact_identity(
    damage: str,
) -> None:
    f, approved, revisions = revised_fixture()
    frames = json.loads(compose(f, approved, revisions))
    user = json.loads(frames[1]["content"])
    if damage == "missing_prefix":
        user.pop("input_revisions")
    elif damage == "changed_prefix":
        user["input_revisions"]["revisions"][0]["input_digest"] = "f" * 64
    elif damage == "wrong_artifact":
        user["sources"][-1]["artifact"]["artifact_id"] = str(UUID(int=9905))
    else:
        user["sources"][-1]["requested_locators"] = ["$sha256"]
    frames[1]["content"] = json.dumps(user)
    assert boundary(f, approved, json.dumps(frames).encode()).violations


def test_same_bytes_still_project_the_independently_bound_logical_document() -> None:
    pairs: dict[str, list[str]] = {}
    for payload in approved_model_payloads():
        if payload.fixture is not None:
            pairs.setdefault(payload.checksum, []).append(payload.fixture.fixture_key)
    pair = next(values[:2] for values in pairs.values() if len(values) > 1)
    projected = []
    for key in pair:
        f, approved, revisions = revised_fixture(key)
        raw = compose(f, approved, revisions)
        projected.append(
            json.loads(json.loads(raw)[1]["content"])["sources"][-1]["document"]["document_key"]
        )
        assert not boundary(f, approved, raw).violations
    assert projected == pair and pair[0] != pair[1]


def test_revised_authority_cannot_overwrite_initial_source_or_admit_unknown_corpus() -> None:
    f, approved, revisions = revised_fixture()
    proof = approved.revision_sources
    assert proof is not None and approved.source_bindings
    initial = approved.source_bindings[0]
    changed = replace(approved, revision_sources=replace(proof, source_bindings=(initial,)))
    with pytest.raises(InvalidMutation, match="initial"):
        compose(f, changed, revisions)
    binding = proof.source_bindings[0]
    changed = replace(
        approved,
        revision_sources=replace(
            proof,
            source_bindings=(
                binding.model_copy(
                    update={
                        "source": binding.source.model_copy(
                            update={"fixture_key": "unknown.source"}
                        )
                    }
                ),
            ),
        ),
    )
    with pytest.raises(InvalidMutation, match="corpus"):
        compose(f, changed, revisions)
