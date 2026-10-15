"""Actual run-source authorization/corpus logic with explicit service and storage doubles."""

import json
from dataclasses import replace
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.model_input_exports import case_input_payload

from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


async def test_run_sources_cover_all_cases_and_read_bytes_as_exact_isolated_actor() -> None:
    f = EvaluationRunFixture()
    source = await f.authority.prepare(f.subject, f.request_run)
    assert len(source.cases) == 60 and {c.case_id for c in source.cases} == {
        c.case_id for c in evaluation_preset().cases
    }
    assert f.reads == 80 and f.uploads == 0
    actions = [r["request"].action for r in f.auth_calls]
    assert actions == ["evaluation:run", "task:create", "evaluation:run", "task:create"]
    assert all(r["request"].scope.workspace_id == f.workspace.id for r in f.auth_calls)
    assert "expected_disposition" not in json.dumps(
        [c.model_dump(mode="json") for c in source.cases]
    )


async def test_run_permission_checks_use_current_owner_instead_of_frozen_snapshot_owner() -> None:
    f = EvaluationRunFixture()
    old = f.inspection.qualified
    assert old is not None
    current_owner = uuid4()
    f.inspection = replace(
        f.inspection,
        qualified=replace(old, record=replace(old.record, owner_principal_id=current_owner)),
    )
    source = await f.authority.prepare(f.subject, f.request_run)
    assert source.owner_principal_id == current_owner
    assert all(call["resource"].owner_principal_id == current_owner for call in f.auth_calls)


@pytest.mark.parametrize(
    "change",
    [
        "run_permission",
        "task_permission",
        "candidate",
        "inputs",
        "bytes",
        "scope",
        "actor",
        "revoke_during_read",
    ],
)
async def test_run_source_rejection_performs_no_uploads_or_execution_writes(change: str) -> None:
    f = EvaluationRunFixture()
    if change == "run_permission":
        f.denied_actions.add("evaluation:run")
    elif change == "task_permission":
        f.denied_actions.add("task:create")
    elif change == "candidate":
        f.request_run = f.request_run.model_copy(update={"candidate_checksum": "f" * 64})
    elif change == "inputs":
        f.goals.pop(next(iter(f.goals)))
    elif change == "bytes":
        ref = next(iter(f.goals.values()))
        f.blobs[ref.artifact_id] = replace(f.blobs[ref.artifact_id], content=b"tampered")
    elif change == "scope":
        f.bad_scope = True
    elif change == "actor":
        f.actor_denied = True
    else:
        f.revoke_after_reads = 30
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await f.authority.prepare(f.subject, f.request_run)
    assert f.uploads == 0


async def test_case_input_registration_materializes_input_only_bytes_and_is_repeatable() -> None:
    f = EvaluationRunFixture()
    f.goals = {}
    first = await f.registrar.register(f.subject, f.dataset.dataset.id, 1)
    assert len(first) == 60 and f.uploads == 60
    for case in evaluation_preset().cases:
        ref = first[case.case_id]
        assert f.blobs[ref.artifact_id].content == case_input_payload(case).content
        body = json.loads(f.blobs[ref.artifact_id].content)
        assert set(body) == {"profile", "preset_checksum", "goal", "parameters"}
    second = await f.registrar.register(f.subject, f.dataset.dataset.id, 1)
    assert first == second and f.uploads == 60


async def test_dataset_read_or_manage_does_not_grant_execution() -> None:
    f = EvaluationRunFixture()
    f.denied_actions.add("evaluation:run")
    assert len(await f.registrar.register(f.subject, f.dataset.dataset.id, 1)) == 60
    with pytest.raises(AuthorizationDenied):
        await f.authority.prepare(f.subject, f.request_run)


async def test_registration_denied_before_any_artifact_write() -> None:
    f = EvaluationRunFixture()
    f.goals = {}
    f.denied_actions.add("evaluation:manage")
    with pytest.raises(AuthorizationDenied):
        await f.registrar.register(f.subject, f.dataset.dataset.id, 1)
    assert not f.goals and f.uploads == 0
