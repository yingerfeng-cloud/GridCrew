"""Prepared native suite rejection; NOT RUN while Docker verification is deferred."""

import json
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context

pytestmark = pytest.mark.integration


async def test_suite_cannot_register_client_claimed_pass_without_exact_rules(
    context: Context,
) -> None:
    ctx, identity = context, uuid4()
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        with pytest.raises(DBAPIError, match="suite identity, rules or exact policy/dataset"):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO evaluation_suites (id,tenant_id,organization_id,workspace_id,"
                        "owner_principal_id,business_key,name,status,current_version) VALUES "
                        "(:id,:tenant,:org,:workspace,:owner,:key,'SQL suite','active',1)"
                    ),
                    {
                        "id": identity,
                        "tenant": ctx.ids["tenant"],
                        "org": ctx.ids["organization"],
                        "workspace": ctx.ids["workspace"],
                        "owner": ctx.ids["owner"],
                        "key": "sql-suite-" + identity.hex,
                    },
                )
                await connection.execute(
                    text(
                        "INSERT INTO suite_versions (tenant_id,suite_id,version,dataset_id,"
                        "dataset_version,model_policy_id,model_policy_version,autonomy_policy_id,"
                        "autonomy_policy_version,snapshot,checksum,created_by,created_at) VALUES "
                        "(:tenant,:id,1,:dataset,1,:model,1,:autonomy,1,"
                        "CAST(:body AS jsonb),:sha,:owner,now())"
                    ),
                    {
                        "tenant": ctx.ids["tenant"],
                        "id": identity,
                        "dataset": uuid4(),
                        "model": uuid4(),
                        "autonomy": uuid4(),
                        "sha": "a" * 64,
                        "owner": ctx.ids["owner"],
                        "body": json.dumps({"passed": True}),
                    },
                )
        await transaction.rollback()
