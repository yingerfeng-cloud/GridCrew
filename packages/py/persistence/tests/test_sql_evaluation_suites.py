"""Suite transactional composition with session doubles; native constraints remain NOT RUN."""

from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import ActorContext, InvalidMutation, MutationMetadata
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.platform import VersionConflict
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.evaluation_suites import (
    CreateEvaluationSuite,
    DatasetVersionReference,
    EvaluationSuiteDefinition,
    EvaluationSuiteSnapshot,
)
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, ModelPolicyDefinition
from gridcrew_persistence.evaluation_suite_models import (
    EvaluationSuite,
    SuiteEnvironment,
    SuiteVersion,
)
from gridcrew_persistence.evaluation_suites import SqlEvaluationSuiteStore, version_view
from gridcrew_persistence.models import OutboxEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.py.persistence.tests.test_sql_evaluation_datasets import fixture as dataset_fixture
from packages.py.persistence.tests.test_sql_source_registrations import Session


def fixture() -> tuple[
    Session,
    SqlEvaluationSuiteStore,
    ActorContext,
    EvaluationSuiteSnapshot,
    CreateEvaluationSuite,
    MutationMetadata,
]:
    session, _, context, dataset, _, metadata = dataset_fixture()
    scope = AssetScopeContract(
        tenant_id=dataset.tenant_id,
        organization_id=dataset.organization_id,
        workspace_id=dataset.workspace_id,
    )
    model = AssetVersionContract(
        kind="model_policy", object_id=uuid4(), scope=scope, version=1, checksum="a" * 64
    )
    definition = EvaluationSuiteDefinition(
        dataset=DatasetVersionReference(
            dataset_id=dataset.dataset_id, version=1, checksum="b" * 64
        ),
        candidate_position_key="file_verify",
        model_policy=model,
        autonomy_policy=model.model_copy(update={"kind": "autonomy_policy", "object_id": uuid4()}),
        environments=(
            model.model_copy(update={"kind": "connector_environment", "object_id": uuid4()}),
        ),
    )
    snapshot = EvaluationSuiteSnapshot(
        suite_id=uuid4(),
        tenant_id=scope.tenant_id,
        organization_id=dataset.organization_id,
        workspace_id=dataset.workspace_id,
        version=1,
        definition=definition,
        model_settings=ModelPolicyDefinition(name="Model"),
        autonomy_settings=AutonomyPolicyDefinition(name="Autonomy"),
        rules=evaluation_rules(),
    )
    request = CreateEvaluationSuite(
        workspace_id=dataset.workspace_id,
        business_key="fixture.suite",
        name="Fixture suite",
        definition=definition,
    )
    return (
        session,
        SqlEvaluationSuiteStore(cast(async_sessionmaker[AsyncSession], session)),
        context,
        snapshot,
        request,
        metadata,
    )


async def test_suite_version_concrete_references_audit_and_outbox_are_atomic() -> None:
    session, store, context, snapshot, request, metadata = fixture()
    first = await store.save(context, snapshot, metadata, request, 0)
    assert len(session.added) == 5  # Object/version/environment/Audit/Outbox.
    assert len([r for r in session.added if isinstance(r, SuiteEnvironment)]) == 1
    assert first.snapshot == snapshot
    retry = await store.save(
        context, snapshot.model_copy(update={"suite_id": uuid4()}), metadata, request, 0
    )
    assert retry == first and len(session.added) == 5


async def test_stale_append_is_rejected_and_old_snapshot_is_preserved() -> None:
    session, store, context, snapshot, request, metadata = fixture()
    first = await store.save(context, snapshot, metadata, request, 0)
    del session.rows[OutboxEvent]
    parent = session.rows[EvaluationSuite]
    parent.current_version = 3
    with pytest.raises(VersionConflict):
        await store.save(context, snapshot.model_copy(update={"version": 2}), metadata, None, 1)
    assert len(session.added) == 5 and first.snapshot.version == 1


async def test_read_rejects_relational_reference_that_differs_from_snapshot() -> None:
    session, store, context, snapshot, request, metadata = fixture()
    await store.save(context, snapshot, metadata, request, 0)
    row = session.rows[SuiteVersion]
    row.dataset_version = 2
    with pytest.raises(InvalidMutation):
        version_view(session.rows[EvaluationSuite], row)
