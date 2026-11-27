"""Authorized M1 Artifact upload and download use cases."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
from collections.abc import AsyncIterable, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Protocol, runtime_checkable
from uuid import UUID, uuid5

from gridcrew_domain import ActorType

from gridcrew_application.authorization import (
    ActorContext,
    AuthorizationDecision,
    AuthorizationRequest,
    ResourceScope,
)
from gridcrew_application.evaluation_privacy_operations import (
    OwnedM1OperationCapture,
    installed_m1_capture,
    observe_m1_operation,
)
from gridcrew_application.platform import (
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidCursor,
    InvalidMutation,
    MutationMetadata,
    Page,
    PlatformApplicationError,
    ResourceConflict,
    ResourceNotFound,
    mutation_metadata,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationService,
    AuthorizationSnapshot,
    ResourceAttributes,
    evaluate,
)

ALLOWED_MEDIA_TYPES = {
    "text/plain": ".txt",
    "application/json": ".json",
    "application/pdf": ".pdf",
}
ARTIFACT_OPERATION_NAMESPACE = UUID("e22139ad-80b0-420e-a733-905ce6ca5a51")
logger = logging.getLogger(__name__)


class ArtifactTooLarge(PlatformApplicationError):
    code = "GC-ARTIFACT-TOO-LARGE"
    status_code = 413


class ArtifactMediaTypeRejected(PlatformApplicationError):
    code = "GC-ARTIFACT-MEDIA-TYPE"
    status_code = 415


class ArtifactContentRejected(PlatformApplicationError):
    code = "GC-VALIDATION-ARTIFACT-CONTENT"
    status_code = 422


class ArtifactStorageUnavailable(PlatformApplicationError):
    code = "GC-DEPENDENCY-OBJECT-STORE"
    status_code = 503


class ArtifactReconciliationDenied(PlatformApplicationError):
    code = "GC-AUTHZ-ARTIFACT-RECONCILE"
    status_code = 403


@dataclass(frozen=True, slots=True)
class ArtifactRecord:
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    workspace_id: UUID
    business_key: str
    title: str
    status: str
    current_version: int | None
    version: int


@dataclass(frozen=True, slots=True)
class ArtifactVersionRecord:
    artifact_id: UUID
    version: int
    object_key: str
    checksum: str
    size_bytes: int
    media_type: str
    storage_status: str
    scan_status: str
    created_by: UUID


@dataclass(frozen=True, slots=True)
class ArtifactReadSource:
    """Actual metadata at an internal read boundary; never a portable read grant."""

    artifact: ArtifactRecord
    version: ArtifactVersionRecord


ArtifactReadCheck = Callable[[], Awaitable[ArtifactReadSource]]
ArtifactReadBoundary = Callable[[ArtifactReadCheck], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class EvidenceRecord:
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    source_kind: str
    source: str
    request_id: str | None
    service_or_model_version: str | None
    data_time: datetime | None
    checksum: str
    verification_status: str
    verification_details: dict[str, object]
    schema_version: int
    actor_id: UUID
    correlation_id: str
    trace_id: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ArtifactEvidenceLinkRecord:
    id: UUID
    tenant_id: UUID
    artifact_id: UUID
    artifact_version: int
    evidence_id: UUID
    relation_type: str
    status: str
    created_by: UUID
    revoked_by: UUID | None
    revoked_at: datetime | None
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ArtifactUploadRecord:
    upload_id: UUID
    operation_id: UUID
    actor_id: UUID
    artifact: ArtifactRecord
    artifact_version: ArtifactVersionRecord
    evidence: EvidenceRecord
    state: str
    staging_key: str
    filename: str
    request_digest: str


@dataclass(frozen=True, slots=True)
class ValidatedArtifactUpload:
    filename: str
    media_type: str
    checksum: str
    size_bytes: int
    content: bytes


class StoredObjectMetadata(Protocol):
    @property
    def size_bytes(self) -> int: ...

    @property
    def media_type(self) -> str: ...

    @property
    def checksum(self) -> str | None: ...


@dataclass(frozen=True, slots=True)
class ArtifactDownload:
    filename: str
    media_type: str
    checksum: str
    size_bytes: int
    content: bytes


@dataclass(frozen=True, slots=True)
class ArtifactReconciliationResult:
    tenant_id: UUID
    operation_id: UUID
    artifact_id: UUID
    artifact_version: int
    state: str
    reconciled_at: datetime


class ArtifactObjectStore(Protocol):
    def put_bytes(
        self,
        key: str,
        payload: bytes,
        *,
        media_type: str,
        checksum: str | None = None,
    ) -> None: ...

    def copy(self, source_key: str, destination_key: str) -> None: ...

    def head(self, key: str) -> StoredObjectMetadata: ...

    def get_bytes(self, key: str) -> bytes: ...

    def delete(self, key: str) -> None: ...


@runtime_checkable
class BoundedArtifactObjectStore(Protocol):
    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes: ...


class ArtifactStore(Protocol):
    async def workspace_organization(self, tenant_id: UUID, workspace_id: UUID) -> UUID | None: ...

    async def list_artifacts(
        self, tenant_id: UUID, *, workspace_id: UUID | None = None
    ) -> tuple[ArtifactRecord, ...]: ...

    async def get_artifact(self, tenant_id: UUID, artifact_id: UUID) -> ArtifactRecord | None: ...

    async def create_artifact(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        business_key: str,
        title: str,
        metadata: MutationMetadata,
    ) -> ArtifactRecord: ...

    async def list_versions(
        self, tenant_id: UUID, artifact_id: UUID
    ) -> tuple[ArtifactVersionRecord, ...]: ...

    async def get_version(
        self, tenant_id: UUID, artifact_id: UUID, version: int
    ) -> ArtifactVersionRecord | None: ...

    async def list_evidence(self, tenant_id: UUID) -> tuple[EvidenceRecord, ...]: ...

    async def get_evidence(self, tenant_id: UUID, evidence_id: UUID) -> EvidenceRecord | None: ...

    async def create_evidence(
        self,
        *,
        context: ActorContext,
        organization_id: UUID | None,
        workspace_id: UUID | None,
        source_kind: str,
        source: str,
        request_id: str | None,
        service_or_model_version: str | None,
        data_time: datetime | None,
        checksum: str,
        metadata: MutationMetadata,
    ) -> EvidenceRecord: ...

    async def get_link(
        self, tenant_id: UUID, link_id: UUID
    ) -> ArtifactEvidenceLinkRecord | None: ...

    async def create_link(
        self,
        *,
        context: ActorContext,
        artifact_id: UUID,
        artifact_version: int,
        evidence_id: UUID,
        relation_type: str,
        organization_id: UUID,
        workspace_id: UUID,
        metadata: MutationMetadata,
    ) -> ArtifactEvidenceLinkRecord: ...

    async def revoke_link(
        self,
        *,
        context: ActorContext,
        link_id: UUID,
        organization_id: UUID,
        workspace_id: UUID,
        metadata: MutationMetadata,
    ) -> ArtifactEvidenceLinkRecord: ...

    async def prepare_upload(
        self,
        *,
        context: ActorContext,
        artifact_id: UUID,
        operation_id: UUID,
        upload: ValidatedArtifactUpload,
        staging_key: str,
        final_key_prefix: str,
        metadata: MutationMetadata,
    ) -> ArtifactUploadRecord: ...

    async def complete_upload(
        self,
        *,
        context: ActorContext,
        operation_id: UUID,
        expected_checksum: str,
    ) -> ArtifactUploadRecord: ...

    async def fail_upload(
        self,
        *,
        context: ActorContext,
        operation_id: UUID,
        error_code: str,
    ) -> None: ...


class ArtifactReconciliationStore(Protocol):
    async def load_maintenance_actor(
        self,
        *,
        tenant_id: UUID,
        principal_id: UUID,
        correlation_id: str,
        trace_id: str,
    ) -> ActorContext | None: ...

    async def get_reconcilable_upload(
        self, tenant_id: UUID, operation_id: UUID
    ) -> ArtifactUploadRecord | None: ...

    async def complete_reconciled_upload(
        self,
        *,
        context: ActorContext,
        operation_id: UUID,
        expected_checksum: str,
        reason: str,
        now: datetime,
    ) -> ArtifactUploadRecord: ...


class ArtifactReconciliationService:
    """Tenant-bound manual recovery for one known upload operation."""

    def __init__(
        self,
        store: ArtifactReconciliationStore,
        object_store: ArtifactObjectStore,
    ) -> None:
        self._store = store
        self._object_store = object_store

    async def reconcile(
        self,
        *,
        tenant_id: UUID,
        principal_id: UUID,
        operation_id: UUID,
        reason: str,
        correlation_id: str,
        trace_id: str,
        now: datetime | None = None,
    ) -> ArtifactReconciliationResult:
        normalized_reason = reason.strip()
        if not normalized_reason or len(normalized_reason) > 2000:
            raise InvalidMutation("artifact reconciliation requires a reason")
        if not correlation_id.strip() or not trace_id.strip():
            raise InvalidMutation("artifact reconciliation requires correlation and trace IDs")
        resolved_now = now or datetime.now(UTC)
        if resolved_now.utcoffset() is None:
            raise InvalidMutation("artifact reconciliation time must include a timezone")
        context = await self._store.load_maintenance_actor(
            tenant_id=tenant_id,
            principal_id=principal_id,
            correlation_id=correlation_id,
            trace_id=trace_id,
        )
        if context is None or context.actor_type is not ActorType.HUMAN:
            raise ArtifactReconciliationDenied("active human tenant administrator is required")
        upload = await self._store.get_reconcilable_upload(tenant_id, operation_id)
        if upload is None:
            raise ResourceNotFound("artifact upload operation not found")
        version = upload.artifact_version
        if upload.state == "committed":
            await self._verify_object(version.object_key, version)
            await self._best_effort_delete(upload.staging_key)
            return _reconciliation_result(upload, resolved_now)
        if upload.state != "pending_storage":
            raise ResourceConflict("artifact upload is not reconcilable")
        await self._verify_object(upload.staging_key, version)
        try:
            await asyncio.to_thread(
                self._object_store.copy,
                upload.staging_key,
                version.object_key,
            )
        except Exception as error:
            raise ArtifactStorageUnavailable("object storage reconciliation failed") from error
        await self._verify_object(version.object_key, version)
        completed = await self._store.complete_reconciled_upload(
            context=context,
            operation_id=operation_id,
            expected_checksum=version.checksum,
            reason=normalized_reason,
            now=resolved_now,
        )
        await self._best_effort_delete(completed.staging_key)
        return _reconciliation_result(completed, resolved_now)

    async def _verify_object(self, key: str, version: ArtifactVersionRecord) -> None:
        try:
            stored = await asyncio.to_thread(self._object_store.head, key)
        except Exception as error:
            raise ArtifactStorageUnavailable(
                "artifact reconciliation object is unavailable"
            ) from error
        if (
            stored.size_bytes != version.size_bytes
            or stored.media_type != version.media_type
            or stored.checksum != version.checksum
        ):
            raise ArtifactStorageUnavailable("artifact reconciliation integrity check failed")

    async def _best_effort_delete(self, key: str) -> None:
        try:
            await asyncio.to_thread(self._object_store.delete, key)
        except Exception as error:
            logger.warning(
                "artifact reconciliation staging cleanup deferred",
                extra={"error_type": type(error).__name__},
            )


class ArtifactService:
    def __init__(
        self,
        authorization: AuthorizationService,
        store: ArtifactStore,
        object_store: ArtifactObjectStore,
        *,
        environment: str,
        max_upload_bytes: int,
        privacy_operations: OwnedM1OperationCapture | None = None,
    ) -> None:
        if not environment.strip() or max_upload_bytes < 1:
            raise ValueError("artifact service configuration is invalid")
        self._privacy_operations = (
            privacy_operations if privacy_operations is not None else installed_m1_capture()
        )
        self._authorization = authorization
        self._store = store
        self._object_store = object_store
        self._environment = environment
        self._max_upload_bytes = max_upload_bytes

    async def list_artifacts(
        self,
        subject: AuthorizationSubject,
        *,
        limit: int,
        cursor: str | None,
        workspace_id: UUID | None = None,
    ) -> Page[ArtifactRecord]:
        snapshot = await self._list_snapshot(subject, Action.ARTIFACT_READ, "artifact")
        records = await self._store.list_artifacts(subject.tenant_id, workspace_id=workspace_id)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.ARTIFACT_READ.value,
                    resource_type="artifact",
                    resource_id=record.id,
                    scope=ResourceScope(
                        subject.tenant_id,
                        organization_id=record.organization_id,
                        workspace_id=record.workspace_id,
                    ),
                ),
                ResourceAttributes(status=record.status),
            ).allowed
        )
        return _page(
            visible,
            limit=limit,
            cursor=cursor,
            key=lambda item: (item.business_key, item.id),
        )

    @observe_m1_operation("artifact_read")
    async def get_artifact(
        self, subject: AuthorizationSubject, artifact_id: UUID
    ) -> ArtifactRecord:
        artifact = await self._artifact(subject, artifact_id)
        await self._require_artifact(subject, Action.ARTIFACT_READ, artifact)
        return artifact

    @observe_m1_operation("artifact_create")
    async def create_artifact(
        self,
        subject: AuthorizationSubject,
        *,
        workspace_id: UUID,
        business_key: str,
        title: str,
        idempotency_key: str,
    ) -> ArtifactRecord:
        _business_key(business_key)
        if not title.strip() or len(title) > 512:
            raise InvalidMutation("title must be non-blank and at most 512 characters")
        organization_id = await self._store.workspace_organization(subject.tenant_id, workspace_id)
        if organization_id is None:
            raise ResourceNotFound("workspace not found")
        context, decision = await self._require(
            subject,
            Action.ARTIFACT_CREATE,
            "artifact",
            None,
            ResourceScope(
                subject.tenant_id,
                organization_id=organization_id,
                workspace_id=workspace_id,
            ),
        )
        return await self._store.create_artifact(
            context=context,
            workspace_id=workspace_id,
            business_key=business_key,
            title=title,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ARTIFACT_CREATE,
                idempotency_key,
                {
                    "workspace_id": workspace_id,
                    "business_key": business_key,
                    "title": title,
                },
            ),
        )

    async def list_versions(
        self, subject: AuthorizationSubject, artifact_id: UUID
    ) -> tuple[ArtifactVersionRecord, ...]:
        artifact = await self._artifact(subject, artifact_id)
        await self._require_artifact(subject, Action.ARTIFACT_READ, artifact)
        return await self._store.list_versions(subject.tenant_id, artifact.id)

    async def list_evidence(
        self, subject: AuthorizationSubject, *, limit: int, cursor: str | None
    ) -> Page[EvidenceRecord]:
        snapshot = await self._list_snapshot(subject, Action.EVIDENCE_READ, "evidence")
        records = await self._store.list_evidence(subject.tenant_id)
        visible = tuple(
            record
            for record in records
            if evaluate(
                snapshot,
                AuthorizationRequest(
                    action=Action.EVIDENCE_READ.value,
                    resource_type="evidence",
                    resource_id=record.id,
                    scope=_evidence_scope(record),
                ),
                ResourceAttributes(status="active"),
            ).allowed
        )
        return _page(
            visible,
            limit=limit,
            cursor=cursor,
            key=lambda item: (item.created_at.isoformat(), item.id),
        )

    @observe_m1_operation("evidence_read")
    async def get_evidence(
        self, subject: AuthorizationSubject, evidence_id: UUID
    ) -> EvidenceRecord:
        evidence = await self._evidence(subject, evidence_id)
        await self._require_evidence(subject, Action.EVIDENCE_READ, evidence)
        return evidence

    @observe_m1_operation("evidence_create")
    async def create_evidence(
        self,
        subject: AuthorizationSubject,
        *,
        workspace_id: UUID | None,
        source_kind: str,
        source: str,
        request_id: str | None,
        service_or_model_version: str | None,
        data_time: datetime | None,
        checksum: str,
        idempotency_key: str,
    ) -> EvidenceRecord:
        normalized_source_kind = _bounded_text(source_kind, "source_kind", 64)
        if normalized_source_kind in {
            "model_calibration_input_v1",
            "model_calibration_output_v1",
            "model_calibration_test_cost_v1",
            "model_input_envelope_v1",
            "model_input_envelope_v2",
            "model_public_reference_price_v1",
            "model_send_authorization_v1",
            "tool_send_authorization_v1",
            "file_tool_read_authorization_v1",
            "publication_send_authorization_v1",
            "approval_decision_authorization_v1",
            "task_delivery_authorization_v1",
            "model_transport_observation_v1",
            "agent_decision_validation_v1",
            "capability_execution_result_v1",
            "task_agent_delivery_v1",
            "task_publication_preview_v1",
            "task_publication_result_v1",
            "task_publication_resolution_v1",
            "task_agent_compensation_v1",
            "model_account_charge_v1",
            "model_usage_estimate_v1",
            "model_test_cost_v1",
            "model_structured_repair_v1",
            "evaluation_journal_closing_v1",
            "evaluation_judgment_v1",
            "evaluation_privacy_runtime_window_v1",
            "evaluation_privacy_runtime_opening_v1",
            "evaluation_privacy_object_window_v1",
            "evaluation_privacy_read_archive_window_v1",
        }:
            raise InvalidMutation(
                "Private model/Agent Evidence requires its controlled runtime producer"
            )
        normalized_source = _bounded_text(source, "source", 1024)
        normalized_request_id = _optional_text(request_id, "request_id", 256)
        normalized_version = _optional_text(
            service_or_model_version, "service_or_model_version", 256
        )
        normalized_checksum = _required_checksum(checksum)
        if data_time is not None and data_time.utcoffset() is None:
            raise InvalidMutation("data_time must include a timezone")
        organization_id = None
        if workspace_id is not None:
            organization_id = await self._store.workspace_organization(
                subject.tenant_id, workspace_id
            )
            if organization_id is None:
                raise ResourceNotFound("workspace not found")
        scope = ResourceScope(
            subject.tenant_id,
            organization_id=organization_id,
            workspace_id=workspace_id,
        )
        context, decision = await self._require(
            subject,
            Action.EVIDENCE_CREATE,
            "evidence",
            None,
            scope,
        )
        payload: dict[str, object] = {
            "workspace_id": workspace_id,
            "source_kind": normalized_source_kind,
            "source": normalized_source,
            "request_id": normalized_request_id,
            "service_or_model_version": normalized_version,
            "data_time": data_time,
            "checksum": normalized_checksum,
        }
        return await self._store.create_evidence(
            context=context,
            organization_id=organization_id,
            workspace_id=workspace_id,
            source_kind=normalized_source_kind,
            source=normalized_source,
            request_id=normalized_request_id,
            service_or_model_version=normalized_version,
            data_time=data_time,
            checksum=normalized_checksum,
            metadata=mutation_metadata(
                context,
                decision,
                Action.EVIDENCE_CREATE,
                idempotency_key,
                payload,
            ),
        )

    async def create_evidence_link(
        self,
        subject: AuthorizationSubject,
        *,
        artifact_id: UUID,
        artifact_version: int,
        evidence_id: UUID,
        relation_type: str,
        idempotency_key: str,
    ) -> ArtifactEvidenceLinkRecord:
        artifact, evidence = await self._link_endpoints(
            subject, artifact_id, artifact_version, evidence_id
        )
        context, decision = await self._require_artifact(
            subject, Action.ARTIFACT_EVIDENCE_LINK, artifact
        )
        await self._require_artifact(subject, Action.ARTIFACT_READ, artifact)
        await self._require_evidence(subject, Action.EVIDENCE_READ, evidence)
        normalized_relation = _relation_type(relation_type)
        return await self._store.create_link(
            context=context,
            artifact_id=artifact.id,
            artifact_version=artifact_version,
            evidence_id=evidence.id,
            relation_type=normalized_relation,
            organization_id=artifact.organization_id,
            workspace_id=artifact.workspace_id,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ARTIFACT_EVIDENCE_LINK,
                idempotency_key,
                {
                    "artifact_id": artifact.id,
                    "artifact_version": artifact_version,
                    "evidence_id": evidence.id,
                    "relation_type": normalized_relation,
                },
            ),
        )

    async def revoke_evidence_link(
        self,
        subject: AuthorizationSubject,
        link_id: UUID,
        *,
        reason: str,
        idempotency_key: str,
    ) -> ArtifactEvidenceLinkRecord:
        link = await self._store.get_link(subject.tenant_id, link_id)
        if link is None:
            raise ResourceNotFound("artifact evidence link not found")
        artifact, evidence = await self._link_endpoints(
            subject, link.artifact_id, link.artifact_version, link.evidence_id
        )
        context, decision = await self._require_artifact(
            subject, Action.ARTIFACT_EVIDENCE_UNLINK, artifact
        )
        await self._require_artifact(subject, Action.ARTIFACT_READ, artifact)
        await self._require_evidence(subject, Action.EVIDENCE_READ, evidence)
        normalized_reason = _bounded_text(reason, "reason", 2000)
        return await self._store.revoke_link(
            context=context,
            link_id=link.id,
            organization_id=artifact.organization_id,
            workspace_id=artifact.workspace_id,
            metadata=mutation_metadata(
                context,
                decision,
                Action.ARTIFACT_EVIDENCE_UNLINK,
                idempotency_key,
                {"link_id": link.id, "status": "revoked"},
                reason=normalized_reason,
            ),
        )

    @observe_m1_operation("artifact_upload")
    async def upload_version(
        self,
        subject: AuthorizationSubject,
        artifact_id: UUID,
        *,
        filename: str,
        media_type: str,
        chunks: AsyncIterable[bytes],
        expected_checksum: str | None,
        idempotency_key: str,
    ) -> ArtifactUploadRecord:
        artifact = await self._artifact(subject, artifact_id)
        if artifact.status != "active":
            raise ArtifactContentRejected("artifact is not active")
        context, decision = await self._require_artifact(
            subject, Action.ARTIFACT_CREATE_VERSION, artifact
        )
        upload = await validate_artifact_upload(
            filename=filename,
            media_type=media_type,
            chunks=chunks,
            expected_checksum=expected_checksum,
            max_bytes=self._max_upload_bytes,
        )
        metadata = mutation_metadata(
            context,
            decision,
            Action.ARTIFACT_CREATE_VERSION,
            idempotency_key,
            {
                "artifact_id": artifact.id,
                "filename": upload.filename,
                "media_type": upload.media_type,
                "checksum": upload.checksum,
                "size_bytes": upload.size_bytes,
            },
        )
        operation_id = uuid5(ARTIFACT_OPERATION_NAMESPACE, metadata.idempotency_key)
        staging_key = _staging_key(
            self._environment,
            subject.tenant_id,
            operation_id,
            upload.checksum,
        )
        try:
            await asyncio.to_thread(
                self._object_store.put_bytes,
                staging_key,
                upload.content,
                media_type=upload.media_type,
                checksum=upload.checksum,
            )
        except Exception as error:
            raise ArtifactStorageUnavailable("object storage staging failed") from error

        prepared = await self._store.prepare_upload(
            context=context,
            artifact_id=artifact.id,
            operation_id=operation_id,
            upload=upload,
            staging_key=staging_key,
            final_key_prefix=_final_key_prefix(
                self._environment,
                subject.tenant_id,
                artifact.id,
            ),
            metadata=metadata,
        )
        if prepared.state == "committed":
            try:
                stored = await asyncio.to_thread(
                    self._object_store.head, prepared.artifact_version.object_key
                )
            except Exception as error:
                raise ArtifactStorageUnavailable(
                    "committed object storage verification failed"
                ) from error
            if (
                stored.size_bytes != upload.size_bytes
                or stored.media_type != upload.media_type
                or stored.checksum != upload.checksum
            ):
                raise ArtifactStorageUnavailable("committed object integrity verification failed")
            try:
                await asyncio.to_thread(self._object_store.delete, prepared.staging_key)
            except Exception as error:
                logger.warning(
                    "artifact staging cleanup deferred",
                    extra={"error_type": type(error).__name__},
                )
            return prepared
        try:
            await asyncio.to_thread(
                self._object_store.copy,
                prepared.staging_key,
                prepared.artifact_version.object_key,
            )
            stored = await asyncio.to_thread(
                self._object_store.head, prepared.artifact_version.object_key
            )
        except Exception as error:
            raise ArtifactStorageUnavailable("object storage finalization failed") from error
        if (
            stored.size_bytes != upload.size_bytes
            or stored.media_type != upload.media_type
            or stored.checksum != upload.checksum
        ):
            await self._store.fail_upload(
                context=context,
                operation_id=operation_id,
                error_code="stored_object_mismatch",
            )
            raise ArtifactStorageUnavailable("stored object verification failed")
        completed = await self._store.complete_upload(
            context=context,
            operation_id=operation_id,
            expected_checksum=upload.checksum,
        )
        try:
            await asyncio.to_thread(self._object_store.delete, completed.staging_key)
        except Exception as error:
            logger.warning(
                "artifact staging cleanup deferred",
                extra={"error_type": type(error).__name__},
            )
        return completed

    async def download(
        self,
        subject: AuthorizationSubject,
        artifact_id: UUID,
        version: int,
    ) -> ArtifactDownload:
        return await self._download(subject, artifact_id, version, None)

    async def download_bounded(
        self,
        subject: AuthorizationSubject,
        artifact_id: UUID,
        version: int,
        *,
        max_bytes: int,
        before_read: ArtifactReadBoundary | None = None,
    ) -> ArtifactDownload:
        if type(max_bytes) is not int or not 1 <= max_bytes <= 262144:
            raise InvalidMutation("Bounded Artifact download requires a supported positive limit")
        return await self._download(subject, artifact_id, version, max_bytes, before_read)

    @observe_m1_operation("artifact_download")
    async def _download(
        self,
        subject: AuthorizationSubject,
        artifact_id: UUID,
        version: int,
        max_bytes: int | None,
        before_read: ArtifactReadBoundary | None = None,
    ) -> ArtifactDownload:
        artifact = await self._artifact(subject, artifact_id)
        await self._require_artifact(subject, Action.ARTIFACT_DOWNLOAD, artifact)
        stored_version = await self._store.get_version(subject.tenant_id, artifact.id, version)
        if stored_version is None or stored_version.storage_status != "available":
            raise ResourceNotFound("artifact version not found")
        if stored_version.scan_status in {"blocked", "failed"}:
            raise ArtifactContentRejected("artifact version is not downloadable")
        if max_bytes is not None and stored_version.size_bytes > max_bytes:
            raise ArtifactTooLarge("artifact version exceeds the bounded download limit")
        if before_read is not None:
            # Private authorization archival can itself perform slow I/O. The
            # internal producer must capture these *actual* checks again after
            # archival; the first lookup is not a transferable permission token.
            boundary_open = True
            initial_source = ArtifactReadSource(artifact, stored_version)
            boundary_failed = False
            checking = False
            latest_source: ArtifactReadSource | None = None

            async def check_current_source() -> ArtifactReadSource:
                nonlocal latest_source, checking, boundary_failed
                if not boundary_open or boundary_failed or checking:
                    boundary_failed = True
                    latest_source = None
                    raise InvalidMutation("Artifact read boundary has already closed")
                latest_source, checking = None, True
                try:
                    current = await self._artifact(subject, artifact_id)
                    pinned = await self._store.get_version(subject.tenant_id, artifact_id, version)
                    self._same_download_source(
                        initial_source.artifact, initial_source.version, current, pinned
                    )
                    assert pinned is not None
                    await self._require_artifact(subject, Action.ARTIFACT_DOWNLOAD, current)
                    # A retained or concurrent check cannot finish outside its boundary.
                    if not boundary_open or boundary_failed:
                        raise InvalidMutation("Artifact read boundary has already closed")
                    latest_source = ArtifactReadSource(current, pinned)
                    return latest_source
                except BaseException:
                    boundary_failed = True
                    raise
                finally:
                    checking = False

            try:
                if self._privacy_operations is None:
                    await before_read(check_current_source)
                else:
                    await self._privacy_operations.read_boundary(before_read, check_current_source)
            finally:
                boundary_open = False
            if latest_source is None or checking or boundary_failed:
                raise InvalidMutation("Artifact read boundary did not verify its current source")
            artifact, stored_version = latest_source.artifact, latest_source.version
        if self._privacy_operations is not None:
            self._privacy_operations.source_fence(
                "before_object_read", self._privacy_read_source(artifact, stored_version)
            )
        try:
            if max_bytes is None:
                content = await asyncio.to_thread(
                    self._object_store.get_bytes, stored_version.object_key
                )
            else:
                if not isinstance(self._object_store, BoundedArtifactObjectStore):
                    raise ArtifactStorageUnavailable("bounded object reads are unavailable")
                content = await asyncio.to_thread(
                    self._object_store.get_bytes_bounded, stored_version.object_key, max_bytes
                )
        except Exception as error:
            raise ArtifactStorageUnavailable("object storage read failed") from error
        checksum = hashlib.sha256(content).hexdigest()
        if len(content) != stored_version.size_bytes or checksum != stored_version.checksum:
            raise ArtifactStorageUnavailable("stored object integrity verification failed")
        # Object I/O can outlive a permission, scope or version change. The
        # original read grant is not permission to release those bytes now.
        current_artifact = await self._artifact(subject, artifact_id)
        current_version = await self._store.get_version(subject.tenant_id, artifact_id, version)
        self._same_download_source(artifact, stored_version, current_artifact, current_version)
        # A newer current_version/title does not replace this requested version.
        # Use today's status and grants, while retaining the existing scan policy.
        await self._require_artifact(subject, Action.ARTIFACT_DOWNLOAD, current_artifact)
        if self._privacy_operations is not None:
            assert current_version is not None
            self._privacy_operations.source_fence(
                "after_object_read", self._privacy_read_source(current_artifact, current_version)
            )
        extension = ALLOWED_MEDIA_TYPES[stored_version.media_type]
        return ArtifactDownload(
            filename=f"artifact-{artifact.id}-v{version}{extension}",
            media_type=stored_version.media_type,
            checksum=stored_version.checksum,
            size_bytes=stored_version.size_bytes,
            content=content,
        )

    @staticmethod
    def _privacy_read_source(
        artifact: ArtifactRecord, version: ArtifactVersionRecord
    ) -> dict[str, object]:
        return {
            "tenant_id": str(artifact.tenant_id),
            "organization_id": str(artifact.organization_id),
            "workspace_id": str(artifact.workspace_id),
            "artifact_id": str(artifact.id),
            "artifact_status": artifact.status,
            "version": version.version,
            "object_key": version.object_key,
            "checksum": version.checksum,
            "size_bytes": version.size_bytes,
            "media_type": version.media_type,
            "storage_status": version.storage_status,
            "scan_status": version.scan_status,
            "created_by": str(version.created_by),
        }

    @staticmethod
    def _same_download_source(
        artifact: ArtifactRecord,
        stored_version: ArtifactVersionRecord,
        current_artifact: ArtifactRecord,
        current_version: ArtifactVersionRecord | None,
    ) -> None:
        if (
            current_artifact.id,
            current_artifact.tenant_id,
            current_artifact.organization_id,
            current_artifact.workspace_id,
        ) != (
            artifact.id,
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
        ):
            raise ArtifactStorageUnavailable("artifact scope changed during content read")
        if current_version is None or current_version.storage_status != "available":
            raise ResourceNotFound("artifact version not found")
        if current_version.scan_status in {"blocked", "failed"}:
            raise ArtifactContentRejected("artifact version is not downloadable")
        if (
            current_version.artifact_id,
            current_version.version,
            current_version.object_key,
            current_version.checksum,
            current_version.size_bytes,
            current_version.media_type,
            current_version.created_by,
        ) != (
            stored_version.artifact_id,
            stored_version.version,
            stored_version.object_key,
            stored_version.checksum,
            stored_version.size_bytes,
            stored_version.media_type,
            stored_version.created_by,
        ):
            raise ArtifactStorageUnavailable("artifact version changed during content read")

    async def _artifact(self, subject: AuthorizationSubject, artifact_id: UUID) -> ArtifactRecord:
        artifact = await self._store.get_artifact(subject.tenant_id, artifact_id)
        if artifact is None:
            raise ResourceNotFound("artifact not found")
        return artifact

    async def _evidence(self, subject: AuthorizationSubject, evidence_id: UUID) -> EvidenceRecord:
        evidence = await self._store.get_evidence(subject.tenant_id, evidence_id)
        if evidence is None:
            raise ResourceNotFound("evidence not found")
        return evidence

    async def _link_endpoints(
        self,
        subject: AuthorizationSubject,
        artifact_id: UUID,
        artifact_version: int,
        evidence_id: UUID,
    ) -> tuple[ArtifactRecord, EvidenceRecord]:
        if artifact_version < 1:
            raise InvalidMutation("artifact_version must be positive")
        artifact = await self._artifact(subject, artifact_id)
        version = await self._store.get_version(subject.tenant_id, artifact.id, artifact_version)
        if version is None:
            raise ResourceNotFound("artifact version not found")
        evidence = await self._evidence(subject, evidence_id)
        return artifact, evidence

    async def _require_artifact(
        self,
        subject: AuthorizationSubject,
        action: Action,
        artifact: ArtifactRecord,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        return await self._require(
            subject,
            action,
            "artifact",
            artifact.id,
            ResourceScope(
                subject.tenant_id,
                organization_id=artifact.organization_id,
                workspace_id=artifact.workspace_id,
            ),
            ResourceAttributes(status=artifact.status),
        )

    async def _require_evidence(
        self,
        subject: AuthorizationSubject,
        action: Action,
        evidence: EvidenceRecord,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        return await self._require(
            subject,
            action,
            "evidence",
            evidence.id,
            _evidence_scope(evidence),
            ResourceAttributes(status="active"),
        )

    async def _require(
        self,
        subject: AuthorizationSubject,
        action: Action,
        resource_type: str,
        resource_id: UUID | None,
        scope: ResourceScope,
        resource: ResourceAttributes | None = None,
    ) -> tuple[ActorContext, AuthorizationDecision]:
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=action.value,
                resource_type=resource_type,
                resource_id=resource_id,
                scope=scope,
            ),
            resource=resource,
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return context, decision

    async def _list_snapshot(
        self, subject: AuthorizationSubject, action: Action, resource_type: str
    ) -> AuthorizationSnapshot:
        snapshot, decision = await self._authorization.authorize_with_snapshot(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                action=action.value,
                resource_type=resource_type,
                resource_id=None,
                scope=ResourceScope(subject.tenant_id),
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if snapshot is None or not decision.allowed:
            raise AuthorizationDenied("the requested action is not allowed")
        return snapshot


async def validate_artifact_upload(
    *,
    filename: str,
    media_type: str,
    chunks: AsyncIterable[bytes],
    expected_checksum: str | None,
    max_bytes: int,
) -> ValidatedArtifactUpload:
    normalized_filename = _filename(filename)
    normalized_media_type = media_type.strip().lower()
    expected_extension = ALLOWED_MEDIA_TYPES.get(normalized_media_type)
    if expected_extension is None or not normalized_filename.lower().endswith(expected_extension):
        raise ArtifactMediaTypeRejected("filename extension and media type are not allowed")
    expected = _expected_checksum(expected_checksum)
    payload = bytearray()
    digest = hashlib.sha256()
    async for chunk in chunks:
        if not isinstance(chunk, bytes):
            raise ArtifactContentRejected("upload chunks must be bytes")
        if not chunk:
            continue
        if len(payload) + len(chunk) > max_bytes:
            raise ArtifactTooLarge("artifact exceeds the configured upload limit")
        payload.extend(chunk)
        digest.update(chunk)
    if not payload:
        raise ArtifactContentRejected("artifact content must not be empty")
    content = bytes(payload)
    checksum = digest.hexdigest()
    if expected is not None and expected != checksum:
        raise ArtifactContentRejected("expected checksum does not match uploaded content")
    _verify_content(normalized_media_type, content)
    return ValidatedArtifactUpload(
        filename=normalized_filename,
        media_type=normalized_media_type,
        checksum=checksum,
        size_bytes=len(content),
        content=content,
    )


def _filename(value: str) -> str:
    if (
        not value
        or value != value.strip()
        or len(value) > 255
        or "\x00" in value
        or "/" in value
        or "\\" in value
        or PurePosixPath(value).name != value
        or value in {".", ".."}
    ):
        raise ArtifactContentRejected("filename must be a safe basename")
    return value


def _expected_checksum(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().lower()
    if len(normalized) != 64 or any(
        character not in "0123456789abcdef" for character in normalized
    ):
        raise ArtifactContentRejected("expected checksum must be SHA-256 hex")
    return normalized


def _required_checksum(value: str) -> str:
    normalized = _expected_checksum(value)
    if normalized is None:
        raise InvalidMutation("checksum is required")
    return normalized


def _bounded_text(value: str, field: str, maximum: int) -> str:
    normalized = value.strip()
    if not normalized or normalized != value or len(normalized) > maximum or "\x00" in value:
        raise InvalidMutation(f"{field} must be trimmed and at most {maximum} characters")
    return normalized


def _optional_text(value: str | None, field: str, maximum: int) -> str | None:
    if value is None:
        return None
    return _bounded_text(value, field, maximum)


def _relation_type(value: str) -> str:
    normalized = _bounded_text(value, "relation_type", 64)
    if not normalized[0].isalpha() or any(
        character not in "abcdefghijklmnopqrstuvwxyz0123456789_" for character in normalized
    ):
        raise InvalidMutation(
            "relation_type must start with a letter and contain lowercase letters, digits, or _"
        )
    return normalized


def _evidence_scope(record: EvidenceRecord) -> ResourceScope:
    return ResourceScope(
        record.tenant_id,
        organization_id=record.organization_id,
        workspace_id=record.workspace_id,
    )


def _reconciliation_result(
    upload: ArtifactUploadRecord, reconciled_at: datetime
) -> ArtifactReconciliationResult:
    return ArtifactReconciliationResult(
        tenant_id=upload.artifact.tenant_id,
        operation_id=upload.operation_id,
        artifact_id=upload.artifact.id,
        artifact_version=upload.artifact_version.version,
        state=upload.state,
        reconciled_at=reconciled_at,
    )


def _verify_content(media_type: str, content: bytes) -> None:
    if media_type == "application/pdf":
        if not content.startswith(b"%PDF-"):
            raise ArtifactMediaTypeRejected("PDF content signature is missing")
        return
    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ArtifactMediaTypeRejected("text and JSON uploads must be valid UTF-8") from error
    if media_type == "application/json":
        try:
            json.loads(text)
        except json.JSONDecodeError as error:
            raise ArtifactMediaTypeRejected("JSON upload is not valid JSON") from error


def _business_key(value: str) -> None:
    if not value or value != value.strip() or len(value) > 128:
        raise InvalidMutation("business_key must be trimmed and at most 128 characters")


def _staging_key(environment: str, tenant_id: UUID, operation_id: UUID, checksum: str) -> str:
    return f"{environment}/tenants/{tenant_id}/_staging/{operation_id}/{checksum}"


def _final_key_prefix(environment: str, tenant_id: UUID, artifact_id: UUID) -> str:
    return f"{environment}/tenants/{tenant_id}/artifacts/{artifact_id}"


def _page[RecordT](
    records: tuple[RecordT, ...],
    *,
    limit: int,
    cursor: str | None,
    key: Callable[[RecordT], tuple[str, UUID]],
) -> Page[RecordT]:
    if limit < 1 or limit > 100:
        raise InvalidCursor("limit must be between 1 and 100")
    ordered = tuple(sorted(records, key=key))
    start = 0
    if cursor is not None:
        cursor_id = _decode_cursor(cursor)
        for index, record in enumerate(ordered):
            if key(record)[1] == cursor_id:
                start = index + 1
                break
        else:
            raise InvalidCursor("cursor is invalid for the authorized result set")
    items = ordered[start : start + limit]
    next_cursor = None
    if start + limit < len(ordered) and items:
        next_cursor = base64.urlsafe_b64encode(key(items[-1])[1].bytes).rstrip(b"=").decode()
    return Page(items=items, total=len(ordered), next_cursor=next_cursor)


def _decode_cursor(value: str) -> UUID:
    try:
        padding = "=" * (-len(value) % 4)
        raw = base64.b64decode(value + padding, altchars=b"-_", validate=True)
        if len(raw) != 16:
            raise ValueError("wrong cursor length")
        return UUID(bytes=raw)
    except (TypeError, ValueError) as error:
        raise InvalidCursor("cursor is invalid") from error
