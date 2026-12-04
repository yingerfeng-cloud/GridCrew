"""Actual joined SQL on isolated SQLite; async transport is an explicit test adapter.

No PostgreSQL, OIDC, roles granted, model keys, worker deployment or business
qualification is asserted. Production uses the existing PostgreSQL models.
"""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import replace
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthenticationMethod, AuthorizationSubject
from gridcrew_config.worker_collectors import (
    CollectorPurpose,
    CollectorReference,
    WorkerCollectorManifest,
)
from gridcrew_domain import ActorType
from gridcrew_persistence import worker_collectors
from gridcrew_persistence.models import Base, Principal, ServiceIdentity, Tenant, TenantMembership
from gridcrew_persistence.worker_collectors import (
    WorkerCollectorUnavailable,
    resolve_worker_collectors,
    verify_worker_collectors,
)
from sqlalchemy import Select, create_engine, event, update
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.orm import Session


class AsyncRead:
    def __init__(self, session: Session) -> None:
        self.session = session

    async def scalar(self, statement: Select[tuple[UUID]]) -> UUID | None:
        return self.session.scalar(statement)


class IdentityDatabase:
    def __init__(self) -> None:
        self.engine = create_engine("sqlite://")
        with self.engine.connect() as connection:
            connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        Base.metadata.create_all(
            self.engine,
            tables=[
                Base.metadata.tables[name]
                for name in ("principals", "tenants", "tenant_memberships", "service_identities")
            ],
        )
        self.tenant, self.principal, self.service, self.membership = (uuid4() for _ in range(4))
        with Session(self.engine) as session:
            session.add(
                Principal(id=self.principal, actor_type="service", display_name="collector")
            )
            session.flush()
            session.add(
                Tenant(
                    id=self.tenant,
                    business_key="owned",
                    name="owned",
                    created_by=self.principal,
                    updated_by=self.principal,
                )
            )
            session.flush()
            session.add(
                TenantMembership(
                    id=self.membership,
                    tenant_id=self.tenant,
                    principal_id=self.principal,
                    created_by=self.principal,
                    updated_by=self.principal,
                )
            )
            session.flush()
            session.add(
                ServiceIdentity(
                    id=self.service,
                    tenant_id=self.tenant,
                    principal_id=self.principal,
                    business_key="collector",
                    credential_ref="secret://dummy-not-read",
                    purpose="owned",
                    created_by=self.principal,
                    updated_by=self.principal,
                )
            )
            session.commit()
        self.statements: list[str] = []

        def observe(
            conn: object,
            cursor: object,
            statement: str,
            parameters: object,
            context: object,
            many: bool,
        ) -> None:
            self.statements.append(statement)

        event.listen(self.engine, "before_cursor_execute", observe)
        self.manifest = WorkerCollectorManifest(
            collectors=(
                CollectorReference(
                    purpose="model",
                    tenant_id=self.tenant,
                    service_identity_id=self.service,
                    version=1,
                ),
            )
        )

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncRead]:
        with Session(self.engine) as session:
            yield AsyncRead(session)


@pytest.fixture
def database(monkeypatch: pytest.MonkeyPatch) -> Iterator[IdentityDatabase]:
    db = IdentityDatabase()
    monkeypatch.setattr(worker_collectors, "async_sessionmaker", lambda *args, **kwargs: db.session)
    try:
        yield db
    finally:
        db.engine.dispose()


async def test_existing_active_service_resolves_without_credentials_or_permission_writes(
    database: IdentityDatabase,
) -> None:
    db = database
    resolved = await resolve_worker_collectors(
        cast(AsyncEngine, None), db.manifest, db.tenant, ("model",)
    )
    subject = resolved["model"]
    assert (
        subject.principal_id,
        subject.tenant_id,
        subject.actor_type,
        subject.authentication_method,
    ) == (
        db.principal,
        db.tenant,
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
    )
    await verify_worker_collectors(cast(AsyncEngine, None), db.manifest, resolved)
    assert db.statements and all(s.lstrip().upper().startswith("SELECT") for s in db.statements)
    assert all("credential_ref" not in statement for statement in db.statements)
    assert "dummy-not-read" not in repr(resolved)


@pytest.mark.parametrize(
    "change",
    [
        "tenant",
        "principal",
        "membership",
        "service",
        "human",
        "version",
        "foreign_tenant",
        "foreign_id",
    ],
)
async def test_inactive_wrong_type_changed_version_or_cross_tenant_identity_rejects(
    database: IdentityDatabase,
    change: str,
) -> None:
    db, manifest = database, database.manifest
    if change in {"tenant", "principal", "membership", "service", "human", "version"}:
        model = {
            "tenant": Tenant,
            "principal": Principal,
            "membership": TenantMembership,
            "service": ServiceIdentity,
            "human": Principal,
            "version": ServiceIdentity,
        }[change]
        values = (
            {"actor_type": "human"}
            if change == "human"
            else ({"version": 2} if change == "version" else {"status": "disabled"})
        )
        with Session(db.engine) as session:
            session.execute(update(model).values(**values))
            session.commit()
        db.statements.clear()
    else:
        original = manifest.collectors[0]
        original = original.model_copy(
            update={"tenant_id" if change == "foreign_tenant" else "service_identity_id": uuid4()}
        )
        manifest = WorkerCollectorManifest(collectors=(original,))
    with pytest.raises(WorkerCollectorUnavailable):
        await resolve_worker_collectors(
            cast(AsyncEngine, None), manifest, manifest.collectors[0].tenant_id, ("model",)
        )
    assert all(s.lstrip().upper().startswith("SELECT") for s in db.statements)


@pytest.mark.parametrize("change", ["principal", "human", "browser", "two_tenants"])
async def test_supplied_bindings_cannot_substitute_the_resolved_service_identity(
    database: IdentityDatabase,
    change: str,
) -> None:
    db = database
    resolved = await resolve_worker_collectors(
        cast(AsyncEngine, None), db.manifest, db.tenant, ("model",)
    )
    subject = resolved["model"]
    changed = (
        replace(subject, principal_id=uuid4())
        if change == "principal"
        else replace(subject, actor_type=ActorType.HUMAN)
        if change == "human"
        else replace(subject, authentication_method=AuthenticationMethod.BROWSER_SESSION)
    )
    supplied: dict[CollectorPurpose, AuthorizationSubject] = {"model": changed}
    if change == "two_tenants":
        supplied["delivery"] = replace(subject, tenant_id=uuid4())
    with pytest.raises(WorkerCollectorUnavailable):
        await verify_worker_collectors(cast(AsyncEngine, None), db.manifest, supplied)
