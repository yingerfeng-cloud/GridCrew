"""Exact-byte egress corpus software checks; not actual provider or data-scope authorization."""

import hashlib
import json
from dataclasses import replace

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.access_control import BASELINE_ROLE_ACTIONS
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.model_input_exports import (
    approved_model_payloads,
    case_input_payload,
    classify_model_input,
)
from gridcrew_application.policy import M3_AUTHORING_ACTIONS, Action


def test_twenty_sources_and_sixty_input_only_contexts_match_exact_bytes() -> None:
    payloads = approved_model_payloads()
    assert len(payloads) == 80
    assert sum(v.kind == "source_fixture" for v in payloads) == 20
    for item in payloads:
        source = ArtifactDownload(
            "not-exported-filename", item.media_type, item.checksum, len(item.content), item.content
        )
        matched = classify_model_input(source)
        assert matched.checksum == item.checksum and matched.content == item.content
        if item.kind == "case_input":
            document = json.loads(item.content)
            assert set(document) == {"profile", "preset_checksum", "goal", "parameters"}
            assert "case_id" not in document and "expected_disposition" not in document
            assert item.case_goal is not None
            assert item.case_goal not in repr(item)


@pytest.mark.parametrize("change", ["bytes", "length", "sha", "mime", "extra", "claim"])
def test_metadata_or_synthetic_label_cannot_approve_unknown_bytes(change: str) -> None:
    item = approved_model_payloads()[0]
    source = ArtifactDownload(
        "synthetic-public-approved.txt",
        item.media_type,
        item.checksum,
        len(item.content),
        item.content,
    )
    if change == "bytes":
        source = replace(source, content=source.content + b"X")
    elif change == "length":
        source = replace(source, size_bytes=1)
    elif change == "sha":
        source = replace(source, checksum="f" * 64)
    elif change == "mime":
        source = replace(source, media_type="application/octet-stream")
    else:
        raw = (
            b'{"classification":"synthetic_non_sensitive","text":"not-in-approved-corpus"}'
            if change == "claim"
            else source.content + b"\n"
        )
        source = replace(
            source, content=raw, size_bytes=len(raw), checksum=hashlib.sha256(raw).hexdigest()
        )
    with pytest.raises(InvalidMutation):
        classify_model_input(source)


def test_context_factory_does_not_classify_arbitrary_client_supplied_case_goals() -> None:
    case = evaluation_preset().cases[0]
    forged = case.model_copy(update={"goal": "synthetic-labeled-but-unapproved-text"})
    payload = case_input_payload(forged)
    source = ArtifactDownload(
        "input.json", payload.media_type, payload.checksum, len(payload.content), payload.content
    )
    with pytest.raises(InvalidMutation):
        classify_model_input(source)
    assert case_input_payload(case) == case_input_payload(case)


def test_export_permission_is_independent_and_never_an_automatic_admin_grant() -> None:
    assert Action.MODEL_INPUT_EXPORT.value in M3_AUTHORING_ACTIONS
    assert Action.MODEL_INPUT_EXPORT.value not in BASELINE_ROLE_ACTIONS["tenant_admin"]
