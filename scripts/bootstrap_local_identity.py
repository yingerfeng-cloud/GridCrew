"""Create the explicitly controlled local tenant and identity mappings."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from gridcrew_application import BASELINE_ROLE_ACTIONS, policy_checksum
from gridcrew_config import Environment, Settings, load_settings
from gridcrew_persistence import create_database_engine
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.ext.asyncio import AsyncConnection


@dataclass(frozen=True, slots=True)
class HumanSeed:
    subject: str
    display_name: str
    email: str


SYSTEM_ID = uuid5(NAMESPACE_URL, "gridcrew:local:bootstrap-system")
TENANT_ID = uuid5(NAMESPACE_URL, "gridcrew:local:tenant")
LOCAL_ADMIN_SUBJECT = "22000000-0000-4000-8000-000000000001"
LOCAL_ORGANIZATION_ID = uuid5(NAMESPACE_URL, "gridcrew:local:test-organization")
LOCAL_WORKSPACE_ID = uuid5(NAMESPACE_URL, "gridcrew:local:test-workspace")


# Explicit first-install fixture for the existing controlled local initializer.
M3_INITIAL_ROLE_KEY = "m3-acceptance-operator-initial-v1"
M3_INITIAL_PROFILE = "gridcrew.local.m3-acceptance-operator.initial.v1"
M3_INITIAL_ACTIONS = (
    "autonomy_policy:manage",
    "autonomy_policy:read",
    "connector:manage",
    "connector:publish",
    "connector:read",
    "connector:test",
    "data_scope_policy:manage",
    "data_scope_policy:read",
    "employee_assembly:manage",
    "employee_assembly:read",
    "employee_release:activate",
    "employee_release:publish",
    "employee_release:revoke",
    "employee_release:rollback",
    "evaluation:manage",
    "evaluation:read",
    "evaluation:run",
    "knowledge_snapshot:manage",
    "knowledge_snapshot:read",
    "memory_policy:manage",
    "memory_policy:read",
    "model_input:export",
    "model_policy:manage",
    "model_policy:read",
    "prompt_template:manage",
    "prompt_template:read",
    "skill:manage",
    "skill:publish",
    "skill:read",
    "skill:test",
    "task:resolve_publication",
    "tool:manage",
    "tool:publish",
    "tool:read",
    "tool:test",
    "workflow_definition:manage",
    "workflow_definition:publish",
    "workflow_definition:read",
    "workflow_definition:test",
)


@dataclass(frozen=True, slots=True)
class M3AcceptanceBootstrap:
    """Initial fixture provenance, not runtime approval or a model-send credential."""

    source_sha256: str
    initialization_plan_sha256: str
    request_id: UUID
    reason: str

    def __post_init__(self) -> None:
        for value in (self.source_sha256, self.initialization_plan_sha256):
            if not isinstance(value, str) or re.fullmatch(r"[0-9a-f]{64}", value) is None:
                raise ValueError("an explicit source and initialization plan checksum are required")
        if not isinstance(self.request_id, UUID) or self.request_id.int == 0:
            raise ValueError("an explicit non-nil initialization request is required")
        if not isinstance(self.reason, str) or not self.reason.strip() or len(self.reason) > 512:
            raise ValueError("a bounded explicit initialization reason is required")


def _require_initial_m3_arguments(humans: list[HumanSeed], profile: M3AcceptanceBootstrap) -> None:
    from gridcrew_application.access_control import NON_DELEGABLE_ACTIONS
    from gridcrew_application.policy import M3_AUTHORING_ACTIONS

    from scripts.m3_database_support import source_fingerprint

    if not isinstance(profile, M3AcceptanceBootstrap):
        raise ValueError("the explicit initial M3 acceptance profile is required")
    subjects = [human.subject for human in humans]
    if subjects.count(LOCAL_ADMIN_SUBJECT) != 1 or len(set(subjects)) != len(subjects):
        raise ValueError("the initial local administrator must be explicitly present once")
    if profile.source_sha256 != source_fingerprint():
        raise ValueError("the initialization source changed; prepare a new source binding")
    if not set(M3_INITIAL_ACTIONS) <= M3_AUTHORING_ACTIONS or set(M3_INITIAL_ACTIONS) & (
        NON_DELEGABLE_ACTIONS | {"*"}
    ):
        raise ValueError("the explicit initial action profile is invalid")


def _require_local_m3_settings(settings: Settings) -> None:
    if (
        settings.env not in {Environment.DEVELOPMENT, Environment.TEST}
        or settings.oidc_enable_test_provider is not True
        or settings.oidc_provider_mode != "test-start-dev"
    ):
        raise SystemExit("Initial M3 authorization requires the local development/test provider")
    try:
        database = make_url(settings.database_url.get_secret_value())
        issuer = urlsplit(settings.oidc_issuer)
        valid = (
            database.drivername == "postgresql+asyncpg"
            and database.host == "127.0.0.1"
            and database.username in {"gridcrew", "gridcrew_migrator"}
            and bool(database.password)
            and isinstance(database.database, str)
            and re.fullmatch(
                r"gridcrew(?:_test(?:_[a-z0-9_]{1,48})?|_m3_[a-z0-9_]{1,48})?",
                database.database,
            )
            is not None
            and database.port is not None
            and 1024 <= database.port <= 65535
            and not database.query
            and issuer.scheme == "http"
            and issuer.hostname == "127.0.0.1"
            and issuer.port is not None
            and 1024 <= issuer.port <= 65535
            and issuer.path == "/realms/gridcrew-local"
            and issuer.username is None
            and issuer.password is None
            and not issuer.query
            and not issuer.fragment
        )
    except (ArgumentError, TypeError, ValueError):
        valid = False
    if not valid:
        # Never echo a connection URL, secret or external identity value.
        raise SystemExit("Initial M3 authorization requires explicit local fixture endpoints")


async def _require_fresh_m3_database(connection: AsyncConnection) -> None:
    from scripts.m3_database_support import migration_head

    version_rows = await connection.execute(text("SELECT version_num FROM alembic_version"))
    if list(version_rows.scalars().all()) != [migration_head()]:
        raise RuntimeError("initial M3 authorization requires the current migrated database")
    existing = await connection.scalar(
        text(
            "SELECT EXISTS (SELECT 1 FROM tenants) "
            "OR EXISTS (SELECT 1 FROM principals) "
            "OR EXISTS (SELECT 1 FROM audit_events) "
            "OR EXISTS (SELECT 1 FROM outbox_events)"
        )
    )
    if existing is not False:
        raise RuntimeError(
            "initial M3 authorization requires an empty local database; "
            "read the original initialization receipt instead of reseeding"
        )


async def _seed_initial_m3_profile(
    connection: AsyncConnection,
    human_principals: dict[str, UUID],
    profile: M3AcceptanceBootstrap,
) -> None:
    from gridcrew_persistence.models import AuditEvent, OutboxEvent
    from sqlalchemy import insert

    principal_id = human_principals[LOCAL_ADMIN_SUBJECT]
    role_id = await _seed_role_policy(connection, M3_INITIAL_ROLE_KEY, M3_INITIAL_ACTIONS)
    await _seed_role_assignment(connection, principal_id, role_id, M3_INITIAL_ROLE_KEY)
    policy_id = uuid5(NAMESPACE_URL, f"gridcrew:local:policy:{M3_INITIAL_ROLE_KEY}")
    assignment_id = uuid5(
        NAMESPACE_URL, f"gridcrew:local:role-assignment:{principal_id}:{M3_INITIAL_ROLE_KEY}"
    )
    policy_digest = policy_checksum(effect="allow", actions=M3_INITIAL_ACTIONS, conditions={})
    # This is the first fixture installation by the actual bootstrap System principal,
    # not a fabricated ActorContext or an existing user's self-assignment permission.
    result: dict[str, object] = {
        "profile": M3_INITIAL_PROFILE,
        "tenant_id": str(TENANT_ID),
        "principal_id": str(principal_id),
        "role_id": str(role_id),
        "policy_id": str(policy_id),
        "policy_version": 1,
        "policy_checksum": policy_digest,
        "explicit_actions": list(M3_INITIAL_ACTIONS),
        "source_sha256": profile.source_sha256,
        "initialization_plan_sha256": profile.initialization_plan_sha256,
        "request_id": str(profile.request_id),
        "model_runtime_started": False,
        "evaluation_or_publication_qualification_issued": False,
    }
    request_digest = hashlib.sha256(
        json.dumps(result, ensure_ascii=True, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    now = datetime.now(UTC)
    reason = "Initial local M3 acceptance fixture: " + profile.reason
    await connection.execute(
        insert(AuditEvent).values(
            id=uuid4(),
            tenant_id=TENANT_ID,
            organization_id=None,
            workspace_id=None,
            actor_id=SYSTEM_ID,
            actor_type="system",
            action="role_assignment:manage",
            object_type="role_assignment",
            object_id=assignment_id,
            before_summary=None,
            after_summary=result,
            reason=reason,
            result="success",
            policy_versions=[],
            schema_version=1,
            correlation_id=str(profile.request_id),
            trace_id=profile.request_id.hex,
            occurred_at=now,
        )
    )
    await connection.execute(
        insert(OutboxEvent).values(
            event_id=uuid4(),
            event_type="gridcrew.role_assignment.manage.v1",
            schema_version=1,
            tenant_id=TENANT_ID,
            organization_id=None,
            workspace_id=None,
            actor_id=SYSTEM_ID,
            actor_type="system",
            occurred_at=now,
            producer="gridcrew-local-bootstrap",
            correlation_id=str(profile.request_id),
            causation_id=None,
            trace_id=profile.request_id.hex,
            idempotency_key=f"local:m3-initial-profile:{profile.request_id}",
            aggregate_type="role_assignment",
            aggregate_id=assignment_id,
            aggregate_version=1,
            payload={
                "aggregate_id": str(assignment_id),
                "aggregate_version": 1,
                "request_digest": request_digest,
                "result": result,
            },
            status="pending",
            attempt_count=0,
            available_at=now,
            lease_owner=None,
            lease_expires_at=None,
            last_error_code=None,
        )
    )


def parse_human(value: str) -> HumanSeed:
    parts = value.split("=", maxsplit=2)
    if len(parts) != 3 or not all(parts):
        raise argparse.ArgumentTypeError("expected SUBJECT=DISPLAY_NAME=EMAIL")
    return HumanSeed(subject=parts[0], display_name=parts[1], email=parts[2])


async def bootstrap(
    humans: list[HumanSeed],
    service_subject: str,
    *,
    initial_m3_profile: M3AcceptanceBootstrap | None = None,
) -> None:
    if initial_m3_profile is not None:
        _require_initial_m3_arguments(humans, initial_m3_profile)
    settings = load_settings()
    if settings.env is Environment.PRODUCTION or not settings.oidc_enable_test_provider:
        raise SystemExit("Local identity bootstrap is disabled outside an enabled test provider")
    if initial_m3_profile is not None:
        _require_local_m3_settings(settings)
    engine = create_database_engine(settings)
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": "gridcrew:local:identity-bootstrap"},
            )
            if initial_m3_profile is not None:
                await _require_fresh_m3_database(connection)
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
            await _seed_platform_fixture(connection)
            await _seed_authorization_baseline(
                connection,
                human_principals=human_principals,
                service_principal=service_principal,
            )
            if initial_m3_profile is not None:
                await _seed_initial_m3_profile(connection, human_principals, initial_m3_profile)
                _require_initial_m3_arguments(humans, initial_m3_profile)
    finally:
        await engine.dispose()


async def _seed_platform_fixture(connection: AsyncConnection) -> None:
    await connection.execute(
        text(
            "INSERT INTO organizations "
            "(id, tenant_id, business_key, name, parent_id, status, version, created_by, "
            "updated_by) VALUES "
            "(:id, :tenant, 'local-test-operations', 'Local Test Operations', NULL, "
            "'active', 1, :actor, :actor) ON CONFLICT (id) DO NOTHING"
        ),
        {"id": LOCAL_ORGANIZATION_ID, "tenant": TENANT_ID, "actor": SYSTEM_ID},
    )
    await connection.execute(
        text(
            "INSERT INTO workspaces "
            "(id, tenant_id, organization_id, business_key, name, status, version, "
            "created_by, updated_by) VALUES "
            "(:id, :tenant, :organization, 'local-test-artifacts', "
            "'Local Test Artifact Workspace', 'active', 1, :actor, :actor) "
            "ON CONFLICT (id) DO NOTHING"
        ),
        {
            "id": LOCAL_WORKSPACE_ID,
            "tenant": TENANT_ID,
            "organization": LOCAL_ORGANIZATION_ID,
            "actor": SYSTEM_ID,
        },
    )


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
    parser.add_argument("--initialize-m3-acceptance-operator", action="store_true")
    parser.add_argument("--initialization-source-sha256")
    parser.add_argument("--initialization-plan-sha256")
    parser.add_argument("--initialization-request-id", type=UUID)
    parser.add_argument("--initialization-reason")
    arguments = parser.parse_args()
    values = (
        arguments.initialization_source_sha256,
        arguments.initialization_plan_sha256,
        arguments.initialization_request_id,
        arguments.initialization_reason,
    )
    profile = None
    if arguments.initialize_m3_acceptance_operator:
        if not all(value is not None for value in values):
            parser.error("initial M3 authorization needs source, plan, request and reason")
        try:
            profile = M3AcceptanceBootstrap(*values)
        except ValueError as error:
            parser.error(str(error))
    elif any(value is not None for value in values):
        parser.error("initialization references require explicit initial M3 profile selection")
    asyncio.run(bootstrap(arguments.human, arguments.service_subject, initial_m3_profile=profile))
    print(f"Local tenant initialized: {TENANT_ID}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
