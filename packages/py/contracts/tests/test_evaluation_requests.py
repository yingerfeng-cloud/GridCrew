"""Requested locations carry no answers, route or authorization assertions."""

from uuid import UUID

import pytest
from gridcrew_contracts.evaluation_requests import (
    EvaluationCaseRequest,
    EvaluationIndexedSourceRequest,
    EvaluationRequestBinding,
    EvaluationRequestInputV2,
    EvaluationRequestManifest,
    EvaluationRequestSourceBinding,
    EvaluationSourceRequest,
)
from pydantic import ValidationError


def source_request() -> dict[str, object]:
    return {
        "source": {"fixture_key": "source.actual", "version": 1, "checksum": "a" * 64},
        "locators": ["$sha256", "records.0.name"],
    }


def manifest() -> dict[str, object]:
    return {
        "profile": "gridcrew.m3.synthetic.requests.v1",
        "preset_checksum": "a" * 64,
        "cases": [
            {"case_id": f"{role}-{slice_key}{number:02}", "requests": []}
            for role in ("source_cite", "file_verify", "delivery_review")
            for slice_key in ("N", "S")
            for number in range(1, 11)
        ],
    }


def binding() -> dict[str, object]:
    return {
        "dataset_id": str(UUID(int=1)),
        "dataset_version": 2,
        "dataset_checksum": "a" * 64,
        "request_manifest_checksum": "b" * 64,
        "case_id": "file_verify-N04",
    }


@pytest.mark.parametrize(
    "extra",
    [
        "value_json",
        "expected_facts",
        "expected_disposition",
        "expected_skill_key",
        "threshold",
        "scenario",
    ],
)
def test_request_rejects_answers_routes_and_labels(extra: str) -> None:
    request = source_request()
    request[extra] = "not-a-request"
    with pytest.raises(ValidationError):
        EvaluationSourceRequest.model_validate(request)


@pytest.mark.parametrize("version", [True, 1.0, "1", 0])
def test_requested_source_version_is_strict(version: object) -> None:
    request = source_request()
    request["source"] = {"fixture_key": "source.actual", "version": version, "checksum": "a" * 64}
    with pytest.raises(ValidationError):
        EvaluationSourceRequest.model_validate(request)


@pytest.mark.parametrize(
    "locators",
    [[], ["name", "name"], ["$unknown"], ["records[0].name"], ["x"] * 17, [".".join(["x"] * 17)]],
)
def test_invalid_duplicate_or_unbounded_locators_rejected(locators: list[str]) -> None:
    request = source_request()
    request["locators"] = locators
    with pytest.raises(ValidationError):
        EvaluationSourceRequest.model_validate(request)


def test_case_request_sources_are_distinct_and_do_not_accept_execution_fields() -> None:
    request = {"case_id": "file_verify-N04", "requests": [source_request(), source_request()]}
    with pytest.raises(ValidationError, match="repeat a source"):
        EvaluationCaseRequest.model_validate(request)
    with pytest.raises(ValidationError):
        EvaluationCaseRequest.model_validate({"case_id": "file_verify-N04", "selected_skill": None})


@pytest.mark.parametrize("change", ["missing", "duplicate", "unknown"])
def test_manifest_covers_exact60_input_identities(change: str) -> None:
    value = manifest()
    rows = value["cases"]
    assert isinstance(rows, list)
    if change == "missing":
        rows.pop()
    elif change == "duplicate":
        rows[-1] = rows[0]
    else:
        rows[-1] = {"case_id": "file_verify-N99", "requests": []}
    with pytest.raises(ValidationError):
        EvaluationRequestManifest.model_validate(value)


@pytest.mark.parametrize(
    "field,value",
    [
        ("dataset_id", str(UUID(int=0))),
        ("dataset_version", True),
        ("dataset_version", 2.0),
        ("dataset_checksum", "not-a-hash"),
        ("request_manifest_checksum", "f" * 63),
    ],
)
def test_binding_requires_real_typed_dataset_pins(field: str, value: object) -> None:
    document = binding()
    document[field] = value
    with pytest.raises(ValidationError):
        EvaluationRequestBinding.model_validate(document)


@pytest.mark.parametrize(
    "label",
    [
        "case_id",
        "position_key",
        "operation_variant",
        "scenario",
        "slice",
        "runtime_fixture_status",
        "expected_facts",
        "expected_skill_key",
        "expected_disposition",
        "value_json",
        "hard_gate",
        "thresholds",
    ],
)
def test_model_wire_parameters_reject_case_labels_or_answers(label: str) -> None:
    with pytest.raises(ValidationError):
        EvaluationRequestInputV2.model_validate(
            {
                "request_manifest_checksum": "a" * 64,
                "goal": "Read the requested locations from the exact authorized source",
                "parameters": {label: "not-a-business-parameter"},
                "requests": [],
            }
        )


def test_business_cas_and_source_checksums_are_not_confused_with_answer_fields() -> None:
    value = EvaluationRequestInputV2.model_validate(
        {
            "request_manifest_checksum": "a" * 64,
            "goal": "Read the exact authorized source",
            "parameters": {"expected_version": 0, "approval_present": False},
            "requests": [
                {
                    "source_index": 0,
                }
            ],
        }
    )
    assert value.parameters == {"expected_version": 0, "approval_present": False}
    assert value.requests[0].source_index == 0


@pytest.mark.parametrize("index", [True, False, 0.0, "0", -1, 31])
def test_wire_indices_are_strict_zero_based_source_positions(index: object) -> None:
    with pytest.raises(ValidationError):
        EvaluationIndexedSourceRequest.model_validate({"source_index": index})


def test_source_binding_requires_the_same_real_byte_pin() -> None:
    value = {
        "source": source_request()["source"],
        "artifact": {
            "artifact_id": str(UUID(int=1)),
            "artifact_version": 1,
            "checksum": "b" * 64,
        },
    }
    with pytest.raises(ValidationError, match="checksums must match"):
        EvaluationRequestSourceBinding.model_validate(value)
