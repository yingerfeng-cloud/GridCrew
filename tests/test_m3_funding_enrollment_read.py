"""Original enrollment reads with actual policy/SQL code and explicit IAM/SQL doubles."""

import copy
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    InvalidMutation,
    MutationMetadata,
    ResourceNotFound,
    ScopeType,
)
from gridcrew_application.model_budget_enrollment import (
    FundingEnrollmentUnavailable,
    ModelBudgetEnrollmentService,
)
from gridcrew_contracts.model_budget_enrollment import (
    ModelBudgetPoolEnrollment,
    funding_enrollment_object_id,
    funding_enrollment_request_digest,
)
from gridcrew_persistence.model_budget_models import ModelBudgetPool
from gridcrew_persistence.models import OutboxEvent
from sqlalchemy.exc import SQLAlchemyError

from tests.fixtures.m3_funding_enrollment import FundingFixture


def read_grant(f: FundingFixture, **changes: Any) -> None:
    from gridcrew_application import policy_checksum

    values = {"actions": ("model_policy:read",), **changes}
    grant = replace(f.grant, **values)
    f.grants = (
        replace(
            grant,
            checksum=policy_checksum(
                effect=grant.effect, actions=grant.actions, conditions=grant.conditions
            ),
        ),
    )


async def enrolled() -> FundingFixture:
    f = FundingFixture()
    await f.service.enroll(f.subject)
    f.auth_calls.clear()
    read_grant(f)
    return f


async def test_missing_original_is_not_a_zero_balance_or_automatic_enrollment() -> None:
    f = FundingFixture()
    read_grant(f)
    with pytest.raises(ResourceNotFound, match="unavailable"):
        await f.service.read(f.subject)
    assert not f.rows.get(ModelBudgetPool) and not f.rows.get(OutboxEvent)
    assert not f.flushes and not f.pending


async def test_read_returns_the_exact_original_without_creating_or_refreshing_funding() -> None:
    f = await enrolled()
    rows = {kind: list(values) for kind, values in f.rows.items()}
    flushes = f.flushes
    first = await f.service.read(f.subject)
    second = await f.service.read(f.subject)
    event = f.rows[OutboxEvent][0]
    assert first == second and first.model_dump(mode="json") == event.payload["result"]
    assert f.rows == rows and f.flushes == flushes and not f.pending
    assert len(f.auth_calls) == 4
    assert all(call["request"].action == "model_policy:read" for call in f.auth_calls)
    assert all(
        call["request"].resource_id == funding_enrollment_object_id(f.subject.tenant_id)
        for call in f.auth_calls
    )
    assert event.payload["request_digest"] == funding_enrollment_request_digest(f.subject.tenant_id)
    assert not {"balance", "held_amount", "settled_amount", "paid_calls_authorized"} & set(
        first.model_dump()
    )
    with pytest.raises(AuthorizationDenied):
        await f.service.enroll(f.subject)


@pytest.mark.parametrize("scope", [ScopeType.ORGANIZATION, ScopeType.WORKSPACE])
async def test_org_or_workspace_read_cannot_be_used_as_a_tenant_collection_precheck(
    scope: ScopeType,
) -> None:
    f = await enrolled()
    read_grant(
        f,
        scope_type=scope,
        organization_scope=frozenset({uuid4()}),
        workspace_scope=frozenset({uuid4()}),
    )
    with pytest.raises(AuthorizationDenied, match="Tenant-wide"):
        await f.service.read(f.subject)
    assert len(f.auth_calls) == 1 and f.auth_calls[0]["request"].resource_id is not None


@pytest.mark.parametrize("condition", ["revoked", "explicit-deny", "production"])
async def test_current_read_authority_and_environment_are_required(condition: str) -> None:
    f = await enrolled()
    if condition == "revoked":
        f.grants = ()
    elif condition == "explicit-deny":
        read_grant(f, effect="deny")
    else:
        f.service = ModelBudgetEnrollmentService(
            f.service._authorization, f.store, environment="production"
        )
    with pytest.raises(AuthorizationDenied):
        await f.service.read(f.subject)


async def test_revocation_during_storage_io_cannot_return_the_original() -> None:
    f = await enrolled()

    class RevokingReader:
        async def read(self, context: ActorContext) -> ModelBudgetPoolEnrollment:
            result = await f.store.read(context)
            f.grants = ()
            return result

        async def enroll(
            self, context: ActorContext, metadata: MutationMetadata
        ) -> ModelBudgetPoolEnrollment:
            raise AssertionError("reading cannot invoke enrollment")

    service = ModelBudgetEnrollmentService(
        f.service._authorization, RevokingReader(), environment="test"
    )
    with pytest.raises(AuthorizationDenied):
        await service.read(f.subject)
    assert len(f.auth_calls) == 2


async def test_another_tenants_global_pool_is_indistinguishable_from_unavailable() -> None:
    f = await enrolled()
    f.rows[ModelBudgetPool][0].tenant_id = uuid4()
    with pytest.raises(ResourceNotFound, match="Funding enrollment is unavailable"):
        await f.service.read(f.subject)


@pytest.mark.parametrize(
    "fault",
    [
        "missing-event",
        "wrong-identity",
        "wrong-creator",
        "wrong-digest",
        "invalid-limits",
        "foreign-tenant",
        "extra-result",
        "boolean-version",
    ],
)
async def test_damaged_originals_cannot_be_reconstructed_or_expose_payload(fault: str) -> None:
    f = await enrolled()
    event = f.rows[OutboxEvent][0]
    event.payload = copy.deepcopy(event.payload)
    if fault == "missing-event":
        f.rows[OutboxEvent] = []
    elif fault == "wrong-identity":
        event.aggregate_id = uuid4()
    elif fault == "wrong-creator":
        event.actor_id = uuid4()
    elif fault == "wrong-digest":
        event.payload["request_digest"] = "0" * 64
    elif fault == "invalid-limits":
        event.payload["result"]["limits"]["total"] = 499_000_000
    elif fault == "foreign-tenant":
        event.payload["result"]["tenant_id"] = str(uuid4())
    elif fault == "extra-result":
        event.payload["result"]["private_note"] = "synthetic-source-marker"
    elif fault == "boolean-version":
        event.payload["aggregate_version"] = True
    with pytest.raises(InvalidMutation, match="history differs") as caught:
        await f.service.read(f.subject)
    assert "synthetic-source-marker" not in str(caught.value)
    assert len(f.rows[ModelBudgetPool]) == 1 and not f.pending


async def test_normal_outbox_delivery_state_does_not_change_the_enrollment() -> None:
    f = await enrolled()
    original = await f.service.read(f.subject)
    f.rows[OutboxEvent][0].status = "delivered"
    assert await f.service.read(f.subject) == original


async def test_database_failure_is_unavailable_with_no_source_details_or_reenrollment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = await enrolled()
    flushes = f.flushes

    async def unavailable(cls: object, identity: object) -> Any:
        raise SQLAlchemyError("synthetic-private-driver-marker")

    monkeypatch.setattr(f, "get", unavailable)
    with pytest.raises(FundingEnrollmentUnavailable, match="source is unavailable") as caught:
        await f.service.read(f.subject)
    assert "synthetic-private-driver-marker" not in str(caught.value)
    assert len(f.rows[ModelBudgetPool]) == 1 and f.flushes == flushes
