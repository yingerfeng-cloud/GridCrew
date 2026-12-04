"""Fixed work-product source closure; no model calls or running services."""

import copy

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_runtime_bindings import (
    require_runtime_case_sources,
    runtime_binding_pin,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot, EvaluationRuntimeBindingPin
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from pydantic import ValidationError

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


async def test_current_profile_binds_the_existing_claim_in_all_three_rounds() -> None:
    f = EvaluationRunSqlFixture()
    old = await f.authority.prepare(
        f.subject,
        f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()}),
    )
    current = await f.writer.create(
        f.subject,
        f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin(version=2)}),
        "review-claim-runtime-sources",
    )
    from gridcrew_persistence.evaluation_run_models import EvaluationRun
    from gridcrew_persistence.models import Task

    runs = {
        row.id: EvaluationRunSnapshot.model_validate(row.snapshot) for row in f.rows[EvaluationRun]
    }
    before, after = old, runs[current.run_id]
    claim = next(
        v.artifact
        for v in f.dataset.snapshot.fixtures
        if (v.fixture_key, v.source_version) == ("delivery.claim", 1)
    )
    original = {c.case_id: c for c in before.cases}
    changed = {"delivery_review-N02", "delivery_review-N05"}
    for case in after.cases:
        expected = original[case.case_id]
        assert case.goal_input == expected.goal_input
        if case.case_id in changed:
            assert case.sources == (*expected.sources, claim)
            assert len({r.artifact_id for r in case.sources}) == 3
            # Receipt and claim have identical bytes, but independent identities.
            assert case.sources[0].checksum == claim.checksum
            assert case.sources[0].artifact_id != claim.artifact_id
        else:
            assert case == expected
    assert len(after.cases) == 60 and len(current.tasks) == 180
    tasks = {t.id: t for t in f.rows[Task]}
    for assigned in current.tasks:
        manifest = TaskAgentInputManifest.model_validate(tasks[assigned.task_id].input_manifest)
        assert manifest.sources == next(
            c.sources for c in after.cases if c.case_id == assigned.case_id
        )
    assert f.uploads == 0
    require_runtime_case_sources(after, f.dataset.snapshot)


@pytest.mark.parametrize("change", ["wrong_profile", "wrong_checksum", "caller_mapping"])
def test_current_profile_rejects_substituted_pins_and_caller_sources(change: str) -> None:
    body = runtime_binding_pin(version=2).model_dump(mode="json")
    old = runtime_binding_pin()
    if change == "wrong_profile":
        body["profile_key"] = old.profile_key
    elif change == "wrong_checksum":
        body["checksum"] = old.checksum
    else:
        body["case_sources"] = {"delivery_review-N02": []}
    with pytest.raises(ValidationError):
        EvaluationRuntimeBindingPin.model_validate(body)


async def test_current_profile_rejects_a_resealed_receipt_claim_identity_swap() -> None:
    f = EvaluationRunSqlFixture()
    receipt = await f.writer.create(
        f.subject,
        f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin(version=2)}),
        "claim-identity-substitution",
    )
    from gridcrew_persistence.evaluation_run_models import EvaluationRun

    row = next(row for row in f.rows[EvaluationRun] if row.id == receipt.run_id)
    body = copy.deepcopy(row.snapshot)
    case = next(c for c in body["cases"] if c["case_id"] == "delivery_review-N02")
    # Keep all hashes and valid DTO shape; swap the two genuine, distinct IDs.
    case["sources"][0], case["sources"][-1] = case["sources"][-1], case["sources"][0]
    snapshot = EvaluationRunSnapshot.model_validate(body)
    with pytest.raises(InvalidMutation, match="sources differ"):
        require_runtime_case_sources(snapshot, f.dataset.snapshot)
