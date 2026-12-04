"""Actual API factory and IAM/service/store code; SQL and object-store boundaries are doubles."""

from typing import cast

import pytest
from gridcrew_api import runtime as runtime_module
from gridcrew_application import AuthorizationDenied, AuthorizationSnapshot
from gridcrew_application.task_human_assignments import TaskHumanAssignmentValidator
from gridcrew_object_store import S3ObjectStore
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.model_budget_enrollment import SqlModelBudgetEnrollmentStore
from gridcrew_persistence.model_budget_models import ModelBudgetPool
from gridcrew_persistence.task_approval_reviews import SqlTaskApprovalReviews
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_funding_enrollment import FundingFixture


@pytest.mark.parametrize("allowed", [False, True])
async def test_actual_factory_preserves_iam_and_atomic_funding_adapter(
    monkeypatch: pytest.MonkeyPatch, allowed: bool
) -> None:
    f = FundingFixture()
    audit_denials: list[object] = []

    async def snapshot(_: SqlAuthorizationReader, **__: object) -> AuthorizationSnapshot:
        return AuthorizationSnapshot(f.context, f.grants if allowed else ())

    async def audit(_: SqlSecurityAuditWriter, **details: object) -> None:
        audit_denials.append(details)

    monkeypatch.setattr(SqlAuthorizationReader, "load", snapshot)
    monkeypatch.setattr(SqlSecurityAuditWriter, "record_denial", audit)
    monkeypatch.setattr(
        runtime_module, "configure_observability", lambda _: create_noop_observability()
    )
    monkeypatch.setattr(runtime_module, "S3ObjectStore", lambda _: cast(S3ObjectStore, object()))
    # Constructor-only: do not initialize services, pollers or actual network connections.
    runtime = runtime_module.InfrastructureRuntime(generated_settings())
    try:
        assignment = runtime.evaluation_run_authority.human_assignments
        assert isinstance(assignment, TaskHumanAssignmentValidator)
        assert assignment.authorization is runtime.authorization
        assert assignment.identity is runtime.identity
        review = runtime.task_commands._approval_reviews
        assert isinstance(review, SqlTaskApprovalReviews)
        assert review.authorization is runtime.authorization
        assert review.registry is runtime.registry
        # Replace only the actual adapter's query/transaction boundary. The default
        # factory chooses the genuine service, IAM evaluator and SQL enrollment code.
        store = cast(SqlModelBudgetEnrollmentStore, runtime.model_budget_enrollment._store)
        store._sessions = cast(async_sessionmaker[AsyncSession], f)
        if allowed:
            receipt = await runtime.model_budget_enrollment.enroll(f.subject)
            assert receipt.tenant_id == f.subject.tenant_id
            assert len(f.rows[ModelBudgetPool]) == 1 and not audit_denials
        else:
            with pytest.raises(AuthorizationDenied):
                await runtime.model_budget_enrollment.enroll(f.subject)
            assert not f.rows.get(ModelBudgetPool) and len(audit_denials) == 1
    finally:
        await runtime.close()
