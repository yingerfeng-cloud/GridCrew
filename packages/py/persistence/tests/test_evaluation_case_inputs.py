"""Concrete input registration writer with explicit SQL and immutable source metadata doubles."""

from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import ActorContext, IdempotencyConflict, InvalidMutation
from gridcrew_persistence.evaluation_case_inputs import SqlEvaluationCaseInputs
from gridcrew_persistence.evaluation_run_models import EvaluationCaseInput
from gridcrew_persistence.models import ArtifactVersion
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


async def context(f: EvaluationRunSqlFixture) -> ActorContext:
    source = await f.authority.prepare(f.subject, f.request_run)
    return source.context


async def test_registration_binds_actual_dataset_artifact_version_and_preserves_original() -> None:
    f = EvaluationRunSqlFixture()
    ctx = await context(f)
    store = SqlEvaluationCaseInputs(cast(async_sessionmaker[AsyncSession], f))
    key = next(iter(f.goals))
    first = await store.save(ctx, f.dataset, key, f.goals[key])
    assert await store.save(ctx, f.dataset, key, f.goals[key]) == first
    assert len(f.rows[EvaluationCaseInput]) == 1
    assert await store.bindings(ctx.tenant_id, f.dataset.dataset.id, 1) == {key: first}


@pytest.mark.parametrize("change", ["checksum", "version", "scope", "unknown_case"])
async def test_invalid_case_input_cannot_be_registered(change: str) -> None:
    f = EvaluationRunSqlFixture()
    ctx = await context(f)
    key = next(iter(f.goals))
    ref = f.goals[key]
    if change == "checksum":
        ref = ref.model_copy(update={"checksum": "f" * 64})
    elif change == "version":
        ref = ref.model_copy(update={"artifact_version": 2})
    elif change == "scope":
        target = next(v for v in f.rows[ArtifactVersion] if v.artifact_id == ref.artifact_id)
        target.tenant_id = uuid4()
    else:
        key = "not-a-case"
    store = SqlEvaluationCaseInputs(cast(async_sessionmaker[AsyncSession], f))
    with pytest.raises(InvalidMutation):
        await store.save(ctx, f.dataset, key, ref)
    assert not f.rows.get(EvaluationCaseInput)


async def test_tampered_existing_reference_is_not_overwritten() -> None:
    f = EvaluationRunSqlFixture()
    ctx = await context(f)
    key = next(iter(f.goals))
    ref = f.goals[key]
    store = SqlEvaluationCaseInputs(cast(async_sessionmaker[AsyncSession], f))
    await store.save(ctx, f.dataset, key, ref)
    f.rows[EvaluationCaseInput][0].artifact_id = uuid4()
    with pytest.raises(IdempotencyConflict):
        await store.save(ctx, f.dataset, key, ref)
