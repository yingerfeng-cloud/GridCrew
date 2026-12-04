"""Complete synthetic message construction, including the equal-byte work product."""

import json
from dataclasses import replace
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_input_exports import ApprovedModelPayload, classify_model_input
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_runs import EvaluationRuntimeBindingPin
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture
from tests.test_m3_delivery_review_wire_compaction import review_fixture
from tests.test_m3_native_argument_keys import compose


def message_input(
    case_id: str, pin: EvaluationRuntimeBindingPin | None
) -> tuple[Any, ApprovedModelPayload]:
    assets = EvaluationRunFixture()
    dataset = assets.dataset.snapshot.model_copy(
        update={"schema_version": 2, "request_manifest": synthetic_request_manifest(version=3)}
    )
    case = next(c for c in evaluation_preset().cases if c.case_id == case_id)
    approved = case_input_for_dataset(
        dataset, payload_checksum(dataset.model_dump(mode="json")), case, runtime_bindings=pin
    )
    f, _ = review_fixture()
    goal = PayloadReference(
        artifact_id=f.m.references[0].artifact_id, artifact_version=1, checksum=approved.checksum
    )
    f.m.references = (goal, *(b.artifact for b in approved.source_bindings))
    f.m.sources = (
        ArtifactDownload(
            "case.json",
            "application/json",
            approved.checksum,
            len(approved.content),
            approved.content,
        ),
        *(assets.blobs[b.artifact.artifact_id] for b in approved.source_bindings),
    )
    f.rebind()
    return f, approved


@pytest.mark.parametrize("case_id", ["delivery_review-N02", "delivery_review-N05"])
def test_fixed_profile_reaches_full_message_recheck_with_distinct_claim_identity(
    case_id: str,
) -> None:
    old_f, old = message_input(case_id, runtime_binding_pin())
    f, current = message_input(case_id, runtime_binding_pin(version=2))
    assert current.runtime_bindings == runtime_binding_pin(version=2)
    assert current.content == old.content
    assert classify_model_input(f.m.sources[0], approved_case_input=current) == current
    user = json.loads(json.loads(compose(f, current))[1]["content"])
    old_user = json.loads(json.loads(compose(old_f, old))[1]["content"])
    assert user["task_request"] == old_user["task_request"]
    assert [s.get("facts", s)["document"]["document_key"] for s in user["sources"]] == [
        "delivery.receipt",
        "source.alpha",
        "delivery.claim",
    ]
    receipt, _, claim = user["sources"]
    assert receipt["artifact"]["artifact_id"] != claim["artifact"]["artifact_id"]
    assert receipt["artifact"]["checksum"] == claim["artifact"]["checksum"]


@pytest.mark.parametrize("damage", ["omit_claim", "omit_all", "reorder", "old_pin", "no_pin"])
def test_full_recheck_rejects_missing_misordered_or_unpinned_extra_sources(damage: str) -> None:
    f, approved = message_input("delivery_review-N02", runtime_binding_pin(version=2))
    if damage == "omit_claim":
        changed = replace(approved, source_bindings=approved.source_bindings[:-1])
    elif damage == "omit_all":
        changed = replace(approved, source_bindings=())
    elif damage == "reorder":
        a, b, c = approved.source_bindings
        changed = replace(approved, source_bindings=(c, b, a))
    elif damage == "old_pin":
        changed = replace(approved, runtime_bindings=runtime_binding_pin())
    else:
        changed = replace(approved, runtime_bindings=None)
    with pytest.raises(InvalidMutation, match="source binding order"):
        classify_model_input(f.m.sources[0], approved_case_input=changed)
    with pytest.raises(InvalidMutation, match=r"[Ss]ource"):
        compose(f, changed)


@pytest.mark.parametrize("version", [None, 1])
def test_legacy_profiles_keep_two_sources_and_original_request_bytes(version: int | None) -> None:
    pin = None if version is None else runtime_binding_pin(version=version)
    f, approved = message_input("delivery_review-N02", pin)
    user = json.loads(json.loads(compose(f, approved))[1]["content"])
    assert len(user["sources"]) == 2
    assert approved.runtime_bindings == pin
