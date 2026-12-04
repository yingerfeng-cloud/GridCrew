"""Real SQL legacy rejection; pending Docker verification, not real model/IAM acceptance."""

import hashlib
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_persistence.execution import SqlExecutionFactStore
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.models import ActivityOperation, Evidence, Task
from gridcrew_persistence.runtime_policies import SqlRuntimePolicyStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context

pytestmark = pytest.mark.integration


class ClosedPorts:
    async def bound_accounts(
        self, _: AsyncSession, __: ActivityOperation, ___: Task, ____: ModelPolicyDefinition
    ) -> tuple[UUID, ...]:
        raise AssertionError("Legacy import must never reach allocation")

    async def verified_charge(
        self,
        _: AsyncSession,
        __: ModelBudgetReservation,
        ___: Evidence,
        ____: Decimal,
        *,
        additional: bool,
    ) -> BudgetGrant:
        raise AssertionError("No charges in this SQL test")


async def test_real_m2_import_cannot_reach_model_budget_allocation(context: Context) -> None:
    ctx = context
    sessions = async_sessionmaker(ctx.engine, expire_on_commit=False)
    task_id = uuid4()
    request_hash = hashlib.sha256(b"unexecuted model admission fixture").hexdigest()
    operation = ActivityOperation(
        operation_id=uuid4(),
        tenant_id=ctx.ids["tenant"],
        task_id=task_id,
        target_type="employee_release",
        target_id=ctx.ids["release"],
        operation_type="model_call",
        request_hash=request_hash,
        state="claimed",
        first_run_id="unexecuted-admission-fixture",
        attempt_count=0,
    )
    async with sessions() as session, session.begin():
        session.add(
            Task(
                id=task_id,
                tenant_id=ctx.ids["tenant"],
                organization_id=ctx.ids["organization"],
                workspace_id=ctx.ids["workspace"],
                requester_principal_id=ctx.ids["owner"],
                owner_principal_id=ctx.ids["owner"],
                employee_release_id=ctx.ids["release"],
                business_key="admission-" + task_id.hex,
                goal="SQL admission test, not executed",
                risk_level="low",
                input_manifest={},
                input_digest=request_hash,
            )
        )
        await session.flush()
        session.add(operation)
    authorization = ctx.app.state.runtime.authorization
    closed = ClosedPorts()
    admission = SqlTaskModelBudgetAdmission(
        authorization,
        ExecutionFactService(
            authorization, SqlExecutionFactStore.from_engine(ctx.engine), environment="test"
        ),
        RuntimePolicyService(authorization, SqlRuntimePolicyStore.from_engine(ctx.engine)),
        closed,
        closed,
    )
    async with sessions() as session, session.begin():
        with pytest.raises(AuthorizationDenied, match="assembled employee release"):
            await admission.verify_operation(session, operation)
