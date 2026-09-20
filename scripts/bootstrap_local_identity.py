"""Create the explicitly controlled local tenant and identity mappings."""

from __future__ import annotations

import argparse
import asyncio
import json
from dataclasses import dataclass
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import ACTION_CATALOG, Action, policy_checksum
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
LOCAL_ADMIN_SUBJECT = "22000000-0000-4000-8000-000000000001"
BASELINE_ROLE_ACTIONS = {
    "tenant_admin": tuple(sorted(ACTION_CATALOG)),
    "member": tuple(
        sorted(
            {
                Action.TENANT_READ.value,
                Action.ORGANIZATION_READ.value,
                Action.WORKSPACE_READ.value,
                Action.POSITION_TEMPLATE_READ.value,
                Action.POSITION_READ.value,
                Action.DIGITAL_EMPLOYEE_READ.value,
                Action.ARTIFACT_READ.value,
                Action.ARTIFACT_CREATE.value,
                Action.ARTIFACT_CREATE_VERSION.value,
                Action.ARTIFACT_DOWNLOAD.value,
                Action.EVIDENCE_READ.value,
                Action.EVIDENCE_CREATE.value,
                Action.ARTIFACT_EVIDENCE_LINK.value,
                Action.ARTIFACT_EVIDENCE_UNLINK.value,
            }
        )
    ),
    "audit_reader": tuple(
        sorted(
            {
                Action.TENANT_READ.value,
                Action.ORGANIZATION_READ.value,
                Action.WORKSPACE_READ.value,
                Action.EVIDENCE_READ.value,
                Action.AUDIT_READ.value,
            }
        )
    ),
    "service_subject": tuple(
        sorted(
            {
                Action.SYSTEM_DIAGNOSE.value,
                Action.ARTIFACT_READ.value,
                Action.ARTIFACT_CREATE.value,
                Action.ARTIFACT_CREATE_VERSION.value,
                Action.ARTIFACT_DOWNLOAD.value,
                Action.EVIDENCE_READ.value,
                Action.EVIDENCE_CREATE.value,
            }
        )
    ),
}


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
            human_principals: dict[str, UUID] = {}
            for human in humans:
                human_principals[human.subject] = await _seed_human(
                    connection, settings.oidc_issuer, human
                )
            service_principal = await _seed_service(
                connection, settings.oidc_issuer, service_subject
            )
            await _seed_authorization_baseline(
                connection,
                human_principals=human_principals,
                service_principal=service_principal,
            )
    finally:
        await engine.dispose()


async def _seed_human(connection: AsyncConnection, issuer: str, human: HumanSeed) -> UUID:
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
    return principal_id


async def _seed_service(connection: AsyncConnection, issuer: str, subject: str) -> UUID:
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
    mapped_service = await connection.scalar(
        text(
            "SELECT principal_id FROM service_identities "
            "WHERE tenant_id = :tenant AND business_key = 'local-service'"
        ),
        {"tenant": TENANT_ID},
    )
    if mapped_service != principal_id:
        raise RuntimeError("local service identity is already mapped to another principal")
    return principal_id


async def _seed_authorization_baseline(
    connection: AsyncConnection,
    *,
    human_principals: dict[str, UUID],
    service_principal: UUID,
) -> None:
    role_ids: dict[str, UUID] = {}
    for role_key, actions in BASELINE_ROLE_ACTIONS.items():
        role_ids[role_key] = await _seed_role_policy(connection, role_key, actions)
    for subject, principal_id in human_principals.items():
        role_key = "tenant_admin" if subject == LOCAL_ADMIN_SUBJECT else "member"
        await _seed_role_assignment(connection, principal_id, role_ids[role_key], role_key)
    await _seed_role_assignment(
        connection,
        service_principal,
        role_ids["service_subject"],
        "service_subject",
    )


async def _seed_role_policy(
    connection: AsyncConnection, role_key: str, actions: tuple[str, ...]
) -> UUID:
    role_id = uuid5(NAMESPACE_URL, f"gridcrew:local:role:{role_key}")
    policy_id = uuid5(NAMESPACE_URL, f"gridcrew:local:policy:{role_key}")
    checksum = policy_checksum(effect="allow", actions=actions, conditions={})
    await connection.execute(
        text(
            "INSERT INTO access_roles "
            "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
            "VALUES (:id, :tenant, :key, :name, 'active', 1, :actor, :actor) "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {
            "id": role_id,
            "tenant": TENANT_ID,
            "key": role_key,
            "name": role_key.replace("_", " ").title(),
            "actor": SYSTEM_ID,
        },
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policies "
            "(id, tenant_id, business_key, current_version, created_by, updated_by) "
            "VALUES (:id, :tenant, :key, NULL, :actor, :actor) "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {
            "id": policy_id,
            "tenant": TENANT_ID,
            "key": f"{role_key}-baseline",
            "actor": SYSTEM_ID,
        },
    )
    await connection.execute(
        text(
            "INSERT INTO permission_policy_versions "
            "(tenant_id, policy_id, version, effect, actions, conditions, schema_version, "
            "checksum, created_by) VALUES "
            "(:tenant, :policy, 1, 'allow', CAST(:actions AS jsonb), '{}'::jsonb, 1, "
            ":checksum, :actor) ON CONFLICT (tenant_id, policy_id, version) DO NOTHING"
        ),
        {
            "tenant": TENANT_ID,
            "policy": policy_id,
            "actions": json.dumps(actions),
            "checksum": checksum,
            "actor": SYSTEM_ID,
        },
    )
    stored_checksum = await connection.scalar(
        text(
            "SELECT checksum FROM permission_policy_versions "
            "WHERE tenant_id = :tenant AND policy_id = :policy AND version = 1"
        ),
        {"tenant": TENANT_ID, "policy": policy_id},
    )
    if stored_checksum != checksum:
        raise RuntimeError(f"baseline policy {role_key} differs from the frozen definition")
    await connection.execute(
        text(
            "UPDATE permission_policies SET current_version = 1, updated_by = :actor "
            "WHERE tenant_id = :tenant AND id = :policy AND current_version IS NULL"
        ),
        {"tenant": TENANT_ID, "policy": policy_id, "actor": SYSTEM_ID},
    )
    await connection.execute(
        text(
            "INSERT INTO role_policy_bindings "
            "(tenant_id, role_id, policy_id, policy_version, created_by) "
            "VALUES (:tenant, :role, :policy, 1, :actor) "
            "ON CONFLICT (tenant_id, role_id, policy_id, policy_version) DO NOTHING"
        ),
        {
            "tenant": TENANT_ID,
            "role": role_id,
            "policy": policy_id,
            "actor": SYSTEM_ID,
        },
    )
    return role_id


async def _seed_role_assignment(
    connection: AsyncConnection, principal_id: UUID, role_id: UUID, role_key: str
) -> None:
    await connection.execute(
        text(
            "INSERT INTO role_assignments "
            "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
            "workspace_id, status, created_by, updated_by) VALUES "
            "(:id, :tenant, :principal, :role, 'tenant', NULL, NULL, 'active', "
            ":actor, :actor) ON CONFLICT (id) DO NOTHING"
        ),
        {
            "id": uuid5(
                NAMESPACE_URL,
                f"gridcrew:local:role-assignment:{principal_id}:{role_key}",
            ),
            "tenant": TENANT_ID,
            "principal": principal_id,
            "role": role_id,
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
