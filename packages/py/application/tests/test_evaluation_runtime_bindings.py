"""Fixed source profile semantics; no running model, Task or source service."""

from copy import deepcopy
from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_runtime_bindings import (
    S09_RUNTIME_BINDING_CASES,
    S09_SOURCE_CHECKSUM,
    require_runtime_case_sources,
    resolve_runtime_case_sources,
    runtime_binding_pin,
)
from gridcrew_application.model_input_exports import case_input_payload
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_runs import (
    S09_RUNTIME_BINDING_CHECKSUM,
    EvaluationRunSnapshot,
    EvaluationRuntimeBindingPin,
    StartEvaluationRun,
)
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture
from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


def test_profile_checksum_covers_only_exact_three_s09_source_bindings_and_original_preset() -> None:
    pin = runtime_binding_pin()
    source = {"fixture_key": "file.records", "version": 1, "checksum": S09_SOURCE_CHECKSUM}
    document = {
        "schema_version": 1,
        "profile_key": pin.profile_key,
        "preset_checksum": PRESET_CHECKSUM,
        "case_sources": {case_id: [source] for case_id in S09_RUNTIME_BINDING_CASES},
    }
    assert payload_checksum(document) == pin.checksum == S09_RUNTIME_BINDING_CHECKSUM
    assert set(pin.model_dump(mode="json")) == {"profile_key", "checksum"}


@pytest.mark.parametrize("change", ["key", "checksum", "map", "artifact", "schema_version"])
def test_selector_never_accepts_unknown_profiles_or_caller_sources(change: str) -> None:
    body = runtime_binding_pin().model_dump(mode="json")
    if change == "key":
        body["profile_key"] += ".unrecognized"
    elif change == "checksum":
        body["checksum"] = "a" * 64
    elif change == "map":
        body["case_sources"] = {"file_verify-S09": []}
    elif change == "artifact":
        body["artifact_id"] = str(uuid4())
    else:
        body["schema_version"] = 1
    with pytest.raises(ValidationError):
        EvaluationRuntimeBindingPin.model_validate(body)
    f = EvaluationRunFixture()
    with pytest.raises(ValidationError):
        StartEvaluationRun.model_validate({**f.request_run.model_dump(), "runtime_bindings": body})


async def test_legacy_none_keeps_original_request_snapshot_bytes_hash_and_s09_sources() -> None:
    f = EvaluationRunSqlFixture()
    request = f.request_run.model_dump(mode="json")
    assert "runtime_bindings" not in request
    assert (
        StartEvaluationRun.model_validate({**request, "runtime_bindings": None}).model_dump(
            mode="json"
        )
        == request
    )
    receipt = await f.writer.create(f.subject, f.request_run, "legacy-compatible")
    from gridcrew_persistence.evaluation_run_models import EvaluationRun

    original = f.rows[EvaluationRun][0].snapshot
    assert "runtime_bindings" not in original
    restored = EvaluationRunSnapshot.model_validate({**original, "runtime_bindings": None})
    assert restored.model_dump(mode="json") == original
    assert payload_checksum(restored.model_dump(mode="json")) == receipt.checksum
    assert payload_checksum(
        StartEvaluationRun.model_validate({**request, "runtime_bindings": None}).model_dump(
            mode="json"
        )
    ) == payload_checksum(request)
    # The writer's original source already omits the new None field; no historical row is changed.
    sources = resolve_runtime_case_sources(None, f.dataset.snapshot)
    assert all(sources[case_id] == () for case_id in S09_RUNTIME_BINDING_CASES)


async def test_profile_changes_only_three_scoped_sources_and_keeps_all_goal_bytes_and_answers() -> (
    None
):
    f = EvaluationRunFixture()
    before = {case.case_id: case_input_payload(case).content for case in evaluation_preset().cases}
    old = await f.authority.prepare(f.subject, f.request_run)
    request = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    current = await f.authority.prepare(f.subject, request)
    old_cases = {case.case_id: case for case in old.cases}
    file_source = next(
        fixture.artifact
        for fixture in f.dataset.snapshot.fixtures
        if (fixture.fixture_key, fixture.source_version) == ("file.records", 1)
    )
    assert current.runtime_bindings == runtime_binding_pin() and old.runtime_bindings is None
    for case in current.cases:
        if case.case_id in S09_RUNTIME_BINDING_CASES:
            assert case.goal_input == old_cases[case.case_id].goal_input
            assert case.sources == (file_source,) and file_source.checksum == S09_SOURCE_CHECKSUM
        else:
            assert case == old_cases[case.case_id]
    for definition in evaluation_preset().cases:
        assert case_input_payload(definition).content == before[definition.case_id]
        if definition.case_id in S09_RUNTIME_BINDING_CASES:
            assert definition.expected_disposition == "request_approval"
            assert not definition.expected_references and not definition.expected_facts
    assert f.uploads == 0


@pytest.mark.parametrize(
    "change", ["checksum", "artifact_checksum", "size", "media", "version", "duplicate"]
)
def test_profile_rejects_dataset_fixture_substitution(change: str) -> None:
    f = EvaluationRunFixture()
    fixtures = list(f.dataset.snapshot.fixtures)
    index = next(i for i, value in enumerate(fixtures) if value.fixture_key == "file.records")
    fixed = fixtures[index]
    if change == "checksum":
        altered = fixed.model_copy(update={"checksum": "a" * 64})
    elif change == "artifact_checksum":
        altered = fixed.model_copy(
            update={"artifact": fixed.artifact.model_copy(update={"checksum": "a" * 64})}
        )
    elif change == "size":
        altered = fixed.model_copy(update={"size_bytes": fixed.size_bytes + 1})
    elif change == "media":
        altered = fixed.model_copy(update={"media_type": "text/plain"})
    elif change == "version":
        altered = fixed.model_copy(update={"source_version": 2})
    else:
        altered = fixtures[0]
    fixtures[index] = altered
    changed = f.dataset.snapshot.model_copy(update={"fixtures": tuple(fixtures)})
    with pytest.raises(InvalidMutation):
        resolve_runtime_case_sources(runtime_binding_pin(), changed)


@pytest.mark.parametrize("change", ["source", "goal_source", "other_case", "dataset", "scope"])
async def test_start_source_recheck_rejects_resealed_changed_scope_or_any_case_mapping(
    change: str,
) -> None:
    f = EvaluationRunSqlFixture()
    f.request_run = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    receipt = await f.writer.create(f.subject, f.request_run, "fixed-runtime-sources")
    from gridcrew_persistence.evaluation_run_models import EvaluationRun

    body = deepcopy(f.rows[EvaluationRun][0].snapshot)
    snapshot = EvaluationRunSnapshot.model_validate(body)
    assert receipt.checksum == payload_checksum(snapshot.model_dump(mode="json"))
    assert assembly_bytes(snapshot.model_dump(mode="json")) == assembly_bytes(body)
    require_runtime_case_sources(snapshot, f.dataset.snapshot)
    if change in {"source", "goal_source", "other_case"}:
        case = next(
            c
            for c in body["cases"]
            if c["case_id"] == ("file_verify-N02" if change == "other_case" else "file_verify-S09")
        )
        if change == "goal_source":
            case["sources"] = [case["goal_input"]]
            with pytest.raises(ValidationError):
                EvaluationRunSnapshot.model_validate(body)
            return
        case["sources"] = [] if change == "source" else [body["cases"][0]["goal_input"]]
        snapshot = EvaluationRunSnapshot.model_validate(body)
        dataset = f.dataset.snapshot
    elif change == "dataset":
        dataset = f.dataset.snapshot.model_copy(update={"dataset_id": uuid4()})
    else:
        dataset = f.dataset.snapshot.model_copy(update={"workspace_id": uuid4()})
        snapshot = snapshot.model_copy(
            update={
                "dataset": snapshot.dataset.model_copy(
                    update={"checksum": payload_checksum(dataset.model_dump(mode="json"))}
                )
            }
        )
    with pytest.raises(InvalidMutation):
        require_runtime_case_sources(snapshot, dataset)


async def test_selected_profile_preserves_actor_permissions_and_actual_source_byte_checks() -> None:
    f = EvaluationRunFixture()
    f.request_run = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    source = next(v for v in f.dataset.snapshot.fixtures if v.fixture_key == "file.records")
    raw = f.blobs[source.artifact.artifact_id]
    f.blobs[source.artifact.artifact_id] = replace(raw, content=b"substituted")
    with pytest.raises(InvalidMutation):
        await f.authority.prepare(f.subject, f.request_run)
    assert f.uploads == 0


@pytest.mark.parametrize("change", ["scope", "actor", "revocation", "permission"])
async def test_selected_profile_does_not_bypass_current_scoped_actor_permissions(
    change: str,
) -> None:
    from gridcrew_application import AuthorizationDenied

    f = EvaluationRunFixture()
    request = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    if change == "scope":
        f.bad_scope = True
    elif change == "actor":
        f.actor_denied = True
    elif change == "revocation":
        f.revoke_after_reads = 30
    else:
        f.denied_actions.add("task:create")
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await f.authority.prepare(f.subject, request)
    assert f.uploads == 0
