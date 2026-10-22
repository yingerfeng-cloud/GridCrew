"""Prepared real PostgreSQL original-receipt checks; no OIDC/model acceptance claim."""

from uuid import NAMESPACE_URL, uuid5

import pytest
from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    ResourceNotFound,
)
from gridcrew_application.model_budget_enrollment import ModelBudgetEnrollmentService
from gridcrew_persistence.authorization import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.model_budget_enrollment import SqlModelBudgetEnrollmentStore
from sqlalchemy import text

from scripts import bootstrap_local_identity as boot
from tests.integration.test_m3_initial_local_authorization import (
    HUMANS,
    MEMBER_SUBJECT,
    SERVICE_SUBJECT,
    InitialDatabase,
)
from tests.integration.test_m3_initial_local_authorization import (
    initial_database as initial_database,
)

pytestmark = pytest.mark.integration


def funding_service(db: InitialDatabase) -> ModelBudgetEnrollmentService:
    return ModelBudgetEnrollmentService(
        AuthorizationService(
            SqlAuthorizationReader.from_engine(db.runtime_engine),
            SqlSecurityAuditWriter.from_engine(db.runtime_engine),
        ),
        SqlModelBudgetEnrollmentStore.from_engine(db.runtime_engine),
        environment="test",
    )


async def subject_for(
    db: InitialDatabase, subject: str = boot.LOCAL_ADMIN_SUBJECT
) -> AuthorizationSubject:
    context = (await db.snapshot(subject)).context
    # Trusted SQL test boundary only; this does not stand in for a real OIDC login.
    return AuthorizationSubject(
        context.principal_id,
        context.actor_type,
        context.authentication_method,
        context.tenant_id,
        "synthetic-original-funding-read",
        context.correlation_id,
        context.trace_id,
    )


async def test_original_enrollment_can_be_read_without_new_money_accounts_or_events(
    initial_database: InitialDatabase,
) -> None:
    db = initial_database
    await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=db.profile())
    service = funding_service(db)
    subject = await subject_for(db)
    original = await service.enroll(subject)
    assert await service.read(subject) == original
    assert await service.read(subject) == original
    async with db.runtime_engine.connect() as connection:
        row = (
            await connection.execute(
                text(
                    "SELECT (SELECT count(*) FROM model_budget_pools), "
                    "(SELECT count(*) FROM model_budget_accounts), "
                    "(SELECT count(*) FROM model_budget_reservations), "
                    "(SELECT count(*) FROM outbox_events "
                    "WHERE aggregate_type='model_budget_pool'), "
                    "(SELECT count(*) FROM audit_events WHERE object_type='model_budget_pool')"
                )
            )
        ).one()
        assert row == (1, 0, 0, 1, 1)


async def test_missing_original_read_does_not_enroll_an_empty_database(
    initial_database: InitialDatabase,
) -> None:
    db = initial_database
    await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=db.profile())
    service = funding_service(db)
    with pytest.raises(ResourceNotFound):
        await service.read(await subject_for(db))
    async with db.runtime_engine.connect() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM model_budget_pools")) == 0
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM outbox_events WHERE aggregate_type='model_budget_pool'")
            )
            == 0
        )


@pytest.mark.parametrize("state", ["disabled", "organization"])
async def test_actual_revocation_or_organization_only_read_does_not_reveal_funding(
    initial_database: InitialDatabase, state: str
) -> None:
    db = initial_database
    await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=db.profile())
    service = funding_service(db)
    subject = await subject_for(db)
    await service.enroll(subject)
    async with db.engine.begin() as connection:
        # Explicit SQL fault fixture; normal role changes remain protected application operations.
        if state == "disabled":
            await connection.execute(
                text(
                    "UPDATE role_assignments SET status='disabled' WHERE role_id="
                    "(SELECT id FROM access_roles WHERE business_key=:key)"
                ),
                {"key": boot.M3_INITIAL_ROLE_KEY},
            )
        else:
            await connection.execute(
                text(
                    "UPDATE role_assignments SET scope_type='organization',organization_id=:org "
                    "WHERE role_id=(SELECT id FROM access_roles WHERE business_key=:key)"
                ),
                {"key": boot.M3_INITIAL_ROLE_KEY, "org": boot.LOCAL_ORGANIZATION_ID},
            )
    with pytest.raises(AuthorizationDenied):
        await service.read(subject)
    async with db.runtime_engine.connect() as connection:
        assert await connection.scalar(text("SELECT count(*) FROM model_budget_pools")) == 1


async def test_current_independent_reader_recovers_original_creator_after_creator_revocation(
    initial_database: InitialDatabase,
) -> None:
    db = initial_database
    await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=db.profile())
    service = funding_service(db)
    original = await service.enroll(await subject_for(db))
    member_id = uuid5(NAMESPACE_URL, f"gridcrew:local:human:{MEMBER_SUBJECT}")
    async with db.engine.begin() as connection:
        # Explicit fixture grant: actual stored policy/assignment, not a prebuilt ActorContext.
        key = "local-test-funding-reader"
        role = await boot._seed_role_policy(connection, key, ("model_policy:read",))
        await boot._seed_role_assignment(connection, member_id, role, key)
        await connection.execute(
            text("UPDATE tenant_memberships SET status='disabled' WHERE principal_id=:principal"),
            {"principal": original.created_by},
        )
    reader = await subject_for(db, MEMBER_SUBJECT)
    assert await service.read(reader) == original
    with pytest.raises(AuthorizationDenied):
        await service.enroll(reader)
