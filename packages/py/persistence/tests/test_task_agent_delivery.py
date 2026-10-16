"""Full completed-plan reads use actual Skill/Tool/Artifact graphs; native/SQL/blob are doubles."""

from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactStorageUnavailable
from gridcrew_contracts.model_execution import ModelExecutionProofRejected
from gridcrew_contracts.platform_skills import FileVerificationOutput
from gridcrew_persistence.capability_result_models import SkillRunResult
from gridcrew_persistence.models import ArtifactEvidenceLink

from tests.fixtures.m3_delivery import delivery_fixture


@pytest.mark.parametrize("multiple", [False, True])
async def test_complete_delivery_reads_actual_outputs_after_capability_native_phase_closed(
    monkeypatch: pytest.MonkeyPatch,
    multiple: bool,
) -> None:
    d = await delivery_fixture(monkeypatch, multiple=multiple)
    before = {model: len(rows) for model, rows in d.f.f.f.rows.items()}
    outputs = await d.f.outputs.read_delivery(d.request)
    assert set(outputs) == {s.step_key for s in d.request.plan.steps}
    assert all(isinstance(v, FileVerificationOutput) for v in outputs.values())
    assert d.native.calls > 0
    assert {model: len(rows) for model, rows in d.f.f.f.rows.items()} == before
    with pytest.raises(ModelExecutionProofRejected):
        await d.f.outputs.read_result(d.f.f.f.request, d.request.receipts[-1])


@pytest.mark.parametrize(
    "change", ["native", "receipt", "output", "link", "permission", "missing_proof"]
)
async def test_delivery_needs_current_native_whole_plan_and_actual_result_graph(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    d = await delivery_fixture(monkeypatch)
    if change == "native":
        d.native.denied = True
    elif change == "receipt":
        altered = d.request.receipts[0].model_copy(update={"execution_id": uuid4()})
        d.request = d.request.model_copy(update={"receipts": (altered,)})
        # Even a native transport boundary returning this envelope cannot invent the SQL result.
        d.native.expected = d.request
    elif change == "output":
        r = d.request.receipts[0]
        v = d.f.store.versions[r.output.artifact_id, r.output.artifact_version]
        d.f.blobs.data[v.object_key] = b"changed", "application/json"
    elif change == "link":
        d.f.f.f.rows[ArtifactEvidenceLink][-1].status = "revoked"
    elif change == "permission":
        d.f.f.f.f.original_grants = (d.f.f.f.f.original_policy,)
    else:
        d.f.outputs._delivery = None
    with pytest.raises(
        (
            InvalidMutation,
            AuthorizationDenied,
            ModelExecutionProofRejected,
            ArtifactStorageUnavailable,
        )
    ):
        await d.f.outputs.read_delivery(d.request)


@pytest.mark.parametrize("change", ["link", "permission", "artifact"])
async def test_later_result_read_cannot_leave_earlier_completed_result_permission_stale(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    d = await delivery_fixture(monkeypatch, multiple=True)
    first = d.request.receipts[0]
    first_row = next(r for r in d.f.f.f.rows[SkillRunResult] if r.id == first.execution_id)
    original = d.f.outputs._read
    count = 0

    async def read(*args: object, **kwargs: object) -> object:
        nonlocal count
        value = await original(*args, **kwargs)  # type: ignore[arg-type]
        count += 1
        if count == 2:
            if change == "link":
                next(
                    r for r in d.f.f.f.rows[ArtifactEvidenceLink] if r.id == first_row.link_id
                ).status = "revoked"
            elif change == "permission":
                d.f.f.f.f.original_grants = (d.f.f.f.f.original_policy,)
            else:
                artifact = d.f.store.artifacts[first.output.artifact_id]
                d.f.store.artifacts[artifact.id] = replace(artifact, status="disabled")
        return value

    monkeypatch.setattr(d.f.outputs, "_read", read)
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await d.f.outputs.read_delivery(d.request)


async def test_final_model_source_recheck_cannot_leave_prior_artifact_link_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture(monkeypatch, multiple=True)
    assert d.f.outputs._delivery is not None
    reader = d.f.outputs._delivery
    read, source = d.f.outputs._read, reader.read_checked
    completed = 0

    async def read_result(*args: object, **kwargs: object) -> object:
        nonlocal completed
        value = await read(*args, **kwargs)  # type: ignore[arg-type]
        completed += 1
        return value

    async def change(*args: object) -> object:
        value = await source(*args)  # type: ignore[arg-type]
        if completed == 2:
            row = next(
                r
                for r in d.f.f.f.rows[SkillRunResult]
                if r.id == d.request.receipts[0].execution_id
            )
            next(
                r for r in d.f.f.f.rows[ArtifactEvidenceLink] if r.id == row.link_id
            ).status = "revoked"
        return value

    monkeypatch.setattr(d.f.outputs, "_read", read_result)
    monkeypatch.setattr(reader, "read_checked", change)
    with pytest.raises(InvalidMutation, match="link was revoked"):
        await d.f.outputs.read_delivery(d.request)
