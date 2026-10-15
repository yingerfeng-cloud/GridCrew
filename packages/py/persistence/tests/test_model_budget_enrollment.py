"""Enrollment through actual service/policy/SQL code; database and IAM lookups are doubles."""

from dataclasses import replace
from decimal import Decimal
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, IdempotencyConflict, ScopeType
from gridcrew_contracts.model_budget_enrollment import ModelBudgetPoolEnrollment
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetPool
from gridcrew_persistence.models import AuditEvent, OutboxEvent, Principal, Tenant, TenantMembership
from pydantic import ValidationError

from tests.fixtures.m3_funding_enrollment import FundingFixture


async def test_enrollment_is_one_pool_and_audit_without_allocating_or_reserving_spend() -> None:
    f = FundingFixture()
    receipt = await f.service.enroll(f.subject)
    assert receipt.tenant_id == f.context.tenant_id
    assert receipt.limits.total == 500000000 and receipt.limits.task == 1000000
    assert len(f.rows[ModelBudgetPool]) == len(f.rows[AuditEvent]) == len(f.rows[OutboxEvent]) == 1
    assert not f.rows.get(ModelBudgetAccount)
    assert f.auth_calls[0]["request"].scope.organization_id is None
    assert f.auth_calls[0]["request"].scope.workspace_id is None
    assert f.rows[AuditEvent][0].action == "model_policy:manage"
    assert f.rows[OutboxEvent][0].payload["result"] == receipt.model_dump(mode="json")


async def test_repeat_enrollment_never_resets_existing_spend_or_changes_original_actor() -> None:
    f = FundingFixture()
    first = await f.service.enroll(f.subject)
    account = ModelBudgetAccount(
        id=uuid4(),
        tenant_id=f.context.tenant_id,
        profile_key="m3-acceptance-v1",
        kind="total",
        bucket_key="total",
        limit_amount=Decimal(500),
        held_amount=Decimal("0.42"),
        settled_amount=Decimal("0.07"),
    )
    f.rows[ModelBudgetAccount] = [account]
    old_actor = f.context.principal_id
    new_actor = uuid4()
    f.context = replace(f.context, principal_id=new_actor)
    f.subject = replace(f.subject, principal_id=new_actor)
    f.rows[Principal].append(Principal(id=new_actor, actor_type="human", status="active"))
    f.rows[TenantMembership].append(
        TenantMembership(
            id=uuid4(), tenant_id=f.context.tenant_id, principal_id=new_actor, status="active"
        )
    )
    second = await f.service.enroll(f.subject)
    assert second == first and second.created_by == old_actor
    assert (account.held_amount, account.settled_amount) == (Decimal("0.42"), Decimal("0.07"))
    assert len(f.rows[ModelBudgetPool]) == len(f.rows[OutboxEvent]) == 1


@pytest.mark.parametrize("change", ["no_grant", "org", "workspace", "baseline", "deny"])
async def test_enrollment_requires_explicit_tenant_wide_model_policy_management(
    change: str,
) -> None:
    f = FundingFixture()
    if change == "no_grant":
        f.grants = ()
    elif change == "org":
        f.grants = (
            replace(
                f.grant, scope_type=ScopeType.ORGANIZATION, organization_scope=frozenset({uuid4()})
            ),
        )
    elif change == "workspace":
        f.grants = (
            replace(f.grant, scope_type=ScopeType.WORKSPACE, workspace_scope=frozenset({uuid4()})),
        )
    elif change == "baseline":
        f.grants = (replace(f.grant, automatic_baseline=True),)
    else:
        from gridcrew_application import policy_checksum

        f.grants = (
            replace(
                f.grant,
                effect="deny",
                checksum=policy_checksum(effect="deny", actions=f.grant.actions, conditions={}),
            ),
        )
    with pytest.raises(AuthorizationDenied):
        await f.service.enroll(f.subject)
    assert not f.rows.get(ModelBudgetPool) and not f.rows.get(AuditEvent)


@pytest.mark.parametrize("change", ["tenant", "principal", "membership", "other_pool"])
async def test_current_actor_scope_or_existing_other_tenant_prevents_enrollment(
    change: str,
) -> None:
    f = FundingFixture()
    if change == "other_pool":
        f.rows[ModelBudgetPool] = [
            ModelBudgetPool(profile_key="m3-acceptance-v1", tenant_id=uuid4(), created_by=uuid4())
        ]
    else:
        cls = {"tenant": Tenant, "principal": Principal, "membership": TenantMembership}[change]
        f.rows[cls][0].status = "disabled"
    with pytest.raises(AuthorizationDenied):
        await f.service.enroll(f.subject)
    assert not f.rows.get(OutboxEvent)


async def test_existing_unproven_pool_cannot_be_adopted_as_a_new_approval() -> None:
    f = FundingFixture()
    f.rows[ModelBudgetPool] = [
        ModelBudgetPool(
            profile_key="m3-acceptance-v1",
            tenant_id=f.subject.tenant_id,
            created_by=f.subject.principal_id,
        )
    ]
    with pytest.raises(IdempotencyConflict):
        await f.service.enroll(f.subject)
    assert not f.rows.get(OutboxEvent)


@pytest.mark.parametrize("flush", [1, 2])
async def test_storage_failure_rolls_back_pool_audit_and_outbox_together(flush: int) -> None:
    f = FundingFixture()
    f.fail_at_flush = flush
    with pytest.raises(RuntimeError, match="synthetic funding storage failure"):
        await f.service.enroll(f.subject)
    assert not any(f.rows.get(cls) for cls in (ModelBudgetPool, AuditEvent, OutboxEvent))


@pytest.mark.parametrize("environment", ["production", "staging", "unknown"])
async def test_acceptance_funding_cannot_enroll_in_other_environments(environment: str) -> None:
    f = FundingFixture(environment=environment)
    with pytest.raises(AuthorizationDenied):
        await f.service.enroll(f.subject)
    assert not f.auth_calls and not f.rows.get(ModelBudgetPool)


async def test_receipt_cannot_relabel_the_fixed_funding_envelope() -> None:
    f = FundingFixture()
    receipt = await f.service.enroll(f.subject)
    body = receipt.model_dump(mode="json")
    body["limits"]["total"] = 499000000
    with pytest.raises(ValidationError):
        ModelBudgetPoolEnrollment.model_validate(body)
