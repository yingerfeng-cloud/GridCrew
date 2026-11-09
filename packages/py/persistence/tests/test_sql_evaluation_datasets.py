"""Dataset transactional composition with explicit session double; no native FK proof."""

from datetime import UTC, datetime
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import ActorContext, MutationMetadata
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.platform import VersionConflict
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_datasets import (
    CreateEvaluationDataset,
    EvaluationDatasetSnapshot,
    EvaluationFixtureBinding,
    VerifiedEvaluationFixture,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_dataset_models import (
    DatasetFixture,
    EvaluationDataset,
)
from gridcrew_persistence.evaluation_datasets import SqlEvaluationDatasetStore
from gridcrew_persistence.models import OutboxEvent
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from packages.py.persistence.tests.test_sql_source_registrations import Session
from packages.py.persistence.tests.test_sql_source_registrations import fixture as source_fixture


def fixture() -> tuple[
    Session,
    SqlEvaluationDatasetStore,
    ActorContext,
    EvaluationDatasetSnapshot,
    CreateEvaluationDataset,
    MutationMetadata,
]:
    session = Session()
    _, _, context, _, artifact, _ = source_fixture()
    bindings = tuple(
        VerifiedEvaluationFixture(
            fixture_key=f.fixture_key,
            source_version=f.version,
            source_registration_id=uuid4(),
            artifact=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=f.checksum),
            evidence_id=uuid4(),
            source_read_id=uuid4(),
            checksum=f.checksum,
            size_bytes=f.byte_length,
            media_type=f.media_type,
            data_time=datetime.now(UTC),
        )
        for f in evaluation_preset().fixtures
    )
    snapshot = EvaluationDatasetSnapshot(
        dataset_id=uuid4(),
        tenant_id=context.tenant_id,
        organization_id=artifact.organization_id,
        workspace_id=artifact.workspace_id,
        version=1,
        preset_checksum=PRESET_CHECKSUM,
        fixtures=bindings,
    )
    request = CreateEvaluationDataset(
        workspace_id=artifact.workspace_id,
        business_key="fixture.dataset",
        name="Fixture",
        fixtures=tuple(
            EvaluationFixtureBinding(
                fixture_key=b.fixture_key,
                source_version=b.source_version,
                source_registration_id=b.source_registration_id,
            )
            for b in bindings
        ),
    )
    return (
        session,
        SqlEvaluationDatasetStore(cast(async_sessionmaker[AsyncSession], session)),
        context,
        snapshot,
        request,
        MutationMetadata("evaluation:manage", "software-key", "a" * 64, ()),
    )


async def test_stable_object_version_twenty_references_and_change_log_are_atomic() -> None:
    session, store, context, snapshot, request, metadata = fixture()
    result = await store.save(context, snapshot, metadata, request, 0)
    assert len([r for r in session.added if isinstance(r, DatasetFixture)]) == 20
    assert len(session.added) == 24  # Root/version/20 concrete references/Audit/Outbox.
    assert result.snapshot == snapshot and result.checksum == payload_checksum(
        snapshot.model_dump(mode="json")
    )
    assert result.snapshot.qualification == "registered_sources_runtime_validation_pending"
    assert "content_utf8" not in str(result.model_dump())


async def test_retry_replays_original_id_without_creating_new_version_or_references() -> None:
    session, store, context, snapshot, request, metadata = fixture()
    first = await store.save(context, snapshot, metadata, request, 0)
    repeated = await store.save(
        context, snapshot.model_copy(update={"dataset_id": uuid4()}), metadata, request, 0
    )
    assert repeated == first and len(session.added) == 24


async def test_append_checks_original_current_version_before_writing() -> None:
    session, store, context, snapshot, request, metadata = fixture()
    first = await store.save(context, snapshot, metadata, request, 0)
    del session.rows[OutboxEvent]
    parent = session.rows[EvaluationDataset]
    parent.current_version = 3
    with pytest.raises(VersionConflict):
        await store.save(context, snapshot.model_copy(update={"version": 2}), metadata, None, 1)
    assert len(session.added) == 24 and first.snapshot.version == 1


async def test_append_preserves_old_snapshot_and_advances_the_same_dataset_identity() -> None:
    session, store, context, snapshot, request, metadata = fixture()
    first = await store.save(context, snapshot, metadata, request, 0)
    del session.rows[OutboxEvent]
    updated = await store.save(
        context,
        snapshot.model_copy(update={"version": 2}),
        MutationMetadata("evaluation:manage", "second-key", "b" * 64, ()),
        None,
        1,
    )
    assert updated.dataset.id == first.dataset.id and updated.dataset.current_version == 2
    assert updated.snapshot.version == 2 and first.snapshot.version == 1
    assert len([r for r in session.added if isinstance(r, DatasetFixture)]) == 40
