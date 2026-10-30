"""Captured V17 requests with a new manifest reconstruct through the original history reader."""

import json

import pytest
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_application.model_input_exports import ApprovedModelPayload, case_input_payload_v2

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.test_m3_evaluation_requests_history import collected_v2, compose
from tests.test_m3_evaluation_requests_history import v2_fixture as legacy_shape_fixture
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture


def business_fixture(*, v17: bool = True) -> tuple[DecisionFixture, ApprovedModelPayload]:
    fixture, old = bound_fixture(version=17) if v17 else legacy_shape_fixture()
    assert old.request_binding is not None
    manifest = synthetic_request_manifest(version=2)
    binding = old.request_binding.model_copy(
        update={
            "request_manifest_checksum": request_manifest_checksum(manifest),
        }
    )
    case = next(c for c in evaluation_preset().cases if c.case_id == old.case_id)
    approved = case_input_payload_v2(
        case,
        bound_request=bind_case_request(manifest, binding),
        source_bindings=old.source_bindings,
    )
    m = fixture.m
    m.sources = (
        ArtifactDownload(
            "new-captured",
            approved.media_type,
            approved.checksum,
            len(approved.content),
            approved.content,
        ),
        *m.sources[1:],
    )
    m.references = (
        m.references[0].model_copy(update={"checksum": approved.checksum}),
        *m.references[1:],
    )
    fixture.rebind()
    return fixture, approved


def test_business_goal_reaches_v17_view_without_private_manifest_or_answer_fields() -> None:
    fixture, approved = business_fixture()
    frames = json.loads(compose(fixture, approved))
    user = json.loads(frames[1]["content"])
    assert user["task_request"]["goal"] == json.loads(approved.content)["goal"]
    assert user["sources"][0]["facts"]["locators"]
    assert "business_goal" not in user["task_request"]  # normal goal field, same wire shape
    assert not any(
        field in user["task_request"]
        for field in (
            "case_id",
            "request_indices",
            "source_requests",
            "expected_disposition",
            "position_key",
        )
    )


@pytest.mark.parametrize("repair", [False, True])
async def test_software_capture_new_manifest_original_and_repair_reconstruct_read_only(
    monkeypatch: pytest.MonkeyPatch,
    repair: bool,
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_requests_history.v2_fixture", lambda: business_fixture(v17=False)
    )
    fixture, approved, reads, _ = await collected_v2(monkeypatch, repair=repair)
    before = fixture.posts, fixture.blobs.writes
    fixture.deny_authority = True
    result = await fixture.read_decisions()
    assert result.message_sources is not None
    assert all(m.verification == "reconstructed_exact" for m in result.message_sources.messages)
    assert before == (fixture.posts, fixture.blobs.writes)
    assert reads and all(historical for historical, _ in reads)
    assert approved["value"].request_manifest == synthetic_request_manifest(version=2)
