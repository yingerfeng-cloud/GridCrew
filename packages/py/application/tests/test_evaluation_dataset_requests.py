"""Explicit source requests use a new DatasetVersion without reinterpreting v1 inputs."""

import json
from typing import Any

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_request_inputs import (
    request_manifest_checksum,
    synthetic_request_manifest,
)
from gridcrew_contracts.evaluation_datasets import (
    AppendEvaluationDataset,
    EvaluationDatasetSnapshot,
    EvaluationDatasetVersionView,
)
from gridcrew_contracts.evaluation_requests import EvaluationRequestManifest, request_manifest_cases
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from packages.py.application.tests.test_evaluation_dataset_service import fixture
from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


async def test_dataset_request_registration_revalidates_twenty_sources_and_keeps_old_bytes() -> (
    None
):
    f, _, sources, service, request = fixture()
    assert "request_manifest" not in request.model_dump(mode="json")
    old = await service.create(f.subject, request, "legacy-request-registration")
    old_body = old.snapshot.model_dump(mode="json")
    assert old_body["schema_version"] == 1 and "request_manifest" not in old_body
    sources.calls.clear()
    current = await service.create(
        f.subject,
        request.model_copy(
            update={
                "business_key": "fixture.dataset.requests",
                "request_manifest": synthetic_request_manifest(),
            }
        ),
        "explicit-request-registration",
    )
    assert current.snapshot.schema_version == 2
    assert current.snapshot.request_manifest == synthetic_request_manifest()
    assert len(sources.calls) == 20 and all(sources.calls)
    assert old.snapshot.model_dump(mode="json") == old_body
    # PostgreSQL jsonb adds spaces; do not assume compact canonical bytes fit its limit.
    assert len(json.dumps(current.snapshot.model_dump(mode="json")).encode()) < 32768
    assert await service.get_version(f.subject, current.dataset.id, 1) == current


async def test_valid_schema_cannot_register_an_uncompiled_field_request() -> None:
    f, store, sources, service, request = fixture()
    manifest = synthetic_request_manifest().model_dump(mode="json")
    case = next(c for c in manifest["cases"] if c["case_id"] == "file_verify-N04")
    case["requests"][0]["locators"] = ["unrequested_field"]
    changed = EvaluationRequestManifest.model_validate(manifest)
    with pytest.raises(InvalidMutation, match="compiled input-only manifest"):
        await service.create(
            f.subject, request.model_copy(update={"request_manifest": changed}), "wrong-request"
        )
    assert not sources.calls and store.writes == 0


async def test_successful_append_retry_reaches_receipt_replay_before_current_version_cas(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f, store, sources, service, request = fixture()
    current = await service.create(
        f.subject,
        request.model_copy(update={"request_manifest": synthetic_request_manifest()}),
        "explicit-version",
    )
    sources.calls.clear()
    calls: list[str] = []
    receipt: EvaluationDatasetVersionView | None = None

    async def version(_: Any, __: Any, requested_version: int) -> EvaluationDatasetVersionView:
        assert requested_version == 1
        return current

    async def save(
        _: Any, snapshot: EvaluationDatasetSnapshot, metadata: Any, creation: Any, expected: int
    ) -> EvaluationDatasetVersionView:
        nonlocal receipt
        assert creation is None and expected == 1 and snapshot.version == 2
        calls.append(metadata.request_digest)
        if receipt is not None:
            return receipt
        receipt = current.model_copy(
            update={
                "snapshot": snapshot,
                "checksum": payload_checksum(snapshot.model_dump(mode="json")),
                "dataset": current.dataset.model_copy(update={"current_version": 2}),
            }
        )
        store.record = receipt
        return receipt

    monkeypatch.setattr(store, "get_version", version)
    monkeypatch.setattr(store, "save", save)
    append = AppendEvaluationDataset(fixtures=request.fixtures, expected_version=1)
    first = await service.append(f.subject, current.dataset.id, append, "append-key")
    assert store.record is not None and store.record.dataset.current_version == 2
    replay = await service.append(f.subject, current.dataset.id, append, "append-key")
    assert replay == first and len(calls) == 2 and calls[0] == calls[1]
    assert len(sources.calls) == 40 and all(sources.calls)


@pytest.mark.parametrize("remove_explicitly", [False, True])
async def test_appending_v2_keeps_requests_and_rejects_explicit_removal(
    monkeypatch: pytest.MonkeyPatch, remove_explicitly: bool
) -> None:
    f, store, sources, service, request = fixture()
    current = await service.create(
        f.subject,
        request.model_copy(update={"request_manifest": synthetic_request_manifest()}),
        "explicit-version",
    )
    sources.calls.clear()
    written: list[EvaluationDatasetSnapshot] = []

    async def save(
        _: Any, snapshot: EvaluationDatasetSnapshot, *_args: Any
    ) -> EvaluationDatasetVersionView:
        written.append(snapshot)
        return current.model_copy(
            update={
                "snapshot": snapshot,
                "checksum": payload_checksum(snapshot.model_dump(mode="json")),
            }
        )

    monkeypatch.setattr(store, "save", save)
    body: dict[str, Any] = {"fixtures": request.fixtures, "expected_version": 1}
    if remove_explicitly:
        body["request_manifest"] = None
    append = AppendEvaluationDataset.model_validate(body)
    if remove_explicitly:
        with pytest.raises(InvalidMutation, match="cannot remove"):
            await service.append(f.subject, current.dataset.id, append, "request-append")
        assert not written and not sources.calls
    else:
        result = await service.append(f.subject, current.dataset.id, append, "request-append")
        assert len(written) == 1 and len(sources.calls) == 20 and all(sources.calls)
        assert result.snapshot.schema_version == result.snapshot.version == 2
        assert result.snapshot.request_manifest == current.snapshot.request_manifest
        assert current.snapshot.version == 1


@pytest.mark.parametrize("damage", ["legacy_with_manifest", "missing_manifest", "source_version"])
def test_snapshot_version_and_requested_sources_cannot_be_relabelled(damage: str) -> None:
    f = EvaluationRunFixture()
    body = f.dataset.snapshot.model_dump(mode="json")
    body.update(
        schema_version=2, request_manifest=synthetic_request_manifest().model_dump(mode="json")
    )
    if damage == "legacy_with_manifest":
        body["schema_version"] = 1
    elif damage == "missing_manifest":
        body.pop("request_manifest")
    else:
        case = next(
            c for c in body["request_manifest"]["cases"] if c["case_id"] == "file_verify-N04"
        )
        case["requests"][0]["source"]["version"] = 99
    with pytest.raises(ValidationError):
        EvaluationDatasetSnapshot.model_validate(body)


def promote(f: EvaluationRunFixture) -> None:
    snapshot = EvaluationDatasetSnapshot.model_validate(
        {
            **f.dataset.snapshot.model_dump(mode="json"),
            "schema_version": 2,
            "version": 2,
            "request_manifest": synthetic_request_manifest().model_dump(mode="json"),
        }
    )
    f.dataset = f.dataset.model_copy(
        update={
            "snapshot": snapshot,
            "checksum": payload_checksum(snapshot.model_dump(mode="json")),
            "dataset": f.dataset.dataset.model_copy(update={"current_version": 2}),
        }
    )


async def test_registrar_writes_all_sixty_explicit_requests_without_creating_tasks() -> None:
    f = EvaluationRunFixture()
    previous_goals, previous_blobs = dict(f.goals), dict(f.blobs)
    promote(f)
    f.goals = {}
    registered = await f.registrar.register(f.subject, f.dataset.dataset.id, 2)
    assert len(registered) == f.uploads == 60
    for case in evaluation_preset().cases:
        actual = f.blobs[registered[case.case_id].artifact_id]
        expected = case_input_for_dataset(f.dataset.snapshot, f.dataset.checksum, case)
        assert actual.content == expected.content and actual.checksum == expected.checksum
        body = json.loads(actual.content)
        assert body["profile"] == "gridcrew.m3.synthetic.case-input.v2"
        assert "case_id" not in body and "expected_facts" not in body
        assert "scenario" not in body["parameters"]
    assert all(f.blobs[key] == value for key, value in previous_blobs.items())
    assert all(registered[key] != value for key, value in previous_goals.items())
    assert await f.registrar.register(f.subject, f.dataset.dataset.id, 2) == registered
    assert f.uploads == 60


async def test_v2_registrar_cannot_reuse_legacy_goal_artifacts() -> None:
    f = EvaluationRunFixture()
    promote(f)
    with pytest.raises(InvalidMutation):
        await f.registrar.register(f.subject, f.dataset.dataset.id, 2)
    assert f.uploads == 0


def test_field_requirements_have_locations_and_no_source_values() -> None:
    f = EvaluationRunFixture()
    promote(f)
    case = next(c for c in evaluation_preset().cases if c.case_id == "file_verify-N04")
    approved = case_input_for_dataset(f.dataset.snapshot, f.dataset.checksum, case)
    value = json.loads(approved.content)
    assert value["requests"] == [{"source_index": 0}]
    manifest = approved.request_manifest
    assert manifest is not None
    assert value["request_manifest_checksum"] == request_manifest_checksum(manifest)
    declared = next(c for c in request_manifest_cases(manifest) if c.case_id == case.case_id)
    locators = declared.requests[0].locators
    assert "records.0.name" in locators and "records.1.name" in locators
    assert not any(k in approved.content.decode() for k in ("value_json", "expected_facts"))
    assert "甲" not in approved.content.decode()
    assert approved.request_binding is not None
    assert approved.request_binding.dataset_version == 2
    with pytest.raises(InvalidMutation, match="exact immutable DatasetVersion"):
        case_input_for_dataset(f.dataset.snapshot, "f" * 64, case)
