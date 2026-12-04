"""Resolve existing active service collectors from explicit versioned references.

This startup check does not grant permissions or replace current per-operation IAM.
Only identity columns are selected; credentials and business facts are never loaded.
"""

from collections.abc import Mapping
from types import MappingProxyType
from uuid import UUID, uuid4

from gridcrew_application import AuthenticationMethod, AuthorizationSubject
from gridcrew_config.worker_collectors import CollectorPurpose, WorkerCollectorManifest
from gridcrew_domain import ActorType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from gridcrew_persistence.models import Principal, ServiceIdentity, Tenant, TenantMembership


class WorkerCollectorUnavailable(ValueError):
    pass


async def resolve_worker_collectors(
    engine: AsyncEngine,
    manifest: WorkerCollectorManifest,
    tenant_id: UUID,
    purposes: tuple[CollectorPurpose, ...],
) -> Mapping[CollectorPurpose, AuthorizationSubject]:
    if not purposes or len(set(purposes)) != len(purposes):
        raise WorkerCollectorUnavailable("Worker collector purposes must be explicit and unique")
    refs = tuple(manifest.require(tenant_id, purpose) for purpose in purposes)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    result: dict[CollectorPurpose, AuthorizationSubject] = {}
    async with sessions() as session:
        for ref in refs:
            principal_id = await session.scalar(
                select(ServiceIdentity.principal_id)
                .join(Principal, Principal.id == ServiceIdentity.principal_id)
                .join(Tenant, Tenant.id == ServiceIdentity.tenant_id)
                .join(
                    TenantMembership,
                    (TenantMembership.tenant_id == ServiceIdentity.tenant_id)
                    & (TenantMembership.principal_id == ServiceIdentity.principal_id),
                )
                .where(
                    ServiceIdentity.tenant_id == ref.tenant_id,
                    ServiceIdentity.id == ref.service_identity_id,
                    ServiceIdentity.version == ref.version,
                    ServiceIdentity.status == "active",
                    Principal.actor_type == ActorType.SERVICE.value,
                    Principal.status == "active",
                    Tenant.status == "active",
                    TenantMembership.status == "active",
                )
            )
            if principal_id is None or principal_id.int == 0:
                raise WorkerCollectorUnavailable(
                    "Configured worker collector is not currently active"
                )
            result[ref.purpose] = AuthorizationSubject(
                principal_id,
                ActorType.SERVICE,
                AuthenticationMethod.TRUSTED_SYSTEM,
                tenant_id,
                f"m3-worker:{ref.purpose}:{ref.service_identity_id}:v{ref.version}",
                uuid4().hex,
                uuid4().hex,
            )
    return MappingProxyType(result)


async def verify_worker_collectors(
    engine: AsyncEngine,
    manifest: WorkerCollectorManifest,
    subjects: Mapping[CollectorPurpose, AuthorizationSubject],
) -> None:
    if not subjects or len({subject.tenant_id for subject in subjects.values()}) != 1:
        raise WorkerCollectorUnavailable("Worker collectors require one explicit tenant")
    tenant_id = next(iter(subjects.values())).tenant_id
    resolved = await resolve_worker_collectors(engine, manifest, tenant_id, tuple(subjects))
    for purpose, subject in subjects.items():
        actual = resolved[purpose]
        if (
            subject.principal_id,
            subject.tenant_id,
            subject.actor_type,
            subject.authentication_method,
        ) != (
            actual.principal_id,
            actual.tenant_id,
            actual.actor_type,
            actual.authentication_method,
        ):
            raise WorkerCollectorUnavailable(
                "Worker bindings differ from configured service identities"
            )
