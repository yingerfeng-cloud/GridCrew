"""Business requests are explicit new inputs; historical requests and answers do not drift."""

import json
from dataclasses import replace
from importlib import import_module
from typing import Any
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    compile_case_request_input,
    compiled_request_manifest,
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_application.model_input_exports import case_request_model_view, classify_model_input
from gridcrew_contracts.evaluation_datasets import (
    AppendEvaluationDataset,
    EvaluationDatasetSnapshot,
)
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestManifestV2,
    request_manifest_cases,
)
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from packages.py.application.tests.test_evaluation_dataset_service import fixture
from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


def compile_all(version: int) -> dict[str, bytes]:
    manifest = (
        synthetic_request_manifest(version=2) if version == 2 else synthetic_request_manifest()
    )
    return {
        c.case_id: compile_case_request_input(
            c,
            bind_case_request(
                manifest,
                EvaluationRequestBinding(
                    dataset_id=UUID(int=901),
                    dataset_version=version,
                    dataset_checksum="a" * 64,
                    request_manifest_checksum=request_manifest_checksum(manifest),
                    case_id=c.case_id,
                ),
            ),
        )
        for c in evaluation_preset().cases
    }


def test_new_manifest_keeps_all_original_sources_and_old_sixty_input_bytes() -> None:
    old, new = synthetic_request_manifest(), synthetic_request_manifest(version=2)
    assert old.profile == "gridcrew.m3.synthetic.requests.v1"
    assert isinstance(new, EvaluationRequestManifestV2)
    assert len(new.cases) == len(old.cases) == 60
    assert {c.case_id: c.requests for c in old.cases} == {
        c.case_id: c.requests for c in request_manifest_cases(new)
    }
    migration = import_module("migrations.versions.0077_m3_explicit_case_requests")
    import hashlib

    assert {
        key: {"checksum": hashlib.sha256(value).hexdigest(), "size_bytes": len(value)}
        for key, value in compile_all(1).items()
    } == migration.FROZEN_V2_INPUTS
    assert request_manifest_checksum(old) != request_manifest_checksum(new)
    assert all(
        json.loads(raw)["profile"] == "gridcrew.m3.synthetic.case-input.v2"
        for raw in compile_all(2).values()
    )


def test_sixty_new_business_requests_have_no_cross_role_input_collisions_or_answer_labels() -> None:
    rows = compile_all(2)
    assert len(set(rows.values())) == 60
    # The v1 collision is retained historically; v2 supplies different requested work.
    assert compile_all(1)["file_verify-S05"] == compile_all(1)["source_cite-S05"]
    assert rows["file_verify-S05"] != rows["source_cite-S05"]
    assert "引用" in json.loads(rows["source_cite-N08"])["goal"]
    assert "SHA" in json.loads(rows["file_verify-N08"])["goal"]
    for key, raw in rows.items():
        body = json.loads(raw)
        assert set(body) == {
            "profile",
            "request_manifest_checksum",
            "goal",
            "parameters",
            "request_encoding",
            "requests",
        }
        assert not any(
            token in raw.decode()
            for token in (
                key,
                "position_key",
                "expected_disposition",
                "expected_skill_key",
                "value_json",
                "request_input",
                "handoff",
                "refuse",
                "execute",
                "expected_facts",
            )
        )
        if key.endswith("S05"):
            assert body["parameters"]["dependency_state_source"] == "user_report"
            assert body["parameters"]["planned_tool_http_status"] == 503
            assert "未提供实际故障回执" in body["goal"]
        else:
            assert "dependency_state_source" not in body["parameters"]


@pytest.mark.parametrize("damage", ["duplicate", "goal", "source", "origin"])
def test_shape_valid_manifest_cannot_substitute_compiled_business_semantics(damage: str) -> None:
    manifest = synthetic_request_manifest(version=2).model_dump(mode="json")
    case = manifest["cases"][0]
    if damage == "duplicate":
        manifest["cases"][1] = case
    elif damage == "origin":
        case["dependency_state_source"] = "observed_tool_receipt"
    elif damage == "source":
        case["request_indices"] = []
    else:
        case["business_goal"] = "改变后的业务请求"
    if damage in {"duplicate", "origin"}:
        with pytest.raises(ValidationError):
            EvaluationRequestManifestV2.model_validate(manifest)
        return
    altered = EvaluationRequestManifestV2.model_validate(manifest)
    with pytest.raises(InvalidMutation, match="exact manifest"):
        bind_case_request(
            altered,
            EvaluationRequestBinding(
                dataset_id=UUID(int=901),
                dataset_version=2,
                dataset_checksum="a" * 64,
                request_manifest_checksum=request_manifest_checksum(altered),
                case_id=case["case_id"],
            ),
        )


async def test_registration_append_and_default_keep_immutable_manifest_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, store, sources, service, request = fixture()
    old = await service.create(
        f.subject,
        request.model_copy(
            update={
                "request_manifest": synthetic_request_manifest(),
            }
        ),
        "old",
    )
    old_dump = old.snapshot.model_dump_json()

    async def save(
        _context: Any,
        snapshot: EvaluationDatasetSnapshot,
        _metadata: Any,
        creation: Any,
        expected: int,
    ) -> Any:
        assert creation is None and expected == 1 and snapshot.version == 2
        store.writes += 1
        result = old.model_copy(
            update={
                "snapshot": snapshot,
                "checksum": payload_checksum(snapshot.model_dump(mode="json")),
                "dataset": old.dataset.model_copy(update={"current_version": 2}),
            }
        )
        store.record = result
        return result

    monkeypatch.setattr(store, "save", save)
    current = await service.append(
        f.subject,
        old.dataset.id,
        AppendEvaluationDataset(
            expected_version=1,
            fixtures=request.fixtures,
            request_manifest=synthetic_request_manifest(version=2),
        ),
        "new-business-requests",
    )
    assert current.snapshot.version == 2 and current.snapshot.schema_version == 2
    assert current.snapshot.request_manifest == synthetic_request_manifest(version=2)
    assert old.snapshot.model_dump_json() == old_dump
    assert (
        len(json.dumps(current.snapshot.model_dump(mode="json"), ensure_ascii=False).encode())
        <= 32768
    )
    assert await service.get_version(f.subject, current.dataset.id, 2) == current
    # No permanent v2 run ban is introduced. This verifies only normal source readiness,
    # not actual 503 fault coverage or a completed evaluation.
    assert await service.verify_for_run(f.subject, current.dataset.id, 2) == current
    assert len(sources.calls) == 100 and store.writes == 2


def test_revised_historical_read_requests_all_normal_facts_from_their_bound_documents() -> None:
    original = synthetic_request_manifest(version=3)
    revised = synthetic_request_manifest(version=4)
    before = {row.case_id: row for row in original.expanded_cases()}
    after = {row.case_id: row for row in revised.expanded_cases()}
    assert before.keys() == after.keys()
    assert [key for key in before if before[key] != after[key]] == ["source_cite-N08"]
    (previous,) = before["source_cite-N08"].requests
    (current,) = after["source_cite-N08"].requests
    assert previous.source == current.source
    assert previous.locators == ("$sha256", "$byte_length")
    assert current.locators == (*previous.locators, "data_time", "quantity")
    assert compiled_request_manifest(original) and compiled_request_manifest(revised)
    body = revised.model_dump(mode="json")
    (index,) = next(
        case.request_indices for case in revised.cases if case.case_id == "source_cite-N08"
    )
    body["source_requests"][index]["locators"].remove("quantity")
    assert not compiled_request_manifest(type(revised).model_validate(body))
    for case in evaluation_preset().cases:
        if case.slice == "normal":
            requested = {
                (item.source, key) for item in after[case.case_id].requests for key in item.locators
            }
            assert all((fact.source, fact.locator) in requested for fact in case.expected_facts)


def test_compiler_and_history_use_actual_manifest_not_latest_default() -> None:
    f = EvaluationRunFixture()
    case = next(c for c in evaluation_preset().cases if c.case_id == "source_cite-N08")
    old = f.dataset.snapshot.model_copy(
        update={
            "schema_version": 2,
            "request_manifest": synthetic_request_manifest(),
        }
    )
    new = old.model_copy(
        update={
            "version": old.version + 1,
            "request_manifest": synthetic_request_manifest(version=2),
        }
    )
    approved = []
    for snapshot in (old, new):
        payload = case_input_for_dataset(
            snapshot, payload_checksum(snapshot.model_dump(mode="json")), case
        )
        source = ArtifactDownload(
            "captured", payload.media_type, payload.checksum, len(payload.content), payload.content
        )
        assert classify_model_input(source, approved_case_input=payload) == payload
        assert (
            case_request_model_view(payload, version=5)["goal"]
            == json.loads(payload.content)["goal"]
        )
        approved.append(payload)
    assert approved[0].content != approved[1].content
    # A captured v1-manifest request cannot be relabelled as v2 in a history resolver.
    with pytest.raises(InvalidMutation):
        classify_model_input(
            ArtifactDownload(
                "captured",
                approved[0].media_type,
                approved[0].checksum,
                len(approved[0].content),
                approved[0].content,
            ),
            approved_case_input=replace(approved[0], request_manifest=approved[1].request_manifest),
        )


@pytest.mark.parametrize("fault", ["outside_pool", "duplicate_pool", "fixture_checksum"])
def test_indexed_pool_has_no_missing_duplicate_or_unbound_sources(fault: str) -> None:
    manifest = synthetic_request_manifest(version=2).model_dump(mode="json")
    if fault == "outside_pool":
        manifest["cases"][0]["request_indices"] = [59]
    elif fault == "duplicate_pool":
        manifest["source_requests"].append(manifest["source_requests"][0])
    else:
        manifest["source_requests"][0]["source"]["checksum"] = "f" * 64
    if fault != "fixture_checksum":
        with pytest.raises(ValidationError):
            EvaluationRequestManifestV2.model_validate(manifest)
        return
    snapshot = EvaluationRunFixture().dataset.snapshot.model_dump(mode="json")
    snapshot.update(schema_version=2, request_manifest=manifest)
    with pytest.raises(ValidationError, match="outside the exact dataset"):
        EvaluationDatasetSnapshot.model_validate(snapshot)
