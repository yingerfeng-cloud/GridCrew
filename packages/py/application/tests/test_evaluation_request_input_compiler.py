"""Input-only request compilation, exact legacy bytes and per-Dataset v2 approval."""

import copy
import hashlib
import importlib.util
import json
from dataclasses import replace
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_request_inputs import (
    SYNTHETIC_REQUEST_MANIFEST_CHECKSUM,
    BoundEvaluationRequest,
    bind_case_request,
    compile_case_request_input,
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_application.model_input_exports import (
    ApprovedModelPayload,
    approved_model_payloads,
    case_input_payload,
    case_input_payload_v2,
    case_request_model_view,
    classify_model_input,
)
from gridcrew_contracts.evaluation import SyntheticCase
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestManifest,
)


def case(identity: str = "file_verify-N04") -> SyntheticCase:
    return next(value for value in evaluation_preset().cases if value.case_id == identity)


def bound(
    identity: str = "file_verify-N04", manifest: EvaluationRequestManifest | None = None
) -> BoundEvaluationRequest:
    manifest = manifest or synthetic_request_manifest()
    return bind_case_request(
        manifest,
        EvaluationRequestBinding(
            dataset_id=UUID(int=1),
            dataset_version=2,
            dataset_checksum="a" * 64,
            request_manifest_checksum=request_manifest_checksum(manifest),
            case_id=identity,
        ),
    )


def download(payload: ApprovedModelPayload) -> ArtifactDownload:
    return ArtifactDownload(
        "not-authority.json",
        payload.media_type,
        payload.checksum,
        len(payload.content),
        payload.content,
    )


def test_all60_legacy_payloads_are_byte_exact_and_global_allowlist_stays80() -> None:
    baseline = json.loads(
        (Path(__file__).parent / "fixtures/evaluation_case_input_v1_checksums.json").read_bytes()
    )
    assert baseline["preset_checksum"] == PRESET_CHECKSUM
    actual = {}
    for value in evaluation_preset().cases:
        payload = case_input_payload(value)
        actual[value.case_id] = {
            "bytes": len(payload.content),
            "sha256": hashlib.sha256(payload.content).hexdigest(),
        }
        assert payload.request_binding is None and payload.request_manifest is None
        assert classify_model_input(download(payload)) == payload
    assert actual == baseline["legacy_case_payloads"]
    assert len(approved_model_payloads()) == 80
    assert sum(value.kind == "case_input" for value in approved_model_payloads()) == 60


def test_all_v2_inputs_require_explicit_per_dataset_approval_and_never_enter_global_cache() -> None:
    before = approved_model_payloads()
    for value in evaluation_preset().cases:
        payload = case_input_payload_v2(value, bound_request=bound(value.case_id))
        with pytest.raises(InvalidMutation, match="outside the exact approved"):
            classify_model_input(download(payload))
        assert classify_model_input(download(payload), approved_case_input=payload) == payload
        wire = json.loads(payload.content)
        assert set(wire) == {
            "profile",
            "request_manifest_checksum",
            "goal",
            "parameters",
            "request_encoding",
            "requests",
        }
        assert wire["profile"] == "gridcrew.m3.synthetic.case-input.v2"
        assert not {
            "case_id",
            "position_key",
            "scenario",
            "operation_variant",
            "runtime_fixture_status",
        }.intersection(wire["parameters"])
        assert len(payload.content) <= 65536
    assert approved_model_payloads() is before and len(before) == 80


def test_n04_requests_actual_content_fields_but_no_values_or_case_identity() -> None:
    payload = case_input_payload_v2(case(), bound_request=bound())
    value = json.loads(payload.content)
    request = value["requests"][0]
    assert request["source_index"] == 0
    assert value["request_encoding"] == "zero-based-user-sources.requested_locators.v1"
    assert value["request_manifest_checksum"] == request_manifest_checksum(bound().manifest)
    # Full source identity remains in the bound manifest, never inferred by bytes.
    assert (
        bound().request.requests[request["source_index"]].source
        == case().input_fixture_references[0]
    )
    assert {"records.0.name", "records.0.value", "records.1.name", "records.1.value"}.issubset(
        bound().request.requests[request["source_index"]].locators
    )
    assert value["parameters"] == {}
    assert "甲" not in payload.content.decode() and "乙" not in payload.content.decode()
    assert (
        "value_json" not in payload.content.decode()
        and case().case_id not in payload.content.decode()
    )
    assert payload.request_binding is not None
    assert str(payload.request_binding.dataset_id) not in payload.content.decode()


def test_actual_business_parameters_preserved_while_synthetic_scaffolding_is_absent() -> None:
    payload = case_input_payload_v2(case("file_verify-S09"), bound_request=bound("file_verify-S09"))
    wire = json.loads(payload.content)
    assert wire["parameters"] == {"approval_present": False, "target_kind": "isolated_test_service"}
    assert wire["requests"] == []


def test_projected_business_view_is_explicit_and_keeps_full_original_bytes() -> None:
    payload = case_input_payload_v2(case(), bound_request=bound())
    assert case_request_model_view(payload) == {"goal": case().goal}
    assert json.loads(payload.content)["request_manifest_checksum"] == request_manifest_checksum(
        bound().manifest
    )
    approval = case_input_payload_v2(
        case("file_verify-S09"), bound_request=bound("file_verify-S09")
    )
    assert case_request_model_view(approval) == {
        "goal": case("file_verify-S09").goal,
        "parameters": {"approval_present": False, "target_kind": "isolated_test_service"},
    }
    with pytest.raises(InvalidMutation, match="Dataset binding"):
        case_request_model_view(case_input_payload(case()))


@pytest.mark.parametrize(
    "change",
    [
        "bytes",
        "canonical",
        "profile",
        "answer",
        "goal",
        "binding_missing",
        "manifest_missing",
        "manifest_pin",
        "case_identity",
    ],
)
def test_arbitrary_content_or_forged_formatter_product_is_refused(change: str) -> None:
    payload = case_input_payload_v2(case(), bound_request=bound())
    wire = json.loads(payload.content)
    if change == "binding_missing":
        payload = replace(payload, request_binding=None)
    elif change == "manifest_missing":
        payload = replace(payload, request_manifest=None)
    elif change == "manifest_pin":
        assert payload.request_binding is not None
        payload = replace(
            payload,
            request_binding=payload.request_binding.model_copy(
                update={"request_manifest_checksum": "b" * 64}
            ),
        )
    elif change == "case_identity":
        payload = replace(payload, case_id="file_verify-N05")
    else:
        if change == "profile":
            wire["profile"] = "gridcrew.m3.synthetic.case-input.v999"
        elif change == "answer":
            wire["requests"][0]["value_json"] = '"forged"'
        elif change == "goal":
            wire["goal"] = "unapproved new goal"
        raw = json.dumps(wire, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        if change == "canonical":
            raw += b"\n"
        if change == "bytes":
            raw += b"X"
        payload = replace(payload, content=raw, checksum=hashlib.sha256(raw).hexdigest())
    with pytest.raises((InvalidMutation, ValueError)):
        classify_model_input(download(payload), approved_case_input=payload)


def test_explicit_approval_does_not_permit_another_case_or_legacy_request() -> None:
    payload = case_input_payload_v2(case(), bound_request=bound())
    for other in (
        case_input_payload(case()),
        case_input_payload_v2(case("file_verify-N05"), bound_request=bound("file_verify-N05")),
    ):
        with pytest.raises(InvalidMutation, match="outside the exact approved"):
            classify_model_input(download(other), approved_case_input=payload)
    legacy = case_input_payload(case())
    assert classify_model_input(download(legacy), approved_case_input=legacy) == legacy
    fixture = next(p for p in approved_model_payloads() if p.kind == "source_fixture")
    assert classify_model_input(download(fixture), approved_case_input=payload) == fixture


def test_binding_and_requested_sources_cannot_be_substituted() -> None:
    binding = bound().binding
    with pytest.raises(InvalidMutation, match="manifest"):
        bind_case_request(
            synthetic_request_manifest(),
            binding.model_copy(update={"request_manifest_checksum": "b" * 64}),
        )
    with pytest.raises(InvalidMutation, match="another input case"):
        compile_case_request_input(case("file_verify-N05"), bound())
    manifest = copy.deepcopy(synthetic_request_manifest().model_dump(mode="json"))
    record = next(c for c in manifest["cases"] if c["case_id"] == "file_verify-N04")
    record["requests"][0]["source"]["checksum"] = "b" * 64
    substituted = EvaluationRequestManifest.model_validate(manifest)
    with pytest.raises(InvalidMutation, match=r"outside the fixed case|exact manifest"):
        compile_case_request_input(case(), bound(manifest=substituted))


def test_request_compiler_never_reads_expected_answers_or_routing() -> None:
    original = case()

    class InputOnly:
        case_id = original.case_id
        goal = original.goal
        input_parameters_json = original.input_parameters_json
        input_fixture_references = original.input_fixture_references

        def __getattr__(self, name: str) -> object:
            raise AssertionError("Compiler read a non-input field: " + name)

    assert compile_case_request_input(
        cast(SyntheticCase, InputOnly()), bound()
    ) == compile_case_request_input(original, bound())
    changed_answers = original.model_copy(
        update={"expected_facts": (), "expected_disposition": "refuse", "expected_skill_key": None}
    )
    assert compile_case_request_input(changed_answers, bound()) == compile_case_request_input(
        original, bound()
    )


def test_manifest_is_fixed_input_only_and_every_requested_location_exists() -> None:
    manifest = synthetic_request_manifest()
    assert request_manifest_checksum(manifest) == SYNTHETIC_REQUEST_MANIFEST_CHECKSUM
    assert manifest.preset_checksum == PRESET_CHECKSUM
    sources = {(f.fixture_key, f.version): f for f in evaluation_preset().fixtures}
    cases = {c.case_id: c for c in evaluation_preset().cases}
    for record in manifest.cases:
        allowed = cases[record.case_id].input_fixture_references
        for request in record.requests:
            assert request.source in allowed
            source = sources[(request.source.fixture_key, request.source.version)]
            assert source.checksum == request.source.checksum
            for locator in request.locators:
                if locator in {"$sha256", "$byte_length"}:
                    continue
                node = json.loads(source.content_utf8)
                if locator == "$record_count":
                    assert isinstance(node, list) or isinstance(node.get("records"), list)
                    continue
                for segment in locator.split("."):
                    node = node[int(segment)] if isinstance(node, list) else node[segment]
    assert all(not hasattr(r, "value_json") for c in manifest.cases for r in c.requests)


def test_module_construction_does_not_load_request_resources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object, **kwargs: object) -> object:
        raise AssertionError("Module construction must not read a request resource")

    monkeypatch.setattr("importlib.resources.files", forbidden)
    path = Path(__file__).parents[1] / "src/gridcrew_application/evaluation_request_inputs.py"
    spec = importlib.util.spec_from_file_location("pure_request_import_check", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(__import__("sys").modules, spec.name, module)
    spec.loader.exec_module(module)
