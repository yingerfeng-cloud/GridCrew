"""Prepared PostgreSQL dataset constraints; not run while Docker verification is deferred."""

import json
from uuid import uuid4

import pytest
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    VerifiedEvaluationFixture,
)
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context

pytestmark = pytest.mark.integration


async def test_dataset_commit_requires_all_real_fixture_rows(context: Context) -> None:
    from datetime import UTC, datetime

    ctx, dataset_id = context, uuid4()
    fixtures = tuple(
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
        dataset_id=dataset_id,
        tenant_id=ctx.ids["tenant"],
        organization_id=ctx.ids["organization"],
        workspace_id=ctx.ids["workspace"],
        version=1,
        preset_checksum=PRESET_CHECKSUM,
        fixtures=fixtures,
    )
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        with pytest.raises(DBAPIError, match="all twenty"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO evaluation_datasets (id,tenant_id,organization_id,"
                        "workspace_id,"
                        "owner_principal_id,business_key,name,status,current_version) VALUES "
                        "(:id,:tenant,:org,:workspace,:owner,:key,'SQL fixture','active',1)"
                    ),
                    {
                        "id": dataset_id,
                        "tenant": ctx.ids["tenant"],
                        "org": ctx.ids["organization"],
                        "workspace": ctx.ids["workspace"],
                        "owner": ctx.ids["owner"],
                        "key": "sql-dataset-" + dataset_id.hex,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO dataset_versions (tenant_id,dataset_id,version,snapshot,"
                        "checksum,created_by,created_at) VALUES "
                        "(:tenant,:id,1,CAST(:body AS jsonb),:sha,:owner,now())"
                    ),
                    {
                        "tenant": ctx.ids["tenant"],
                        "id": dataset_id,
                        "body": json.dumps(snapshot.model_dump(mode="json")),
                        "sha": "a" * 64,
                        "owner": ctx.ids["owner"],
                    },
                )
                await connection.execute(text("SET CONSTRAINTS trg_dataset_count_guard IMMEDIATE"))
        await transaction.rollback()
