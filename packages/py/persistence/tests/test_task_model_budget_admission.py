"""Admission software composition with SQL/auth/qualification doubles; no live IAM proof."""

from collections.abc import Iterator
from decimal import Decimal, localcontext
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    InvalidMutation,
)
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.policy import AuthorizationService
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.runtime_policies import (
    BudgetLimits,
    ModelPolicyDefinition,
    RuntimePolicySnapshot,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.release_use import ReleasePurpose
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_admission import SqlTaskModelBudgetAdmission
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetReservation
from gridcrew_persistence.models import ActivityOperation, Evidence, Principal, Task
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_assembly_snapshot import snapshot


class Auth:
    def __init__(self) -> None:
        self.denied = False
        self.calls: list[dict[str, object]] = []

    async def authorize(self, **args: object) -> tuple[ActorContext, AuthorizationDecision]:
        self.calls.append(args)
        return ActorContext(
            cast(UUID, args["principal_id"]),
            cast(ActorType, args["actor_type"]),
            AuthenticationMethod.TRUSTED_SYSTEM,
            cast(UUID, args["tenant_id"]),
            uuid4(),
            correlation_id="unit",
            trace_id="a" * 32,
        ), AuthorizationDecision(not self.denied, ("unit-role:1",), "unit")


class Allocation:
    def __init__(self, accounts: tuple[ModelBudgetAccount, ...]) -> None:
        self.accounts, self.calls = accounts, 0

    async def bound_accounts(
        self, _: AsyncSession, __: ActivityOperation, ___: Task, ____: ModelPolicyDefinition
    ) -> tuple[UUID, ...]:
        self.calls += 1
        return tuple(a.id for a in self.accounts)


class Charges:
    def __init__(self) -> None:
        self.calls = 0

    async def verified_charge(
        self,
        _: AsyncSession,
        __: ModelBudgetReservation,
        ___: Evidence,
        ____: Decimal,
        *,
        additional: bool,
    ) -> BudgetGrant:
        self.calls += 1
        raise AuthorizationDenied("real receipt verification unavailable in this software fixture")


class Fixture:
    def __init__(self) -> None:
        value = snapshot()
        self.tenant = UUID(value["scope"]["tenant_id"])
        self.actor = uuid4()
        self.requester = uuid4()
        self.workspace = uuid4()
        self.policy = ModelPolicyDefinition(
            name="software policy",
            budgets=BudgetLimits(total=500000000, daily=12345678, round=10000000, task=1000000),
        )
        reference = value["content"]["model_policy"]
        typed = RuntimePolicySnapshot(
            kind="model_policy",
            scope=value["scope"],
            object_id=reference["object_id"],
            version=1,
            definition=self.policy,
        )
        self.version = RuntimePolicyVersionRecord(
            typed, payload_checksum(typed.model_dump(mode="json"))
        )
        reference["checksum"] = self.version.checksum
        value["dependency_checksum"] = payload_checksum(value["dependency_manifest"])
        self.release = SimpleNamespace(
            id=uuid4(),
            digital_employee_id=UUID(value["employee_id"]),
            source_kind="assembly",
            snapshot=value,
            checksum=payload_checksum(value),
        )
        self.task = Task(
            id=uuid4(),
            tenant_id=self.tenant,
            organization_id=UUID(value["scope"]["organization_id"]),
            workspace_id=self.workspace,
            employee_release_id=self.release.id,
            requester_principal_id=self.requester,
            owner_principal_id=self.requester,
        )
        self.operation = ActivityOperation(
            operation_id=uuid4(),
            tenant_id=self.tenant,
            task_id=self.task.id,
            target_id=self.release.id,
            target_type="employee_release",
            operation_type="model_call",
        )
        self.employee = SimpleNamespace(id=self.release.digital_employee_id, principal_id=uuid4())
        self.evaluation = SimpleNamespace(id=uuid4(), principal_id=self.actor)
        self.task.input_manifest = TaskAgentInputManifest(
            purpose="evaluation",
            employee_id=self.employee.id,
            execution_principal_id=self.actor,
            evaluation_context_id=self.evaluation.id,
            goal_input=PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="e" * 64),
        ).model_dump(mode="json")
        self.rows: Iterator[object] = iter(
            (self.task, self.release, self.employee, self.evaluation)
        )
        self.auth = Auth()
        self.charges = Charges()
        self.allocation = Allocation(
            tuple(
                ModelBudgetAccount(
                    id=uuid4(), tenant_id=self.tenant, kind=kind, limit_amount=amount
                )
                for kind, amount in {
                    "total": Decimal("500"),
                    "daily": Decimal("12.345678"),
                    "round": Decimal("10"),
                    "task": Decimal("1"),
                }.items()
            )
        )
        self.qualification_calls: list[dict[str, object]] = []
        self.parent_status = "active"
        self.admission = SqlTaskModelBudgetAdmission(
            cast(AuthorizationService, self.auth),
            cast(ExecutionFactService, self),
            cast(RuntimePolicyService, self),
            self.allocation,
            self.charges,
        )

    async def scalar(self, _: object) -> object:
        return next(self.rows)

    async def get(self, _: object, identity: UUID) -> Principal:
        return Principal(
            id=identity,
            actor_type="human"
            if identity == self.requester
            else "digital_employee"
            if identity == self.employee.principal_id
            else "service",
        )

    async def scalars(self, _: object) -> SimpleNamespace:
        return SimpleNamespace(all=lambda: self.allocation.accounts)

    async def resolve_employee_release(self, *_: object, **kwargs: object) -> SimpleNamespace:
        self.qualification_calls.append(kwargs)
        return SimpleNamespace(checksum=self.release.checksum)

    async def get_object(self, *_: object) -> SimpleNamespace:
        return SimpleNamespace(status=self.parent_status, owner_principal_id=self.requester)

    async def get_version(self, *_: object) -> RuntimePolicyVersionRecord:
        return self.version


async def test_server_derived_isolated_identity_and_exact_policy_caps() -> None:
    f = Fixture()
    grant = await f.admission.verify_operation(cast(AsyncSession, f), f.operation)
    assert grant.context.principal_id == f.actor
    assert f.qualification_calls[0]["purpose"] is ReleasePurpose.EVALUATION
    assert f.qualification_calls[0]["evaluation_context_id"] == f.evaluation.id
    assert f.auth.calls[0]["principal_id"] == f.requester
    assert grant.policy_versions == ("unit-role:1",)
    assert f.allocation.calls == 1


async def test_acceptance_import_never_reaches_budget_or_model_authorization() -> None:
    f = Fixture()
    f.release.source_kind = "acceptance_import"
    with pytest.raises(AuthorizationDenied):
        await f.admission.verify_operation(cast(AsyncSession, f), f.operation)
    assert not f.auth.calls and not f.allocation.calls


async def test_requester_permission_withdrawal_precedes_qualification_and_allocation() -> None:
    f = Fixture()
    f.auth.denied = True
    with pytest.raises(AuthorizationDenied):
        await f.admission.verify_operation(cast(AsyncSession, f), f.operation)
    assert not f.qualification_calls and not f.allocation.calls


async def test_disabled_or_different_policy_never_allocates_budget() -> None:
    f = Fixture()
    f.parent_status = "disabled"
    with pytest.raises(AuthorizationDenied):
        await f.admission.verify_operation(cast(AsyncSession, f), f.operation)
    assert not f.allocation.calls


async def test_formal_task_forwards_formal_qualification_without_isolated_context() -> None:
    f = Fixture()
    original = TaskAgentInputManifest.model_validate(f.task.input_manifest)
    f.task.input_manifest = original.model_copy(
        update={
            "purpose": "formal",
            "execution_principal_id": f.employee.principal_id,
            "evaluation_context_id": None,
        }
    ).model_dump(mode="json")
    f.rows = iter((f.task, f.release, f.employee, None))
    grant = await f.admission.verify_operation(cast(AsyncSession, f), f.operation)
    assert grant.context.principal_id == f.employee.principal_id
    assert f.qualification_calls[0]["purpose"] is ReleasePurpose.FORMAL
    assert f.qualification_calls[0]["evaluation_context_id"] is None
    assert f.qualification_calls[0]["task_id"] == f.task.id


async def test_isolated_assignment_cannot_promote_a_formal_manifest() -> None:
    f = Fixture()
    original = TaskAgentInputManifest.model_validate(f.task.input_manifest)
    f.task.input_manifest = original.model_copy(
        update={
            "purpose": "formal",
            "execution_principal_id": f.employee.principal_id,
            "evaluation_context_id": None,
        }
    ).model_dump(mode="json")
    with pytest.raises(AuthorizationDenied, match="borrow"):
        await f.admission.verify_operation(cast(AsyncSession, f), f.operation)
    assert not f.qualification_calls and not f.allocation.calls


async def test_different_policy_checksum_rejects_before_account_allocation() -> None:
    f = Fixture()
    changed = f.version.snapshot.model_copy(
        update={"definition": ModelPolicyDefinition(name="different policy")}
    )
    f.version = RuntimePolicyVersionRecord(
        changed, payload_checksum(changed.model_dump(mode="json"))
    )
    with pytest.raises(AuthorizationDenied):
        await f.admission.verify_operation(cast(AsyncSession, f), f.operation)
    assert not f.allocation.calls


async def test_invalid_assembly_does_not_echo_the_pydantic_payload() -> None:
    f = Fixture()
    f.release.snapshot["schema_version"] = 1
    with pytest.raises(InvalidMutation, match="Qualified assembly cannot be parsed"):
        await f.admission.verify_operation(cast(AsyncSession, f), f.operation)
    assert not f.allocation.calls


async def test_policy_caps_do_not_round_up_under_callers_decimal_precision() -> None:
    f = Fixture()
    next(a for a in f.allocation.accounts if a.kind == "daily").limit_amount = Decimal("12.345679")
    with localcontext() as context:
        context.prec = 6
        with pytest.raises(InvalidMutation):
            await f.admission.verify_operation(cast(AsyncSession, f), f.operation)


async def test_charge_path_requires_its_verifier_without_reapplying_task_permission() -> None:
    f = Fixture()
    with pytest.raises(AuthorizationDenied):
        await f.admission.verify_charge(
            cast(AsyncSession, f),
            ModelBudgetReservation(),
            Evidence(),
            Decimal("0.1"),
            additional=False,
        )
    assert f.charges.calls == 1 and not f.auth.calls and not f.allocation.calls
