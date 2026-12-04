from __future__ import annotations

import asyncio
import hashlib
import os
import secrets
from datetime import UTC, datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlparse
from uuid import NAMESPACE_URL, uuid4, uuid5

import httpx2
import pytest
from alembic import command
from alembic.config import Config
from gridcrew_api.authentication import OidcProvider
from gridcrew_config import Environment, Settings
from gridcrew_persistence import AuthenticationStore
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[2]


class LoginFormParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.action: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "form" and values.get("id") == "kc-form-login":
            self.action = values.get("action")


def integration_values() -> tuple[str, str, str, str, str]:
    values = (
        os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
        or os.environ.get("GRIDCREW_TEST_DATABASE_URL"),
        os.environ.get("GRIDCREW_TEST_KEYCLOAK_URL"),
        os.environ.get("GRIDCREW_OIDC_CLIENT_SECRET"),
        os.environ.get("GRIDCREW_KEYCLOAK_LOCAL_ADMIN_PASSWORD"),
        os.environ.get("GRIDCREW_KEYCLOAK_LOCAL_ADMIN_USERNAME", "local-admin"),
    )
    if not all(values):
        pytest.skip(
            "isolated application database and real Keycloak human login credentials are required"
        )
    database_url, keycloak_url, client_secret, password, username = values
    assert database_url and keycloak_url and client_secret and password and username
    if not database_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("OIDC integration tests refuse to alter a non-gridcrew_test database")
    return database_url, keycloak_url.rstrip("/"), client_secret, password, username


@pytest.mark.integration
async def test_real_authorization_code_pkce_login_maps_only_enabled_human(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_url, keycloak_url, client_secret, password, username = integration_values()
    migration_url = os.environ.get("GRIDCREW_TEST_MIGRATION_DATABASE_URL", database_url)
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", database_url)
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(database_url),
        s3_access_key=SecretStr("integration-access"),
        s3_secret_key=SecretStr("integration-secret"),
        oidc_issuer=f"{keycloak_url}/realms/gridcrew-local",
        oidc_authorization_endpoint=(
            f"{keycloak_url}/realms/gridcrew-local/protocol/openid-connect/auth"
        ),
        oidc_token_endpoint=(f"{keycloak_url}/realms/gridcrew-local/protocol/openid-connect/token"),
        oidc_jwks_uri=f"{keycloak_url}/realms/gridcrew-local/protocol/openid-connect/certs",
        oidc_client_secret=SecretStr(client_secret),
        api_public_base_url="http://127.0.0.1:8000",
        oidc_clock_skew_seconds=5,
    )
    provider = OidcProvider(settings)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    authorization_url = provider.authorization_url(
        state=secrets.token_urlsafe(32), nonce=nonce, verifier=verifier
    )
    async with httpx2.AsyncClient(timeout=10, follow_redirects=False, trust_env=False) as client:
        login_page = await client.get(authorization_url)
        login_page.raise_for_status()
        parser = LoginFormParser()
        parser.feed(login_page.text)
        assert parser.action is not None
        # Keycloak deliberately marks even local realm transaction cookies Secure.
        # httpx does not implement the browser localhost exception, so preserve the
        # exact received cookies explicitly for this loopback-only integration client.
        cookie_header = "; ".join(f"{cookie.name}={cookie.value}" for cookie in client.cookies.jar)
        login = await client.post(
            urljoin(str(login_page.url), parser.action),
            data={"username": username, "password": password, "credentialId": ""},
            headers={"Cookie": cookie_header},
        )
        assert login.status_code in {302, 303}
        location = login.headers["location"]
        code = parse_qs(urlparse(location).query)["code"][0]

    id_token = await provider.exchange_code(
        code=code,
        verifier=verifier,
        redirect_uri=settings.oidc_redirect_uri,
    )
    claims = await provider.verify_id_token(id_token, nonce=nonce)
    subject = str(claims["sub"])

    engine = create_async_engine(database_url)
    fixture_engine = create_async_engine(migration_url)
    async with fixture_engine.begin() as connection:
        expected_local_principal = uuid5(NAMESPACE_URL, f"gridcrew:local:human:{subject}")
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
                text("DELETE FROM browser_sessions WHERE principal_id = :id"),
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
                text("DELETE FROM user_profiles WHERE principal_id = :id"), {"id": existing}
            )
            await connection.execute(
                text("DELETE FROM principals WHERE id = :id"), {"id": existing}
            )
    store = AuthenticationStore.from_engine(engine)
    actor_id = uuid4()
    tenant_id = uuid4()
    principal_id = uuid4()
    membership_id = uuid4()
    external_id = uuid4()
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:actor, 'system', 'active', 'OIDC fixture', 1), "
                    "(:principal, 'human', 'active', 'OIDC human', 1)"
                ),
                {"actor": actor_id, "principal": principal_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO user_profiles (principal_id, email, display_name) "
                    "VALUES (:principal, 'oidc-human@gridcrew.invalid', 'OIDC human')"
                ),
                {"principal": principal_id},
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
                    "(id, issuer, subject, principal_id) "
                    "VALUES (:id, :issuer, :subject, :principal)"
                ),
                {
                    "id": external_id,
                    "issuer": settings.oidc_issuer,
                    "subject": subject,
                    "principal": principal_id,
                },
            )

        identity = await store.resolve_human_identity(
            issuer=settings.oidc_issuer,
            subject=subject,
            now=datetime.now(UTC),
        )
        assert identity is not None
        assert identity.principal_id == principal_id
        assert identity.selected_tenant_id == tenant_id

        session_token = secrets.token_urlsafe(32)
        csrf_token = secrets.token_urlsafe(32)
        now = datetime.now(UTC)
        await store.create_browser_session(
            session_hash=hashlib.sha256(session_token.encode()).digest(),
            identity=identity,
            csrf_hash=hashlib.sha256(csrf_token.encode()).digest(),
            idle_expires_at=now + timedelta(minutes=30),
            absolute_expires_at=now + timedelta(hours=8),
            now=now,
        )
        assert (
            await store.authenticate_browser_session(
                session_hash=hashlib.sha256(session_token.encode()).digest(),
                now=now,
                next_idle_expires_at=now + timedelta(minutes=30),
            )
            is not None
        )

        async with engine.begin() as connection:
            await connection.execute(
                text("UPDATE tenant_memberships SET status = 'disabled' WHERE id = :id"),
                {"id": membership_id},
            )
        disabled = await store.resolve_human_identity(
            issuer=settings.oidc_issuer,
            subject=subject,
            now=datetime.now(UTC),
        )
        assert disabled is None
        assert (
            await store.authenticate_browser_session(
                session_hash=hashlib.sha256(session_token.encode()).digest(),
                now=datetime.now(UTC),
                next_idle_expires_at=datetime.now(UTC) + timedelta(minutes=30),
            )
            is None
        )
    finally:
        await provider.close()
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text("DELETE FROM browser_sessions WHERE principal_id = :id"),
                {"id": principal_id},
            )
            await connection.execute(
                text("DELETE FROM tenant_memberships WHERE id = :id"), {"id": membership_id}
            )
            await connection.execute(
                text("DELETE FROM external_identities WHERE id = :id"), {"id": external_id}
            )
            await connection.execute(
                text("DELETE FROM user_profiles WHERE principal_id = :id"),
                {"id": principal_id},
            )
            await connection.execute(text("DELETE FROM tenants WHERE id = :id"), {"id": tenant_id})
            await connection.execute(
                text("DELETE FROM principals WHERE id IN (:principal, :actor)"),
                {"principal": principal_id, "actor": actor_id},
            )
        await engine.dispose()
        await fixture_engine.dispose()
