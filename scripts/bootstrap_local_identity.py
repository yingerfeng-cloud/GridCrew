"""Create the explicitly controlled local tenant and identity mappings."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_config import Environment, load_settings
from gridcrew_persistence import create_database_engine
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True, slots=True)
class HumanSeed:
    subject: str
    display_name: str
    email: str


SYSTEM_ID = uuid5(NAMESPACE_URL, "gridcrew:local:bootstrap-system")
TENANT_ID = uuid5(NAMESPACE_URL, "gridcrew:local:tenant")


def parse_human(value: str) -> HumanSeed:
    parts = value.split("=", maxsplit=2)
    if len(parts) != 3 or not all(parts):
        raise argparse.ArgumentTypeError("expected SUBJECT=DISPLAY_NAME=EMAIL")
    return HumanSeed(subject=parts[0], display_name=parts[1], email=parts[2])


async def bootstrap(humans: list[HumanSeed], service_subject: str) -> None:
    settings = load_settings()
    if settings.env is Environment.PRODUCTION or not settings.oidc_enable_test_provider:
        raise SystemExit("Local identity bootstrap is disabled outside an enabled test provider")
    engine = create_database_engine(settings)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals "
                    "(id, actor_type, status, display_name, version) "
                    "VALUES (:id, 'system', 'active', 'Local bootstrap', 1) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {"id": SYSTEM_ID},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:id, 'local', 'GridCrew Local', 'active', 1, :actor, :actor) "
                    "ON CONFLICT (id) DO NOTHING"
                ),
                {"id": TENANT_ID, "actor": SYSTEM_ID},
            )
            for human in humans:
                await _seed_human(connection, settings.oidc_issuer, human)
            await _seed_service(connection, settings.oidc_issuer, service_subject)
    finally:
        await engine.dispose()


async def _seed_human(connection: AsyncConnection, issuer: str, human: HumanSeed) -> None:
    principal_id = uuid5(NAMESPACE_URL, f"gridcrew:local:human:{human.subject}")
    await connection.execute(
        text(
            "INSERT INTO principals (id, actor_type, status, display_name, version) "
            "VALUES (:id, 'human', 'active', :name, 1) ON CONFLICT (id) DO NOTHING"
        ),
        {"id": principal_id, "name": human.display_name},
    )
    await connection.execute(
        text(
            "INSERT INTO user_profiles (principal_id, email, display_name) "
            "VALUES (:id, :email, :name) ON CONFLICT (principal_id) DO NOTHING"
        ),
        {"id": principal_id, "email": human.email, "name": human.display_name},
    )
    await _seed_external_identity(connection, issuer, human.subject, principal_id)
    await _seed_membership(connection, principal_id)


async def _seed_service(connection: AsyncConnection, issuer: str, subject: str) -> None:
    principal_id = uuid5(NAMESPACE_URL, f"gridcrew:local:service:{subject}")
    await connection.execute(
        text(
            "INSERT INTO principals (id, actor_type, status, display_name, version) "
            "VALUES (:id, 'service', 'active', 'Local service', 1) "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {"id": principal_id},
    )
    await _seed_external_identity(connection, issuer, subject, principal_id)
    await _seed_membership(connection, principal_id)
    await connection.execute(
        text(
            "INSERT INTO service_identities "
            "(id, tenant_id, principal_id, business_key, credential_ref, purpose, status, "
            "version, created_by, updated_by) VALUES "
            "(:id, :tenant, :principal, 'local-service', 'keycloak:client:gridcrew-local-service', "
            "'local integration testing', 'active', 1, :actor, :actor) "
            "ON CONFLICT (tenant_id, business_key) DO NOTHING"
        ),
        {
            "id": uuid5(NAMESPACE_URL, "gridcrew:local:service-identity"),
            "tenant": TENANT_ID,
            "principal": principal_id,
            "actor": SYSTEM_ID,
        },
    )


async def _seed_external_identity(
    connection: AsyncConnection, issuer: str, subject: str, principal_id: UUID
) -> None:
    await connection.execute(
        text(
            "INSERT INTO external_identities (id, issuer, subject, principal_id) "
            "VALUES (:id, :issuer, :subject, :principal) "
            "ON CONFLICT (issuer, subject) DO NOTHING"
        ),
        {
            "id": uuid5(NAMESPACE_URL, f"gridcrew:local:external:{subject}"),
            "issuer": issuer,
            "subject": subject,
            "principal": principal_id,
        },
    )
    mapped = await connection.execute(
        text(
            "SELECT principal_id FROM external_identities "
            "WHERE issuer = :issuer AND subject = :subject"
        ),
        {"issuer": issuer, "subject": subject},
    )
    if mapped.scalar_one() != principal_id:
        raise RuntimeError("external identity is already mapped to another principal")


async def _seed_membership(connection: AsyncConnection, principal_id: UUID) -> None:
    await connection.execute(
        text(
            "INSERT INTO tenant_memberships "
            "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
            "VALUES (:id, :tenant, :principal, 'active', 1, :actor, :actor) "
            "ON CONFLICT (tenant_id, principal_id) DO NOTHING"
        ),
        {
            "id": uuid5(NAMESPACE_URL, f"gridcrew:local:membership:{principal_id}"),
            "tenant": TENANT_ID,
            "principal": principal_id,
            "actor": SYSTEM_ID,
        },
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--human",
        action="append",
        type=parse_human,
        required=True,
        help="repeatable SUBJECT=DISPLAY_NAME=EMAIL mapping",
    )
    parser.add_argument("--service-subject", required=True)
    arguments = parser.parse_args()
    asyncio.run(bootstrap(arguments.human, arguments.service_subject))
    print(f"Local tenant initialized: {TENANT_ID}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
