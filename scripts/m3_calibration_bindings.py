"""Actual local service, IAM and private-store bindings for an explicit diagnostic process."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx2 as httpx
from gridcrew_application import AuthorizationService, AuthorizationSubject
from gridcrew_config.worker_collectors import CollectorReference, WorkerCollectorManifest
from gridcrew_object_store import ObjectStoreProbe, S3ObjectStore
from gridcrew_persistence import SqlAuthorizationReader, SqlSecurityAuditWriter
from gridcrew_persistence.models import ExternalIdentity, ServiceIdentity
from gridcrew_persistence.worker_collectors import resolve_worker_collectors
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from scripts.m3_calibration_package import (
    CalibrationPackage,
    CalibrationPackageStopped,
    executor_credential,
    service_settings,
)
from scripts.m3_executor_preparation import CLIENT_ID
from scripts.m3_executor_provisioning import owned_client, verify_service
from scripts.m3_executor_provisioning_support import ProvisioningPack
from scripts.m3_executor_sessions import bounded, idp_session, require_status


async def inspect_executor(
    pack: CalibrationPackage,
    reference: dict[str, Any],
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    intent = pack.funding.intent
    credential = executor_credential(pack, reference)
    historical = ProvisioningPack(
        directory=Path(pack.plan["historical_executor_plan"]).parent,
        plan=pack.executor_plan,
        checksum=pack.plan["historical_executor_plan_sha256"],
        intent=intent,
    )
    async with idp_session(intent, transport=transport) as admin:
        response = await admin.request(
            "GET", "/admin/realms/gridcrew-local/clients", params={"clientId": CLIENT_ID}
        )
        require_status(response, 200)
        values = response.json()
        if (
            not isinstance(values, list)
            or len(values) != 1
            or owned_client(historical, values[0]) != reference["client_uuid"]
        ):
            raise CalibrationPackageStopped("actual_original_executor_client_changed")
        user = await admin.request(
            "GET",
            "/admin/realms/gridcrew-local/clients/"
            + reference["client_uuid"]
            + "/service-account-user",
        )
        require_status(user, 200)
        if (
            user.json().get("id") != reference["external_subject"]
            or user.json().get("enabled") is not True
        ):
            raise CalibrationPackageStopped("actual_original_executor_subject_changed")
    result = await verify_service(
        historical, credential, policy_id=reference["policy_id"], transport=transport
    )
    result["idp_admin_session_closed"] = admin.closed
    return result


async def bind_services(
    pack: CalibrationPackage, reference: dict[str, Any], engine: AsyncEngine
) -> tuple[AuthorizationSubject, AuthorizationSubject]:
    refs = pack.funding.intent.references
    tenant = UUID(refs["tenant_id"])
    collectors = WorkerCollectorManifest.model_validate(
        {"schema_version": 1, "collectors": refs["collectors"]}
    )
    actual_collector = (await resolve_worker_collectors(engine, collectors, tenant, ("model",)))[
        "model"
    ]
    executor_manifest = WorkerCollectorManifest(
        collectors=(
            CollectorReference(
                purpose="model",
                tenant_id=tenant,
                service_identity_id=UUID(reference["service_identity_id"]),
                version=reference["service_identity_version"],
            ),
        )
    )
    actual_executor = (
        await resolve_worker_collectors(engine, executor_manifest, tenant, ("model",))
    )["model"]
    if (str(actual_executor.principal_id), str(actual_collector.principal_id)) != (
        reference["principal_id"],
        refs["collector_principal_id"],
    ):
        raise CalibrationPackageStopped("current_service_principals_changed")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        ref = await session.scalar(
            select(ServiceIdentity.credential_ref).where(
                ServiceIdentity.tenant_id == tenant,
                ServiceIdentity.id == UUID(reference["service_identity_id"]),
                ServiceIdentity.principal_id == actual_executor.principal_id,
            )
        )
        principal = await session.scalar(
            select(ExternalIdentity.principal_id).where(
                ExternalIdentity.issuer == pack.funding.intent.plan["oidc_issuer"],
                ExternalIdentity.subject == reference["external_subject"],
            )
        )
        if ref != reference["credential_reference"] or principal != actual_executor.principal_id:
            raise CalibrationPackageStopped("original_executor_external_mapping_changed")
    return actual_executor, actual_collector


def authorization(engine: AsyncEngine) -> AuthorizationService:
    return AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )


async def private_store(
    pack: CalibrationPackage, *, transport: httpx.AsyncBaseTransport | None = None
) -> tuple[S3ObjectStore, dict[str, Any]]:
    settings = service_settings(pack)
    store = S3ObjectStore(settings)
    authenticated = await asyncio.to_thread(ObjectStoreProbe(store).check)
    if not authenticated.available:
        raise CalibrationPackageStopped("original_private_bucket_unavailable")
    async with httpx.AsyncClient(
        timeout=5, trust_env=False, follow_redirects=False, transport=transport
    ) as client:
        response = await bounded(
            client,
            "GET",
            settings.s3_endpoint + "/" + settings.s3_bucket,
            maximum=65536,
            params={"list-type": "2", "max-keys": "1"},
        )
        if response.status_code != 403:
            raise CalibrationPackageStopped("original_bucket_anonymous_boundary_changed")
    return store, {
        "authenticated_head_available": True,
        "anonymous_list_http_status": 403,
        "bucket_created": False,
    }
