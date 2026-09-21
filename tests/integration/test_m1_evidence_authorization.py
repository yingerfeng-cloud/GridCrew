from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import (
    Action,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    ResourceNotFound,
    policy_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.integration.test_m1_artifact_pipeline import (
    ROOT,
    infrastructure,
    seed_artifact_actor,
)


async def seed_scoped_evidence_facts(
    migration_url: str,
    *,
    admin_id: UUID,
    tenant_id: UUID,
    organization_id: UUID,
    workspace_a: UUID,
) -> tuple[UUID, UUID, UUID, UUID, UUID, UUID]:
    engine = create_async_engine(migration_url)
    workspace_b = uuid4()
    limited_actor = uuid4()
    role_id = uuid4()
    policy_id = uuid4()
    artifact_id = uuid4()
    evidence_a = uuid4()
    evidence_b = uuid4()
    other_tenant = uuid4()
    other_organization = uuid4()
    other_workspace = uuid4()
    other_evidence = uuid4()
    actions = tuple(
        action.value
        for action in (
            Action.ARTIFACT_READ,
            Action.ARTIFACT_EVIDENCE_LINK,
            Action.ARTIFACT_EVIDENCE_UNLINK,
            Action.EVIDENCE_READ,
        )
    )
    checksum = policy_checksum(effect="allow", actions=actions, conditions={})
    try:
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO workspaces "
                    "(id, tenant_id, organization_id, business_key, name, status, version, "
                    "created_by, updated_by) VALUES "
                    "(:workspace, :tenant, :organization, 'restricted', 'Restricted', "
                    "'active', 1, :actor, :actor)"
                ),
                {
                    "workspace": workspace_b,
                    "tenant": tenant_id,
                    "organization": organization_id,
                    "actor": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:actor, 'human', 'active', 'Scoped evidence reader', 1)"
                ),
                {"actor": limited_actor},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:id, :tenant, :actor, 'active', 1, :admin, :admin)"
                ),
                {
                    "id": uuid4(),
                    "tenant": tenant_id,
                    "actor": limited_actor,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO access_roles "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:role, :tenant, 'scoped_evidence', 'Scoped evidence', 'active', 1, "
                    ":admin, :admin)"
                ),
                {
                    "role": role_id,
                    "tenant": tenant_id,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policies "
                    "(id, tenant_id, business_key, current_version, created_by, updated_by) "
                    "VALUES (:policy, :tenant, 'scoped-evidence-policy', NULL, :admin, :admin)"
                ),
                {
                    "policy": policy_id,
                    "tenant": tenant_id,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policy_versions "
                    "(tenant_id, policy_id, version, effect, actions, conditions, schema_version, "
                    "checksum, created_by) VALUES "
                    "(:tenant, :policy, 1, 'allow', CAST(:actions AS jsonb), '{}'::jsonb, 1, "
                    ":checksum, :admin)"
                ),
                {
                    "tenant": tenant_id,
                    "policy": policy_id,
                    "actions": json.dumps(actions),
                    "checksum": checksum,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO role_policy_bindings "
                    "(tenant_id, role_id, policy_id, policy_version, created_by) "
                    "VALUES (:tenant, :role, :policy, 1, :admin)"
                ),
                {
                    "tenant": tenant_id,
                    "role": role_id,
                    "policy": policy_id,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "UPDATE permission_policies SET current_version = 1 "
                    "WHERE tenant_id = :tenant AND id = :policy"
                ),
                {"tenant": tenant_id, "policy": policy_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "workspace_id, status, version, created_by, updated_by) VALUES "
                    "(:id, :tenant, :actor, :role, 'workspace', NULL, :workspace, 'active', 1, "
                    ":admin, :admin)"
                ),
                {
                    "id": uuid4(),
                    "tenant": tenant_id,
                    "actor": limited_actor,
                    "role": role_id,
                    "workspace": workspace_a,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO artifacts "
                    "(id, tenant_id, workspace_id, business_key, title, status, current_version, "
                    "version, created_by, updated_by) VALUES "
                    "(:artifact, :tenant, :workspace, 'evidence-target', 'Evidence target', "
                    "'active', NULL, 1, :admin, :admin)"
                ),
                {
                    "artifact": artifact_id,
                    "tenant": tenant_id,
                    "workspace": workspace_a,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO artifact_versions "
                    "(tenant_id, artifact_id, version, object_key, checksum, size_bytes, "
                    "media_type, storage_status, scan_status, created_by) VALUES "
                    "(:tenant, :artifact, 1, :object_key, :checksum, 1, 'text/plain', "
                    "'available', 'not_scanned', :admin)"
                ),
                {
                    "artifact": artifact_id,
                    "tenant": tenant_id,
                    "workspace": workspace_a,
                    "admin": admin_id,
                    "object_key": f"test/tenants/{tenant_id}/fixtures/evidence.txt",
                    "checksum": "a" * 64,
                },
            )
            await connection.execute(
                text(
                    "UPDATE artifacts SET current_version = 1 "
                    "WHERE tenant_id = :tenant AND id = :artifact"
                ),
                {"tenant": tenant_id, "artifact": artifact_id},
            )
            for evidence_id, workspace in (
                (evidence_a, workspace_a),
                (evidence_b, workspace_b),
            ):
                await connection.execute(
                    text(
                        "INSERT INTO evidence "
                        "(id, tenant_id, organization_id, workspace_id, source_kind, source, "
                        "checksum, verification_status, verification_details, schema_version, "
                        "actor_id, correlation_id, trace_id) VALUES "
                        "(:id, :tenant, :organization, :workspace, 'fixture', 'fixture-source', "
                        ":checksum, 'unverified', '{\"system_verification\": "
                        '{"status": "not_performed"}}\'::jsonb, 1, :admin, '
                        "'evidence-fixture', :trace)"
                    ),
                    {
                        "id": evidence_id,
                        "tenant": tenant_id,
                        "organization": organization_id,
                        "workspace": workspace,
                        "checksum": evidence_id.hex.ljust(64, "0")[:64],
                        "admin": admin_id,
                        "trace": "c" * 32,
                    },
                )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                    "(:tenant, :key, 'Other tenant', 'active', 1, :admin, :admin)"
                ),
                {
                    "tenant": other_tenant,
                    "key": f"other-{other_tenant}",
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO organizations "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:organization, :tenant, 'other-org', 'Other org', 'active', 1, "
                    ":admin, :admin)"
                ),
                {
                    "tenant": other_tenant,
                    "organization": other_organization,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO workspaces "
                    "(id, tenant_id, organization_id, business_key, name, status, version, "
                    "created_by, updated_by) VALUES "
                    "(:workspace, :tenant, :organization, 'other', 'Other', 'active', 1, "
                    ":admin, :admin)"
                ),
                {
                    "tenant": other_tenant,
                    "organization": other_organization,
                    "workspace": other_workspace,
                    "admin": admin_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO evidence "
                    "(id, tenant_id, organization_id, workspace_id, source_kind, source, "
                    "checksum, verification_status, verification_details, schema_version, "
                    "actor_id, correlation_id, trace_id) VALUES "
                    "(:evidence, :tenant, :organization, :workspace, 'fixture', 'other-source', "
                    ":checksum, 'unverified', '{}'::jsonb, 1, :admin, 'other', :trace)"
                ),
                {
                    "tenant": other_tenant,
                    "organization": other_organization,
                    "workspace": other_workspace,
                    "evidence": other_evidence,
                    "checksum": "f" * 64,
                    "admin": admin_id,
                    "trace": "d" * 32,
                },
            )
    finally:
        await engine.dispose()
    return workspace_b, limited_actor, artifact_id, evidence_a, evidence_b, other_evidence


def subject(principal_id: UUID, tenant_id: UUID, marker: str) -> AuthorizationSubject:
    return AuthorizationSubject(
        principal_id=principal_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        source_fingerprint=f"evidence-{marker}",
        correlation_id=f"evidence-{marker}",
        trace_id=marker[0] * 32,
    )


@pytest.mark.integration
async def test_evidence_scope_and_link_require_independent_endpoint_authorization(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url, settings = infrastructure()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), "base")
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    admin_id, _, tenant_id, organization_id, workspace_a = await seed_artifact_actor(migration_url)
    (
        workspace_b,
        limited_actor,
        artifact_id,
        evidence_a,
        evidence_b,
        other_evidence,
    ) = await seed_scoped_evidence_facts(
        migration_url,
        admin_id=admin_id,
        tenant_id=tenant_id,
        organization_id=organization_id,
        workspace_a=workspace_a,
    )
    engine = create_async_engine(application_url)
    service = ArtifactService(
        AuthorizationService(
            SqlAuthorizationReader.from_engine(engine),
            SqlSecurityAuditWriter.from_engine(engine),
        ),
        SqlArtifactStore.from_engine(engine),
        S3ObjectStore(settings),
        environment="test",
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    limited = subject(limited_actor, tenant_id, "limited")
    admin = subject(admin_id, tenant_id, "admin")
    try:
        page = await service.list_evidence(limited, limit=50, cursor=None)
        assert {item.id for item in page.items} == {evidence_a}
        assert page.total == 1

        with pytest.raises(AuthorizationDenied):
            await service.get_evidence(limited, evidence_b)
        with pytest.raises(AuthorizationDenied):
            await service.create_evidence_link(
                limited,
                artifact_id=artifact_id,
                artifact_version=1,
                evidence_id=evidence_b,
                relation_type="supporting_fact",
                idempotency_key="limited-cross-scope-link",
            )
        with pytest.raises(ResourceNotFound):
            await service.get_evidence(admin, other_evidence)

        declared = await service.create_evidence(
            admin,
            workspace_id=workspace_b,
            source_kind="operator_declaration",
            source="external receipt claim",
            request_id="receipt-42",
            service_or_model_version=None,
            data_time=datetime.now(UTC),
            checksum="e" * 64,
            idempotency_key="create-declared-evidence",
        )
        assert declared.verification_status == "unverified"
        assert declared.verification_details["system_verification"] == {"status": "not_performed"}

        link = await service.create_evidence_link(
            admin,
            artifact_id=artifact_id,
            artifact_version=1,
            evidence_id=declared.id,
            relation_type="supporting_fact",
            idempotency_key="admin-cross-workspace-link",
        )
        assert link.status == "active"
        revoked = await service.revoke_evidence_link(
            admin,
            link.id,
            reason="Superseded by a corrected evidence record",
            idempotency_key="revoke-cross-workspace-link",
        )
        assert revoked.status == "revoked"
        assert revoked.revoked_by == admin_id

        async with engine.connect() as connection:
            counts = (
                await connection.execute(
                    text(
                        "SELECT (SELECT count(*) FROM artifact_evidence_links), "
                        "(SELECT count(*) FROM security_audit_events), "
                        "(SELECT count(*) FROM audit_events), "
                        "(SELECT count(*) FROM outbox_events)"
                    )
                )
            ).one()
            assert tuple(counts) == (1, 2, 3, 3)
    finally:
        await engine.dispose()
