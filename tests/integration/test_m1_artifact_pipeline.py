from __future__ import annotations

import asyncio
import hashlib
import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from botocore.exceptions import ClientError  # type: ignore[import-untyped]
from gridcrew_application import (
    Action,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    policy_checksum,
)
from gridcrew_config import Environment, Settings
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
)
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[2]


def infrastructure() -> tuple[str, str, Settings]:
    migration_url = os.environ.get("GRIDCREW_TEST_DATABASE_URL")
    application_url = os.environ.get("GRIDCREW_TEST_APP_DATABASE_URL")
    endpoint = os.environ.get("GRIDCREW_TEST_S3_ENDPOINT")
    access_key = os.environ.get("GRIDCREW_TEST_S3_ACCESS_KEY")
    secret_key = os.environ.get("GRIDCREW_TEST_S3_SECRET_KEY")
    if not all((migration_url, application_url, endpoint, access_key, secret_key)):
        pytest.skip("isolated PostgreSQL and S3 test settings are required")
    assert migration_url is not None
    assert application_url is not None
    assert endpoint is not None
    assert access_key is not None
    assert secret_key is not None
    if not migration_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("artifact integration refuses to alter a non-gridcrew_test database")
    if not application_url.rsplit("/", maxsplit=1)[-1].startswith("gridcrew_test"):
        pytest.fail("artifact integration requires a gridcrew_test application database")
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr(application_url),
        s3_endpoint=endpoint,
        s3_access_key=SecretStr(access_key),
        s3_secret_key=SecretStr(secret_key),
        # One isolated bucket avoids one SeaweedFS collection/volume per test;
        # tenant UUIDs and deterministic object prefixes still isolate every run.
        s3_bucket="gridcrew-m1-artifacts-round5",
    )
    return migration_url, application_url, settings


async def content_chunks(payload: bytes) -> AsyncIterator[bytes]:
    midpoint = max(len(payload) // 2, 1)
    yield payload[:midpoint]
    yield payload[midpoint:]


async def seed_artifact_actor(
    migration_url: str,
) -> tuple[UUID, UUID, UUID, UUID, UUID]:
    fixture_engine = create_async_engine(migration_url)
    system_id = uuid4()
    actor_id = uuid4()
    membership_id = uuid4()
    tenant_id = uuid4()
    organization_id = uuid4()
    workspace_id = uuid4()
    role_id = uuid4()
    policy_id = uuid4()
    actions = tuple(
        action.value
        for action in (
            Action.ARTIFACT_READ,
            Action.ARTIFACT_CREATE,
            Action.ARTIFACT_CREATE_VERSION,
            Action.ARTIFACT_DOWNLOAD,
            Action.EVIDENCE_READ,
            Action.EVIDENCE_CREATE,
            Action.ARTIFACT_EVIDENCE_LINK,
            Action.ARTIFACT_EVIDENCE_UNLINK,
        )
    )
    checksum = policy_checksum(effect="allow", actions=actions, conditions={})
    try:
        async with fixture_engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO principals (id, actor_type, status, display_name, version) "
                    "VALUES (:system, 'system', 'active', 'Artifact fixture', 1), "
                    "(:actor, 'human', 'active', 'Artifact operator', 1)"
                ),
                {"system": system_id, "actor": actor_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenants "
                    "(id, business_key, name, status, version, created_by, updated_by) VALUES "
                    "(:tenant, :key, 'Artifact tenant', 'active', 1, :system, :system)"
                ),
                {"tenant": tenant_id, "key": f"artifact-{tenant_id}", "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO tenant_memberships "
                    "(id, tenant_id, principal_id, status, version, created_by, updated_by) "
                    "VALUES (:membership, :tenant, :actor, 'active', 1, :system, :system)"
                ),
                {
                    "membership": membership_id,
                    "tenant": tenant_id,
                    "actor": actor_id,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO organizations "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:organization, :tenant, 'operations', 'Operations', 'active', 1, "
                    ":system, :system)"
                ),
                {
                    "organization": organization_id,
                    "tenant": tenant_id,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO workspaces "
                    "(id, tenant_id, organization_id, business_key, name, status, version, "
                    "created_by, updated_by) VALUES "
                    "(:workspace, :tenant, :organization, 'reports', 'Reports', 'active', 1, "
                    ":system, :system)"
                ),
                {
                    "workspace": workspace_id,
                    "tenant": tenant_id,
                    "organization": organization_id,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO access_roles "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:role, :tenant, 'artifact_operator', 'Artifact operator', 'active', "
                    "1, :system, :system)"
                ),
                {"role": role_id, "tenant": tenant_id, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policies "
                    "(id, tenant_id, business_key, current_version, created_by, updated_by) "
                    "VALUES (:policy, :tenant, 'artifact-policy', NULL, :system, :system)"
                ),
                {"policy": policy_id, "tenant": tenant_id, "system": system_id},
            )
            await connection.execute(
                text(
                    "INSERT INTO permission_policy_versions "
                    "(tenant_id, policy_id, version, effect, actions, conditions, schema_version, "
                    "checksum, created_by) VALUES "
                    "(:tenant, :policy, 1, 'allow', CAST(:actions AS jsonb), '{}'::jsonb, 1, "
                    ":checksum, :system)"
                ),
                {
                    "tenant": tenant_id,
                    "policy": policy_id,
                    "actions": json.dumps(actions),
                    "checksum": checksum,
                    "system": system_id,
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
                    "INSERT INTO role_policy_bindings "
                    "(tenant_id, role_id, policy_id, policy_version, created_by) "
                    "VALUES (:tenant, :role, :policy, 1, :system)"
                ),
                {
                    "tenant": tenant_id,
                    "role": role_id,
                    "policy": policy_id,
                    "system": system_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "workspace_id, status, version, created_by, updated_by) VALUES "
                    "(:assignment, :tenant, :actor, :role, 'tenant', NULL, NULL, 'active', 1, "
                    ":system, :system)"
                ),
                {
                    "assignment": uuid4(),
                    "tenant": tenant_id,
                    "actor": actor_id,
                    "role": role_id,
                    "system": system_id,
                },
            )
    finally:
        await fixture_engine.dispose()
    return actor_id, membership_id, tenant_id, organization_id, workspace_id


@pytest.mark.integration
async def test_artifact_upload_is_durable_idempotent_and_downloadable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    migration_url, application_url, settings = infrastructure()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), "base")
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    actor_id, _, tenant_id, organization_id, workspace_id = await seed_artifact_actor(migration_url)
    application_engine = create_async_engine(application_url)
    object_store = S3ObjectStore(settings)
    await asyncio.to_thread(object_store.ensure_bucket)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(application_engine),
        SqlSecurityAuditWriter.from_engine(application_engine),
    )
    service = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(application_engine),
        object_store,
        environment="test",
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    subject = AuthorizationSubject(
        principal_id=actor_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        source_fingerprint="artifact-integration",
        correlation_id="artifact-correlation",
        trace_id="a" * 32,
    )
    payload = b'{"report":"validated"}'
    try:
        artifact = await service.create_artifact(
            subject,
            workspace_id=workspace_id,
            business_key="validated-report",
            title="Validated report",
            idempotency_key="create-artifact-1",
        )
        assert (artifact.organization_id, artifact.workspace_id, artifact.current_version) == (
            organization_id,
            workspace_id,
            None,
        )
        for requested_workspace in (None, workspace_id, uuid4()):
            page = await service.list_artifacts(
                subject, workspace_id=requested_workspace, limit=1, cursor=None
            )
            expected = (artifact.id,) if requested_workspace in (None, workspace_id) else ()
            assert tuple(row.id for row in page.items) == expected
            assert page.total == len(expected) and page.next_cursor is None

        uploaded = await service.upload_version(
            subject,
            artifact.id,
            filename="report.json",
            media_type="application/json",
            chunks=content_chunks(payload),
            expected_checksum=hashlib.sha256(payload).hexdigest(),
            idempotency_key="upload-artifact-1",
        )
        assert uploaded.state == "committed"
        assert uploaded.artifact_version.storage_status == "available"
        assert uploaded.artifact_version.scan_status == "not_scanned"
        assert uploaded.evidence.verification_status == "verified"
        assert uploaded.evidence.verification_details["system_verification"] == {
            "checksum_algorithm": "sha256",
            "size_bytes": len(payload),
            "content_type_validated": True,
            "malware_scan": "not_scanned",
        }
        assert (
            object_store.head(uploaded.artifact_version.object_key).checksum
            == hashlib.sha256(payload).hexdigest()
        )
        with pytest.raises(ClientError):
            object_store.head(uploaded.staging_key)

        replay = await service.upload_version(
            subject,
            artifact.id,
            filename="report.json",
            media_type="application/json",
            chunks=content_chunks(payload),
            expected_checksum=hashlib.sha256(payload).hexdigest(),
            idempotency_key="upload-artifact-1",
        )
        assert replay.upload_id == uploaded.upload_id
        assert replay.evidence.id == uploaded.evidence.id
        assert replay.artifact_version.version == 1
        with pytest.raises(ClientError):
            object_store.head(replay.staging_key)

        download = await service.download(subject, artifact.id, 1)
        assert download.content == payload
        assert download.filename.endswith("-v1.json")

        second_payload = b"second version"
        third_payload = b"third version"
        second, third = await asyncio.gather(
            service.upload_version(
                subject,
                artifact.id,
                filename="second.txt",
                media_type="text/plain",
                chunks=content_chunks(second_payload),
                expected_checksum=None,
                idempotency_key="upload-artifact-2",
            ),
            service.upload_version(
                subject,
                artifact.id,
                filename="third.txt",
                media_type="text/plain",
                chunks=content_chunks(third_payload),
                expected_checksum=None,
                idempotency_key="upload-artifact-3",
            ),
        )
        assert {second.artifact_version.version, third.artifact_version.version} == {2, 3}
        refreshed = await service.get_artifact(subject, artifact.id)
        assert refreshed.current_version == 3

        async with application_engine.connect() as connection:
            counts = (
                await connection.execute(
                    text(
                        "SELECT "
                        "(SELECT count(*) FROM artifact_versions), "
                        "(SELECT count(*) FROM evidence), "
                        "(SELECT count(*) FROM artifact_evidence_links), "
                        "(SELECT count(*) FROM artifact_uploads), "
                        "(SELECT count(*) FROM audit_events), "
                        "(SELECT count(*) FROM outbox_events)"
                    )
                )
            ).one()
            assert tuple(counts) == (3, 3, 3, 3, 4, 4)
    finally:
        await application_engine.dispose()
