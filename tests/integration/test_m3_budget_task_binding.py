"""Pending actual SQL accounting constraints; no model/evaluation/subject authority proof.

Docker verification is deferred by the user. These cases have not run in this batch.
"""

from decimal import Decimal
from uuid import uuid4

import pytest
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import Task
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker

from tests.integration.test_m3_model_budget import (
    isolated_budget_database as isolated_budget_database,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context

pytestmark = pytest.mark.integration


async def test_task_round_binding_uses_real_fk_and_cannot_be_reassigned_or_deleted(
    context: Context,
) -> None:
    ctx = context
    tenant, task_id = ctx.ids["tenant"], uuid4()
    sessions = async_sessionmaker(ctx.engine, expire_on_commit=False)
    async with sessions() as session, session.begin():
        session.add(
            ModelBudgetPool(
                profile_key="m3-acceptance-v1", tenant_id=tenant, created_by=ctx.ids["owner"]
            )
        )
        session.add(
            Task(
                id=task_id,
                tenant_id=tenant,
                organization_id=ctx.ids["organization"],
                workspace_id=ctx.ids["workspace"],
                requester_principal_id=ctx.ids["owner"],
                owner_principal_id=ctx.ids["owner"],
                employee_release_id=ctx.ids["release"],
                business_key="binding-" + task_id.hex,
                goal="Unexecuted SQL bookkeeping fixture",
                risk_level="low",
                input_manifest={},
                input_digest="a" * 64,
            )
        )
        await session.flush()
        round_id, wrong_kind = uuid4(), uuid4()
        session.add_all(
            [
                ModelBudgetAccount(
                    id=round_id,
                    tenant_id=tenant,
                    profile_key="m3-acceptance-v1",
                    kind="round",
                    bucket_key="existing-sql-round",
                    limit_amount=Decimal("30"),
                    held_amount=Decimal("0"),
                    settled_amount=Decimal("0"),
                ),
                ModelBudgetAccount(
                    id=wrong_kind,
                    tenant_id=tenant,
                    profile_key="m3-acceptance-v1",
                    kind="task",
                    bucket_key=f"task:{task_id}",
                    limit_amount=Decimal("1"),
                    held_amount=Decimal("0"),
                    settled_amount=Decimal("0"),
                ),
            ]
        )
        await session.flush()
        for round_account, creator in [
            (wrong_kind, ctx.ids["owner"]),
            (round_id, ctx.other["owner"]),
            (uuid4(), ctx.ids["owner"]),
        ]:
            with pytest.raises(DBAPIError):
                async with session.begin_nested():
                    session.add(
                        ModelBudgetTaskBinding(
                            tenant_id=tenant,
                            task_id=task_id,
                            profile_key="m3-acceptance-v1",
                            round_account_id=round_account,
                            created_by=creator,
                        )
                    )
                    await session.flush()
        session.add(
            ModelBudgetTaskBinding(
                tenant_id=tenant,
                task_id=task_id,
                profile_key="m3-acceptance-v1",
                round_account_id=round_id,
                created_by=ctx.ids["owner"],
            )
        )
        await session.flush()
        for statement in [
            "UPDATE model_budget_task_bindings SET round_account_id=:round WHERE task_id=:task",
            "DELETE FROM model_budget_task_bindings WHERE task_id=:task",
        ]:
            with pytest.raises(DBAPIError, match="immutable"):
                async with session.begin_nested():
                    await session.execute(text(statement), {"round": wrong_kind, "task": task_id})
    async with sessions() as session:
        row = await session.get(ModelBudgetTaskBinding, (tenant, task_id))
        assert row is not None and row.round_account_id == round_id
    # The seeded M2 release is only a structural SQL parent; it is not model execution eligible.
