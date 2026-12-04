"""Owned PostgreSQL initializer checks; not OIDC, model or runtime acceptance.

Prepared for the explicit PostgreSQL gate. This module never starts Docker, and
its destructive fixture refuses any database without the existing ownership proof.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from gridcrew_application.authorization import (
    AuthenticationMethod,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.policy import AuthorizationSnapshot, evaluate
from gridcrew_config import Environment, Settings
from gridcrew_domain import ActorType
from gridcrew_persistence.authorization import SqlAuthorizationReader
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from scripts import bootstrap_local_identity as boot
from scripts import m3_database_support
from tests.integration.test_m3_registry_migrations import (
    M3_HEAD,
    migrate,
    owned_runtime_url,
    owned_url,
)

pytestmark = pytest.mark.integration
MEMBER_SUBJECT = "22000000-0000-4000-8000-000000000002"
SERVICE_SUBJECT = "synthetic-initializer-service"
HUMANS = [
    boot.HumanSeed(boot.LOCAL_ADMIN_SUBJECT, "Local Test Operator", "operator@example.invalid"),
    boot.HumanSeed(MEMBER_SUBJECT, "Local Test Member", "member@example.invalid"),
]


@dataclass(frozen=True)
class InitialDatabase:
    engine: AsyncEngine = field(repr=False)
    runtime_engine: AsyncEngine = field(repr=False)

    def profile(self) -> boot.M3AcceptanceBootstrap:
        return boot.M3AcceptanceBootstrap(
            source_sha256=m3_database_support.source_fingerprint(),
            initialization_plan_sha256=hashlib.sha256(
                b"synthetic owned PostgreSQL initializer verification"
            ).hexdigest(),
            request_id=uuid4(),
            reason="Synthetic owned PostgreSQL initializer verification",
        )

    async def snapshot(
        self, subject: str = boot.LOCAL_ADMIN_SUBJECT, *, service: bool = False
    ) -> AuthorizationSnapshot:
        principal = uuid5(
            NAMESPACE_URL, f"gridcrew:local:{'service' if service else 'human'}:{subject}"
        )
        result = await SqlAuthorizationReader.from_engine(self.runtime_engine).load(
            principal_id=principal,
            actor_type=ActorType.SERVICE if service else ActorType.HUMAN,
            authentication_method=(
                AuthenticationMethod.SERVICE_BEARER
                if service
                else AuthenticationMethod.BROWSER_SESSION
            ),
            tenant_id=boot.TENANT_ID,
            correlation_id="synthetic-initializer-verification",
            trace_id="1234567890abcdef1234567890abcdef",
        )
        assert result is not None
        return result


@pytest.fixture
async def initial_database(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[InitialDatabase]:
    # Fail, rather than skip, if a required invocation lacks its explicit resource proof.
    if not os.environ.get("GRIDCREW_M3_S1_TEST_DATABASE_URL"):
        pytest.fail("the explicit owned PostgreSQL gate is required for initializer checks")
    migration = owned_url()
    runtime = owned_runtime_url()
    engine = create_async_engine(migration)
    runtime_engine = create_async_engine(runtime)
    try:
        async with engine.begin() as connection:
            # Only the already-inspected, separately named synthetic test database.
            await connection.execute(text("DROP SCHEMA public CASCADE"))
            await connection.execute(text("CREATE SCHEMA public AUTHORIZATION gridcrew_migrator"))
            await connection.execute(text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
            await connection.execute(text("GRANT USAGE ON SCHEMA public TO gridcrew"))
            await connection.execute(
                text(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE gridcrew_migrator IN SCHEMA public "
                    "GRANT SELECT,INSERT,UPDATE ON TABLES TO gridcrew"
                )
            )
        await asyncio.to_thread(migrate, migration, M3_HEAD)
        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            env=Environment.TEST,
            database_url=SecretStr(migration),
            s3_access_key=SecretStr("synthetic-initializer-s3-access"),
            s3_secret_key=SecretStr("synthetic-initializer-s3-secret"),
            oidc_enable_test_provider=True,
            oidc_provider_mode="test-start-dev",
            oidc_issuer="http://127.0.0.1:28181/realms/gridcrew-local",
        )
        # The real initializer, engine and SQL helpers run; this supplies only its test config.
        monkeypatch.setattr(boot, "load_settings", lambda: settings)
        yield InitialDatabase(engine, runtime_engine)
    finally:
        await runtime_engine.dispose()
        await engine.dispose()


def m3_request(action: str = "model_policy:manage") -> AuthorizationRequest:
    return AuthorizationRequest(
        action=action,
        resource_type=action.split(":", 1)[0],
        resource_id=None,
        scope=ResourceScope(tenant_id=boot.TENANT_ID),
    )


async def fact_counts(engine: AsyncEngine) -> tuple[int, ...]:
    async with engine.connect() as connection:
        result = await connection.execute(
            text(
                "SELECT (SELECT count(*) FROM principals), (SELECT count(*) FROM tenants), "
                "(SELECT count(*) FROM organizations), (SELECT count(*) FROM workspaces), "
                "(SELECT count(*) FROM access_roles), (SELECT count(*) FROM role_assignments), "
                "(SELECT count(*) FROM permission_policies), "
                "(SELECT count(*) FROM permission_policy_versions), "
                "(SELECT count(*) FROM audit_events), (SELECT count(*) FROM outbox_events)"
            )
        )
        return tuple(int(value) for value in result.one())


async def test_initial_profile_grants_only_the_original_operator_with_real_receipt(
    initial_database: InitialDatabase,
) -> None:
    db = initial_database
    profile = db.profile()
    await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=profile)
    admin = await db.snapshot()
    member = await db.snapshot(MEMBER_SUBJECT)
    service = await db.snapshot(SERVICE_SUBJECT, service=True)
    for action in boot.M3_INITIAL_ACTIONS:
        assert evaluate(admin, m3_request(action)).allowed
        assert not evaluate(member, m3_request(action)).allowed
        assert not evaluate(service, m3_request(action)).allowed
    assert any(grant.automatic_baseline for grant in admin.grants)
    explicit = [g for g in admin.grants if g.allows_action("model_policy:manage")]
    assert len(explicit) == 1 and explicit[0].automatic_baseline is False
    async with db.runtime_engine.connect() as connection:
        audit = (
            await connection.execute(
                text("SELECT actor_id, object_id, after_summary, policy_versions FROM audit_events")
            )
        ).one()
        outbox = (
            await connection.execute(
                text(
                    "SELECT actor_id, aggregate_id, payload, producer FROM outbox_events "
                    "WHERE event_type='gridcrew.role_assignment.manage.v1'"
                )
            )
        ).one()
        assert audit.actor_id == outbox.actor_id == boot.SYSTEM_ID
        assert audit.object_id == outbox.aggregate_id
        assert audit.after_summary == outbox.payload["result"]
        assert audit.policy_versions == [] and outbox.producer == "gridcrew-local-bootstrap"
        assert audit.after_summary["request_id"] == str(profile.request_id)
        assert audit.after_summary["principal_id"] == str(admin.context.principal_id)
        assert audit.after_summary["source_sha256"] == profile.source_sha256
        assert audit.after_summary["model_runtime_started"] is False
        assert audit.after_summary["evaluation_or_publication_qualification_issued"] is False
        counts = await connection.execute(
            text(
                "SELECT (SELECT count(*) FROM tasks), (SELECT count(*) FROM employee_releases), "
                "(SELECT count(*) FROM model_budget_pools), "
                "(SELECT count(*) FROM model_calibration_runs)"
            )
        )
        assert counts.one() == (0, 0, 0, 0)


@pytest.mark.parametrize("state", ["legacy", "disabled-profile"])
async def test_reinitialization_cannot_upgrade_or_restore_existing_authority(
    initial_database: InitialDatabase, state: str
) -> None:
    db = initial_database
    await boot.bootstrap(
        HUMANS,
        SERVICE_SUBJECT,
        initial_m3_profile=db.profile() if state == "disabled-profile" else None,
    )
    if state == "disabled-profile":
        async with db.engine.begin() as connection:
            # Explicit fault fixture simulating a previously revoked custom assignment.
            await connection.execute(
                text(
                    "UPDATE role_assignments SET status='disabled' "
                    "WHERE role_id=(SELECT id FROM access_roles WHERE business_key=:key)"
                ),
                {"key": boot.M3_INITIAL_ROLE_KEY},
            )
    before = await fact_counts(db.engine)
    with pytest.raises(RuntimeError, match="empty local database"):
        await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=db.profile())
    await boot.bootstrap(HUMANS, SERVICE_SUBJECT)  # Legacy rerun cannot recreate this role.
    assert await fact_counts(db.engine) == before
    assert not evaluate(await db.snapshot(), m3_request()).allowed


async def test_real_outbox_error_rolls_back_every_identity_role_and_audit_write(
    initial_database: InitialDatabase,
) -> None:
    db = initial_database
    async with db.engine.begin() as connection:
        await connection.execute(
            text(
                "CREATE FUNCTION gridcrew_test_reject_initial_outbox() RETURNS trigger "
                "LANGUAGE plpgsql AS $$ BEGIN "
                "RAISE EXCEPTION 'synthetic initial outbox rejection'; END; $$"
            )
        )
        await connection.execute(
            text(
                "CREATE TRIGGER gridcrew_test_initial_outbox BEFORE INSERT ON outbox_events "
                "FOR EACH ROW EXECUTE FUNCTION gridcrew_test_reject_initial_outbox()"
            )
        )
    try:
        with pytest.raises(DBAPIError, match="synthetic initial outbox rejection"):
            await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=db.profile())
        assert await fact_counts(db.engine) == (0,) * 10
    finally:
        async with db.engine.begin() as connection:
            await connection.execute(
                text("DROP TRIGGER gridcrew_test_initial_outbox ON outbox_events")
            )
            await connection.execute(text("DROP FUNCTION gridcrew_test_reject_initial_outbox()"))


async def test_concurrent_initial_requests_commit_one_role_and_original_receipt(
    initial_database: InitialDatabase,
) -> None:
    db = initial_database
    profiles = [db.profile(), db.profile()]
    results = await asyncio.gather(
        *(boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=p) for p in profiles),
        return_exceptions=True,
    )
    assert sum(result is None for result in results) == 1
    failures = [result for result in results if result is not None]
    assert len(failures) == 1 and isinstance(failures[0], RuntimeError)
    assert "empty local database" in str(failures[0])
    async with db.runtime_engine.connect() as connection:
        receipts = (
            (await connection.execute(text("SELECT after_summary FROM audit_events")))
            .scalars()
            .all()
        )
        assert len(receipts) == 1
        assert UUID(receipts[0]["request_id"]) in {p.request_id for p in profiles}
        assert await connection.scalar(text("SELECT count(*) FROM outbox_events")) == 1
        count = await connection.scalar(
            text("SELECT count(*) FROM access_roles WHERE business_key=:key"),
            {"key": boot.M3_INITIAL_ROLE_KEY},
        )
        assert count == 1


async def test_source_change_before_commit_rolls_back_real_initialization(
    initial_database: InitialDatabase, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = initial_database
    profile = db.profile()
    checks = 0

    def changed_source() -> str:
        nonlocal checks
        checks += 1
        return profile.source_sha256 if checks == 1 else "0" * 64

    monkeypatch.setattr(m3_database_support, "source_fingerprint", changed_source)
    with pytest.raises(ValueError, match="source changed"):
        await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=profile)
    assert checks == 2 and await fact_counts(db.engine) == (0,) * 10


@pytest.mark.parametrize("fault", ["none", "disabled", "schema", "audit_bool", "outbox_bool"])
async def test_runtime_inspector_reads_original_audit_outbox_and_current_stored_scope(
    initial_database: InitialDatabase, tmp_path: Path, fault: str
) -> None:
    """Actual PG adapter with explicit package-field fixture; not a seven-service/OIDC run."""
    from scripts.m3_runtime_identity import inspect_initialization
    from scripts.m3_runtime_support import RuntimePack

    db = initial_database
    profile = db.profile()
    await boot.bootstrap(HUMANS, SERVICE_SUBJECT, initial_m3_profile=profile)
    if fault == "disabled":
        async with db.engine.begin() as connection:
            await connection.execute(
                text(
                    "UPDATE role_assignments SET status='disabled' WHERE role_id="
                    "(SELECT id FROM access_roles WHERE business_key=:key)"
                ),
                {"key": boot.M3_INITIAL_ROLE_KEY},
            )
    elif fault != "none":
        # Explicit corruption injection only in the separately proven synthetic database.
        # Production immutable-record triggers remain enabled and unchanged.
        statements = {
            "schema": (
                "ALTER TABLE permission_policy_versions DISABLE TRIGGER "
                "trg_permission_policy_versions_immutable",
                "UPDATE permission_policy_versions SET schema_version=2 WHERE policy_id="
                "(SELECT id FROM permission_policies WHERE business_key=:policy_key)",
                "ALTER TABLE permission_policy_versions ENABLE TRIGGER "
                "trg_permission_policy_versions_immutable",
            ),
            "audit_bool": (
                "ALTER TABLE audit_events DISABLE TRIGGER trg_audit_events_immutable",
                "UPDATE audit_events SET after_summary=jsonb_set(after_summary, "
                "'{policy_version}', 'true'::jsonb) WHERE correlation_id=:request",
                "ALTER TABLE audit_events ENABLE TRIGGER trg_audit_events_immutable",
            ),
            "outbox_bool": (
                "ALTER TABLE outbox_events DISABLE TRIGGER trg_outbox_events_protect_envelope",
                "UPDATE outbox_events SET payload=jsonb_set(payload, "
                "'{aggregate_version}', 'true'::jsonb) WHERE correlation_id=:request",
                "ALTER TABLE outbox_events ENABLE TRIGGER trg_outbox_events_protect_envelope",
            ),
        }
        async with db.engine.begin() as connection:
            for statement in statements[fault]:
                await connection.execute(
                    text(statement),
                    {
                        "policy_key": boot.M3_INITIAL_ROLE_KEY + "-baseline",
                        "request": str(profile.request_id),
                    },
                )
    pack = RuntimePack(
        directory=tmp_path,
        plan={
            "project": "synthetic-pg-inspection-fields",
            "source_sha256": profile.source_sha256,
            "initialization_request_id": str(profile.request_id),
        },
        compose={},
        private={},
        host={
            "GRIDCREW_DATABASE_URL": db.runtime_engine.url.render_as_string(hide_password=False),
            "GRIDCREW_OIDC_ISSUER": "http://127.0.0.1:28181/realms/gridcrew-local",
        },
        checksum=profile.initialization_plan_sha256,
    )
    if fault in {"audit_bool", "outbox_bool"}:
        with pytest.raises(ValueError, match="original initialization"):
            await inspect_initialization(pack, SERVICE_SUBJECT)
        return
    actual = await inspect_initialization(pack, SERVICE_SUBJECT)
    assert actual["tenant_id"] == str(boot.TENANT_ID)
    assert actual["current_initial_scope_available"] is (fault == "none")
    assert actual["status"] == (
        "initialized" if fault == "none" else "initialized_current_scope_unavailable"
    )
    assert actual["model_run_ready"] is False and actual["oidc_login_verified"] is False
    assert actual["service_identity_id"] != actual["service_principal_id"]
