from __future__ import annotations

import asyncio
import hashlib
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_application import (
    ArtifactObjectStore,
    ArtifactReconciliationService,
    ArtifactService,
    ArtifactStorageUnavailable,
    ArtifactStore,
    ArtifactUploadRecord,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
)
from gridcrew_domain import ActorType
from gridcrew_object_store import S3ObjectStore, StoredObjectInfo
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from tests.integration.test_m1_artifact_pipeline import (
    ROOT,
    content_chunks,
    infrastructure,
    seed_artifact_actor,
)


class RecordingObjectStore:
    def __init__(self, store: S3ObjectStore, *, fail_copy_once: bool = False) -> None:
        self.store = store
        self.fail_copy_once = fail_copy_once
        self.put_keys: list[str] = []

    def put_bytes(
        self,
        key: str,
        payload: bytes,
        *,
        media_type: str,
        checksum: str | None = None,
    ) -> None:
        self.put_keys.append(key)
        self.store.put_bytes(key, payload, media_type=media_type, checksum=checksum)

    def copy(self, source_key: str, destination_key: str) -> None:
        if self.fail_copy_once:
            self.fail_copy_once = False
            raise OSError("injected finalization failure")
        self.store.copy(source_key, destination_key)

    def head(self, key: str) -> StoredObjectInfo:
        return self.store.head(key)

    def get_bytes(self, key: str) -> bytes:
        return self.store.get_bytes(key)

    def delete(self, key: str) -> None:
        self.store.delete(key)


class FailPrepareOnceStore:
    def __init__(self, store: SqlArtifactStore) -> None:
        self.store = store
        self.failed = False

    def __getattr__(self, name: str) -> object:
        return getattr(self.store, name)

    async def prepare_upload(self, **values: Any) -> ArtifactUploadRecord:
        if not self.failed:
            self.failed = True
            raise RuntimeError("injected database failure after S3 staging")
        return await self.store.prepare_upload(**values)


async def artifact_fixture(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[
    AsyncEngine,
    AuthorizationSubject,
    UUID,
    AuthorizationService,
    ArtifactService,
    SqlArtifactStore,
    RecordingObjectStore,
]:
    migration_url, application_url, settings = infrastructure()
    monkeypatch.setenv("GRIDCREW_DATABASE_URL", migration_url)
    await asyncio.to_thread(command.downgrade, Config(ROOT / "migrations/alembic.ini"), "base")
    await asyncio.to_thread(command.upgrade, Config(ROOT / "migrations/alembic.ini"), "head")
    actor_id, _, tenant_id, _, workspace_id = await seed_artifact_actor(migration_url)
    engine = create_async_engine(application_url)
    sql_store = SqlArtifactStore.from_engine(engine)
    s3 = S3ObjectStore(settings)
    await asyncio.to_thread(s3.ensure_bucket)
    object_store = RecordingObjectStore(s3)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine),
        SqlSecurityAuditWriter.from_engine(engine),
    )
    service = ArtifactService(
        authorization,
        sql_store,
        cast(ArtifactObjectStore, object_store),
        environment="test",
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    subject = AuthorizationSubject(
        principal_id=actor_id,
        actor_type=ActorType.HUMAN,
        authentication_method=AuthenticationMethod.BROWSER_SESSION,
        tenant_id=tenant_id,
        source_fingerprint="artifact-failure-integration",
        correlation_id="artifact-failure-correlation",
        trace_id="b" * 32,
    )
    return engine, subject, workspace_id, authorization, service, sql_store, object_store


@pytest.mark.integration
async def test_s3_success_database_failure_is_retryable_without_duplicate_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (
        engine,
        subject,
        workspace_id,
        authorization,
        service,
        sql_store,
        object_store,
    ) = await artifact_fixture(monkeypatch)
    try:
        artifact = await service.create_artifact(
            subject,
            workspace_id=workspace_id,
            business_key="database-failure",
            title="Database failure recovery",
            idempotency_key="create-database-failure",
        )
        failing_service = ArtifactService(
            authorization,
            cast(ArtifactStore, FailPrepareOnceStore(sql_store)),
            cast(ArtifactObjectStore, object_store),
            environment="test",
            max_upload_bytes=10 * 1024 * 1024,
        )
        payload = b'{"failure":"database"}'
        with pytest.raises(RuntimeError, match="injected database failure"):
            await failing_service.upload_version(
                subject,
                artifact.id,
                filename="failure.json",
                media_type="application/json",
                chunks=content_chunks(payload),
                expected_checksum=hashlib.sha256(payload).hexdigest(),
                idempotency_key="database-failure-upload",
            )
        assert len(object_store.put_keys) == 1
        staged = object_store.put_keys[0]
        assert object_store.store.head(staged).checksum == hashlib.sha256(payload).hexdigest()

        recovered = await service.upload_version(
            subject,
            artifact.id,
            filename="failure.json",
            media_type="application/json",
            chunks=content_chunks(payload),
            expected_checksum=hashlib.sha256(payload).hexdigest(),
            idempotency_key="database-failure-upload",
        )
        assert recovered.state == "committed"
        async with engine.connect() as connection:
            count = await connection.scalar(text("SELECT count(*) FROM artifact_versions"))
            assert count == 1
    finally:
        await engine.dispose()


@pytest.mark.integration
async def test_database_success_finalize_failure_stays_pending_and_retry_commits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, subject, workspace_id, _, service, sql_store, object_store = await artifact_fixture(
        monkeypatch
    )
    try:
        artifact = await service.create_artifact(
            subject,
            workspace_id=workspace_id,
            business_key="finalize-failure",
            title="Finalize failure recovery",
            idempotency_key="create-finalize-failure",
        )
        object_store.fail_copy_once = True
        payload = b"finalize failure"
        with pytest.raises(ArtifactStorageUnavailable, match="finalization failed"):
            await service.upload_version(
                subject,
                artifact.id,
                filename="failure.txt",
                media_type="text/plain",
                chunks=content_chunks(payload),
                expected_checksum=None,
                idempotency_key="finalize-failure-upload",
            )
        async with engine.connect() as connection:
            state = (
                await connection.execute(
                    text(
                        "SELECT u.operation_id, u.state, v.storage_status "
                        "FROM artifact_uploads u "
                        "JOIN artifact_versions v ON v.tenant_id = u.tenant_id "
                        "AND v.artifact_id = u.artifact_id"
                    )
                )
            ).one()
            operation_id = state.operation_id
            assert tuple(state)[1:] == ("pending_storage", "pending_storage")
        tenant_admin_role = uuid4()
        async with engine.begin() as connection:
            await connection.execute(
                text(
                    "INSERT INTO access_roles "
                    "(id, tenant_id, business_key, name, status, version, created_by, updated_by) "
                    "VALUES (:role, :tenant, 'tenant_admin', 'Maintenance administrator', "
                    "'active', 1, :actor, :actor)"
                ),
                {
                    "role": tenant_admin_role,
                    "tenant": subject.tenant_id,
                    "actor": subject.principal_id,
                },
            )
            await connection.execute(
                text(
                    "INSERT INTO role_assignments "
                    "(id, tenant_id, principal_id, role_id, scope_type, organization_id, "
                    "workspace_id, status, version, created_by, updated_by) VALUES "
                    "(:id, :tenant, :actor, :role, 'tenant', NULL, NULL, 'active', 1, "
                    ":actor, :actor)"
                ),
                {
                    "id": uuid4(),
                    "tenant": subject.tenant_id,
                    "actor": subject.principal_id,
                    "role": tenant_admin_role,
                },
            )
        recovered = await ArtifactReconciliationService(
            sql_store,
            cast(ArtifactObjectStore, object_store),
        ).reconcile(
            tenant_id=subject.tenant_id,
            principal_id=subject.principal_id,
            operation_id=operation_id,
            reason="Finalize failed after metadata commit",
            correlation_id="artifact-reconcile-test",
            trace_id="d" * 32,
        )
        assert recovered.state == "committed"
        async with engine.connect() as connection:
            counts = (
                await connection.execute(
                    text(
                        "SELECT (SELECT count(*) FROM artifact_uploads), "
                        "(SELECT count(*) FROM artifact_versions), "
                        "(SELECT count(*) FROM evidence), "
                        "(SELECT count(*) FROM audit_events "
                        "WHERE action = 'artifact:reconcile')"
                    )
                )
            ).one()
            assert tuple(counts) == (1, 1, 1, 1)
    finally:
        await engine.dispose()
