from __future__ import annotations

import asyncio
import base64
import json
import os
from datetime import UTC, datetime
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from gridcrew_api.authentication import AuthenticationService
from gridcrew_api.errors import GridCrewError
from gridcrew_application import AuthenticationMethod
from gridcrew_config import Environment, Settings
from gridcrew_domain import ActorType
from gridcrew_persistence import AuthenticationStore, SqlAuthorizationReader
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))


def integration_values() -> tuple[str, str, str, str]:
    database_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL") or os.environ.get(
        "GRIDCREW_TEST_DATABASE_URL"
    )
    keycloak_url = os.environ.get("GRIDCREW_TEST_KEYCLOAK_URL")
    client_secret = os.environ.get("GRIDCREW_KEYCLOAK_SERVICE_CLIENT_SECRET")
    denied_client_secret = os.environ.get("GRIDCREW_KEYCLOAK_DENIED_SERVICE_CLIENT_SECRET")
    if not database_url or not keycloak_url or not client_secret or not denied_client_secret:
        pytest.skip("isolated database, Keycloak URL, and service client secret are required")
    if not database_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("OIDC integration tests refuse to alter a non-gridcrew_test database")
    return database_url, keycloak_url.rstrip("/"), client_secret, denied_client_secret


def token_subject(token: str) -> str:
    segment = token.split(".")[1]
    payload = json.loads(base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)))
    return str(payload["sub"])


@pytest.mark.integration
async def test_real_service_token_maps_only_to_enabled_gridcrew_membership(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url, keycloak_url, client_secret, denied_client_secret = integration_values()
    migration_url = (
        os.environ.get("GRIDCREW_TEST_MIGRATION_DATABASE_URL")
        or os.environ.get("GRIDCREW_TEST_DATABASE_URL")
        or database_url
    )
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(
        command.upgrade, Config(os.path.join(ROOT, "migrations/alembic.ini")), "head"
    )
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", database_url)
    async with httpx2.AsyncClient(timeout=10) as client:
        response = await client.post(
            f"{keycloak_url}/realms/gridcrew-local/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "gridcrew-local-service",
                "client_secret": client_secret,
            },
        )
        response.raise_for_status()
        access_token = str(response.json()["access_token"])
        denied_response = await client.post(
            f"{keycloak_url}/realms/gridcrew-local/protocol/openid-connect/token",
            data={
                "grant_type": "client_credentials",
                "client_id": "gridcrew-local-service-denied",
                "client_secret": denied_client_secret,
            },
        )
        denied_response.raise_for_status()
        denied_access_token = str(denied_response.json()["access_token"])

    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(database_url),
        s3_access_key=SecretStr("integration-access"),
        s3_secret_key=SecretStr("integration-secret"),
        oidc_issuer=f"{keycloak_url}/realms/gridcrew-local",
        oidc_jwks_uri=f"{keycloak_url}/realms/gridcrew-local/protocol/openid-connect/certs",
        oidc_client_secret=SecretStr("not-used"),
        oidc_clock_skew_seconds=5,
    )
    engine = create_async_engine(database_url)
    fixture_engine = create_async_engine(migration_url)
    store = AuthenticationStore.from_engine(engine)
    service = AuthenticationService(settings, store)
    authorization_reader = SqlAuthorizationReader.from_engine(engine)
    actor_id = uuid4()
    tenant_id = uuid4()
    principal_id = uuid4()
    membership_id = uuid4()
    service_id = uuid4()
    external_id = uuid4()
    subject = token_subject(access_token)
    async with fixture_engine.begin() as connection:
        expected_local_principal = uuid5(NAMESPACE_URL, f"gridcrew:local:service:{subject}")
        existing = await connection.scalar(
            text(
                "SELECT principal_id FROM external_identities "
                "WHERE issuer = :issuer AND subject = :subject"
            ),
            {"issuer": settings.oidc_issuer, "subject": subject},
        )
        if existing is not None:
            assert existing == expected_local_principal
            await connection.execute(
                text("DELETE FROM service_identities WHERE principal_id = :id"),
                {"id": existing},
            )
            await connection.execute(
                text("DELETE FROM tenant_memberships WHERE principal_id = :id"),
                {"id": existing},
            )
            await connection.execute(
                text("DELETE FROM external_identities WHERE principal_id = :id"),
                {"id": existing},
            )
            await connection.execute(
                text("DELETE FROM principals WHERE id = :id"), {"id": existing}
            )
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:actor, 'system', 'active', 'OIDC fixture', 1), "
                    "(:principal, 'service', 'active', 'OIDC service', 1)"
                ),
                {"actor": actor_id, "principal": principal_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:tenant, :key, 'OIDC Tenant', 'active', 1, :actor, :actor)"
                ),
                {"tenant": tenant_id, "key": f"oidc-{tenant_id}", "actor": actor_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:id, :tenant, :principal, 'active', 1, :actor, :actor)"
                ),
                {
                    "id": membership_id,
                    "tenant": tenant_id,
                    "principal": principal_id,
                    "actor": actor_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO external_identities "
                    "(id, issuer, subject, principal_id, last_authenticated_at) "
                    "VALUES (:id, :issuer, :subject, :principal, :now)"
                ),
                {
                    "id": external_id,
                    "issuer": settings.oidc_issuer,
                    "subject": subject,
                    "principal": principal_id,
                    "now": datetime.now(UTC),
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO service_identities "
                    "(id, tenant_id, principal_id, business_key, credential_ref, purpose, "
                    "status, version, created_by, updated_by) VALUES "
                    "(:id, :tenant, :principal, :key, 'keycloak:test', 'OIDC integration', "
                    "'active', 1, :actor, :actor)"
                ),
                {
                    "id": service_id,
                    "tenant": tenant_id,
                    "principal": principal_id,
                    "key": f"service-{service_id}",
                    "actor": actor_id,
                },
            )

        identity = await service.authenticate_service(
            bearer_token=access_token, tenant_id=tenant_id
        )
        assert identity.principal_id == principal_id
        assert identity.selected_tenant_id == tenant_id
        assert (
            await authorization_reader.load(
                principal_id=principal_id,
                actor_type=ActorType.SERVICE,
                authentication_method=AuthenticationMethod.SERVICE_BEARER,
                tenant_id=tenant_id,
                correlation_id="s4-service-active",
                trace_id="s4-service-active",
            )
            is not None
        )

        with pytest.raises(GridCrewError, match="not enabled"):
            await service.authenticate_service(
                bearer_token=denied_access_token, tenant_id=tenant_id
            )

        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE service_identities SET status = 'disabled' WHERE id = :id"),
                {"id": service_id},
            )
        with pytest.raises(GridCrewError, match="not enabled"):
            await service.authenticate_service(bearer_token=access_token, tenant_id=tenant_id)
        assert (
            await authorization_reader.load(
                principal_id=principal_id,
                actor_type=ActorType.SERVICE,
                authentication_method=AuthenticationMethod.SERVICE_BEARER,
                tenant_id=tenant_id,
                correlation_id="s4-service-disabled",
                trace_id="s4-service-disabled",
            )
            is None
        )
    finally:
        await service.close()
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM service_identities WHERE id = :id"), {"id": service_id}
            )
            await connection.execute(
                text("DELETE FROM tenant_memberships WHERE id = :id"), {"id": membership_id}
            )
            await connection.execute(
                text("DELETE FROM external_identities WHERE id = :id"), {"id": external_id}
            )
            await connection.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant_id})
            await connection.execute(
                text("DELETE FROM principals WHERE id IN (:principal, :actor)"),
                {"principal": principal_id, "actor": actor_id},
            )
        await engine.dispose()
        await fixture_engine.dispose()
