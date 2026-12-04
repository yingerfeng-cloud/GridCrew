"""Private original authorization at each publication HTTP admission boundary."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any
from uuid import UUID

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.authorization_capture import (
    AuthorizationCapture,
    authorization_evaluator_checksum,
)
from gridcrew_application.capability_identity import capability_request_hash
from gridcrew_application.document_publications import PublicationPermit
from gridcrew_application.historical_publication_authorization import (
    original_publication_authorization_violations,
)
from gridcrew_contracts.document_publications import (
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationIntent,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.file_tool_authorizations import (
    CapturedFileArtifact,
    CapturedFileArtifactVersion,
)
from gridcrew_contracts.gateways import GatewayExecutionContext
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.publication_authorizations import (
    PUBLICATION_AUTHORIZATION_KIND,
    PublicationAuthorizationDocument,
    PublicationAuthorizationEnvelope,
    PublicationAuthorizationInputs,
    publication_authorization_identity,
    publication_authorization_key,
)
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_publication_dispatches import TaskPublicationSendDocument
from gridcrew_contracts.task_publication_previews import (
    TaskPublicationPreviewDispatch,
    TaskPublicationPreviewRequest,
)
from gridcrew_contracts.tool_authorizations import CapturedToolResource
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs
from gridcrew_persistence.model_observations import ObservationBlobs
from gridcrew_persistence.models import EmployeeRelease, Evidence, Task, Workspace
from gridcrew_persistence.publication_preview_checks import SqlPublicationPreviewChecks
from gridcrew_persistence.selected_permissions import require_current_actions

if TYPE_CHECKING:
    from gridcrew_persistence.publication_preview_evidence import SqlPublicationPreviewEvidence

KIND = PUBLICATION_AUTHORIZATION_KIND
SOURCE = "gridcrew.publication-gateway.authorization.v1"
Request = TaskPublicationPreviewRequest | TaskAgentStepRequest
Dispatch = TaskPublicationPreviewDispatch | TaskPublicationSendDocument


def context(request: Request) -> GatewayExecutionContext:
    return (
        request.opening.decision.inputs.context
        if isinstance(request, TaskPublicationPreviewRequest)
        else request.decision.inputs.context
    )


def dispatch_identity(dispatch: Dispatch) -> UUID:
    return (
        dispatch.request.operation_id
        if isinstance(dispatch, TaskPublicationPreviewDispatch)
        else dispatch.operation_id
    )


def publication_authorization_capture_envelope(
    capture: AuthorizationCapture,
) -> PublicationAuthorizationInputs:
    try:
        if capture.unavailable:
            raise ValueError
        value = PublicationAuthorizationInputs(
            evaluator_checksum=authorization_evaluator_checksum(),
            snapshots=dict(capture.snapshots),
            checks=tuple(capture.checks),
        )
        if len(value.model_dump_json().encode()) > 2097152:
            raise ValueError
        return value
    except ValueError:
        raise InvalidMutation(
            "Original publication authorization is unavailable or oversized"
        ) from None


async def read_publication_authorization_bytes(
    blobs: ModelSourceBlobs,
    key: str,
    checksum: str,
    size: int,
    *,
    before_get: Callable[[], Awaitable[None]] | None = None,
) -> bytes:
    metadata = await asyncio.to_thread(blobs.head, key)
    if not 1 <= size <= 4194304 or (
        metadata.size_bytes,
        metadata.checksum,
        metadata.media_type,
    ) != (size, checksum, "application/octet-stream"):
        raise InvalidMutation("Stored publication authorization metadata differs")
    if before_get is not None:
        await before_get()
    raw = await asyncio.to_thread(blobs.get_bytes_bounded, key, 4194304)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
        raise InvalidMutation("Stored publication authorization bytes differ")
    return raw


@dataclass(frozen=True, slots=True)
class PreparedPublicationAuthorization:
    envelope: PublicationAuthorizationEnvelope
    document: PublicationAuthorizationDocument


class SqlPublicationSendAuthorizations:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        blobs: ObservationBlobs,
        *,
        environment: str,
    ) -> None:
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("Explicit publication storage environment is required")
        if (
            collector.actor_type is not ActorType.SERVICE
            or collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("Publication authorization requires a trusted independent collector")
        self.sessions, self.authorization, self.collector = sessions, authorization, collector
        self.blobs, self.environment = blobs, environment

    async def require_unused(self, session: AsyncSession, dispatch: Dispatch) -> None:
        if (
            await session.get(
                Evidence, publication_authorization_identity(dispatch_identity(dispatch))
            )
            is not None
        ):
            raise IdempotencyConflict("Publication send authorization has already been consumed")

    async def collector_context(
        self, session: AsyncSession, request: Request, dispatch: Dispatch
    ) -> tuple[ActorContext, Task]:
        c, subject = context(request), self.collector
        if subject.tenant_id != c.scope.tenant_id or subject.principal_id == c.actor_principal_id:
            raise AuthorizationDenied("Publication requires an independent scoped collector")
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        if task is None or (task.organization_id, task.workspace_id, task.employee_release_id) != (
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise InvalidMutation("Publication collector Task scope changed")
        scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        identity = publication_authorization_identity(dispatch_identity(dispatch))
        result = await require_current_actions(
            self.authorization,
            subject,
            (
                (
                    AuthorizationRequest("execution:read", "workflow_execution", task.id, scope),
                    ResourceAttributes(task.owner_principal_id),
                ),
                (
                    AuthorizationRequest("evidence:create", "evidence", None, scope),
                    ResourceAttributes(subject.principal_id),
                ),
                (
                    AuthorizationRequest("evidence:read", "evidence", identity, scope),
                    ResourceAttributes(status="active"),
                ),
            ),
        )
        if (
            result.tenant_id,
            result.principal_id,
            result.actor_type,
            result.authentication_method,
        ) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Publication collector identity differs")
        return result, task

    async def sources(
        self,
        session: AsyncSession,
        request: Request,
        subject: AuthorizationSubject,
        intent: DocumentPublicationIntent,
        permit: PublicationPermit,
        checks: SqlPublicationPreviewChecks,
        *,
        previews: SqlPublicationPreviewEvidence | None = None,
        write_checksum: str | None = None,
    ) -> dict[str, Any]:
        """Actual SQL/Registry/environment/Artifact sources, never reconstructed from checks."""
        c = context(request)
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        release = await session.scalar(
            select(EmployeeRelease)
            .where(
                EmployeeRelease.tenant_id == c.scope.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
            .execution_options(populate_existing=True)
        )
        workspace = await session.scalar(
            select(Workspace)
            .where(Workspace.tenant_id == c.scope.tenant_id, Workspace.id == c.scope.workspace_id)
            .execution_options(populate_existing=True)
        )
        if (
            task is None
            or release is None
            or workspace is None
            or (
                task.organization_id,
                task.workspace_id,
                task.employee_release_id,
                release.checksum,
                payload_checksum(release.snapshot),
                release.release_version,
                release.status,
                release.source_kind,
                workspace.organization_id,
                workspace.status,
            )
            != (
                c.scope.organization_id,
                c.scope.workspace_id,
                c.release.object_id,
                c.release.checksum,
                c.release.checksum,
                c.release.version,
                "executable",
                "assembly",
                c.scope.organization_id,
                "active",
            )
        ):
            raise InvalidMutation("Publication sources differ from their actual Task and release")
        body = AssembledReleaseSnapshot.model_validate(release.snapshot)
        policy_ref = body.content.data_scope_policy
        if policy_ref is None:
            raise InvalidMutation("Publication requires its fixed data policy")
        policy_owner = await checks.policies.get_object(
            subject, AssetKind.DATA_SCOPE_POLICY, policy_ref.object_id
        )
        policy = await checks.policies.get_version(
            subject, AssetKind.DATA_SCOPE_POLICY, policy_ref.object_id, policy_ref.version
        )
        environment = await checks.environments.get_version(
            subject, intent.environment, writing=True
        )
        resources = []
        nodes = {n.descriptor.reference: n for n in body.dependency_manifest.nodes}
        for ref in (intent.tool, intent.connector):
            obj = await checks.registry.get_object(subject, AssetKind(ref.kind), ref.object_id)
            version = await checks.registry.get_version(
                subject, AssetKind(ref.kind), ref.object_id, ref.version
            )
            if (
                ref not in nodes
                or version.reference != asset_reference_from_contract(ref)
                or version.descriptor().to_payload()
                != nodes[ref].descriptor.model_dump(mode="json")
            ):
                raise InvalidMutation("Publication capability source changed")
            resources.append(
                CapturedToolResource(
                    reference=ref, owner_principal_id=obj.owner_principal_id, status=obj.status
                )
            )
        resources.append(
            CapturedToolResource(
                reference=intent.environment,
                owner_principal_id=environment.object.owner_principal_id,
                status=environment.object.status,
            )
        )
        artifact = await checks.artifacts.get_artifact(
            subject, intent.parameters.source.artifact_id
        )
        artifact_version = await checks.artifacts._store.get_version(
            subject.tenant_id, artifact.id, intent.parameters.source.artifact_version
        )
        if artifact_version is None:
            raise InvalidMutation("Publication source version is unavailable")
        preview = None
        if isinstance(request, TaskAgentStepRequest):
            if previews is None or permit.approval_document is None or request.approval is None:
                raise InvalidMutation(
                    "Publication authorization lacks its actual approval and preview"
                )
            reference, preview = await previews.read(
                permit.approval_document.request,
                request.step.step_key,
                request.step.capability,
                intent.parameters,
                subject,
            )
            if (
                reference != permit.preview_reference
                or preview.preview != permit.preview
                or preview.dispatch.intent != intent
            ):
                raise InvalidMutation("Publication authorization preview differs")
        elif previews is not None or write_checksum is not None:
            raise InvalidMutation("Preview cannot claim approved write sources")
        return dict(
            request=request,
            intent=intent,
            authority_phase=permit.phase,
            release=body,
            data_scope_policy=policy.snapshot,
            environment=environment.snapshot,
            task_owner_principal_id=task.owner_principal_id,
            requester_principal_id=task.requester_principal_id,
            task_input_manifest=TaskAgentInputManifest.model_validate(task.input_manifest),
            task_input_digest=task.input_digest,
            workspace_status=workspace.status,
            release_status=release.status,
            data_scope_policy_owner_principal_id=policy_owner.owner_principal_id,
            data_scope_policy_status=policy_owner.status,
            resources=tuple(sorted(resources, key=lambda r: r.reference.model_dump_json())),
            artifact=CapturedFileArtifact(
                id=artifact.id,
                tenant_id=artifact.tenant_id,
                organization_id=artifact.organization_id,
                workspace_id=artifact.workspace_id,
                status=artifact.status,
            ),
            version=CapturedFileArtifactVersion.model_validate(asdict(artifact_version)),
            approval_document=permit.approval_document,
            approval_execution=permit.approval_execution,
            preview_evidence=preview,
            write_checksum=write_checksum,
        )

    async def prepare(
        self, request: Request, dispatch: Dispatch, envelope: PublicationAuthorizationEnvelope
    ) -> PreparedPublicationAuthorization:
        async with self.sessions() as session:
            await self.require_unused(session, dispatch)
            await self.collector_context(session, request, dispatch)
        if (
            original_publication_authorization_violations(
                envelope, dispatch, request, intent=envelope.intent
            )
            != ()
        ):
            raise InvalidMutation("Publication needs complete allowed original authorization")
        raw = envelope.model_dump_json().encode()
        try:
            PublicationAuthorizationEnvelope.model_validate(
                decode_json(raw, max_bytes=4194304, max_depth=40, max_nodes=524288)
            )
        except ValueError:
            raise InvalidMutation(
                "Publication authorization exceeds its private shape limit"
            ) from None
        doc = self._document(request, dispatch, envelope, raw)
        doc = doc.model_copy(
            update={"object_key": publication_authorization_key(self.environment, doc)}
        )
        await asyncio.to_thread(
            self.blobs.put_bytes,
            doc.object_key,
            raw,
            media_type="application/octet-stream",
            checksum=doc.body_checksum,
        )

        async def current_collector() -> None:
            async with self.sessions() as session:
                await self.collector_context(session, request, dispatch)

        await read_publication_authorization_bytes(
            self.blobs,
            doc.object_key,
            doc.body_checksum,
            doc.body_bytes,
            before_get=current_collector,
        )
        async with self.sessions() as session:
            await self.collector_context(session, request, dispatch)
        return PreparedPublicationAuthorization(envelope, doc)

    async def commit(
        self,
        session: AsyncSession,
        request: Request,
        dispatch: Dispatch,
        prepared: PreparedPublicationAuthorization,
    ) -> None:
        await self.require_unused(session, dispatch)
        collector, task = await self.collector_context(session, request, dispatch)
        source = prepared.envelope
        if (
            task.owner_principal_id,
            task.requester_principal_id,
            task.input_manifest,
            task.input_digest,
        ) != (
            source.task_owner_principal_id,
            source.requester_principal_id,
            source.task_input_manifest.model_dump(mode="json"),
            source.task_input_digest,
        ):
            raise InvalidMutation("Publication Task ownership or input changed before commit")
        doc = prepared.document.model_copy(
            update={
                "dispatch_checksum": publication_checksum(dispatch),
                "native_checksum": publication_checksum(dispatch.native),
                "confirmed_at": datetime.now(UTC),
            }
        )
        deadline = (
            request.opening.deadline_at
            if isinstance(request, TaskPublicationPreviewRequest)
            else min(request.execution_deadline, source.intent.expires_at)
        )
        if doc.confirmed_at >= deadline:
            raise InvalidMutation("Publication authorization expired before commit")
        identity = publication_authorization_identity(doc.dispatch_id)
        checksum = publication_checksum(doc)
        session.add(
            Evidence(
                id=identity,
                tenant_id=doc.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
                source_kind=KIND,
                source=SOURCE,
                request_id=str(identity),
                service_or_model_version=PUBLICATION_TOOL_BINDING,
                data_time=doc.confirmed_at,
                checksum=checksum,
                verification_status="verified",
                verification_details=doc.model_dump(mode="json"),
                schema_version=1,
                actor_id=collector.principal_id,
                correlation_id=collector.correlation_id,
                trace_id=collector.trace_id,
            )
        )
        await append_change(
            session,
            context=collector,
            metadata=MutationMetadata(
                action="tool_call:publication_authorization_captured",
                idempotency_key=f"publication-authorization:{identity}",
                request_digest=checksum,
                policy_versions=collector.policy_versions,
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            before=None,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
            result={"id": str(identity), "dispatch_id": str(doc.dispatch_id)},
        )

    def _document(
        self,
        request: Request,
        dispatch: Dispatch,
        envelope: PublicationAuthorizationEnvelope,
        raw: bytes,
    ) -> PublicationAuthorizationDocument:
        c = context(request)
        return PublicationAuthorizationDocument(
            tenant_id=c.scope.tenant_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            task_id=c.owner_id,
            dispatch_id=dispatch_identity(dispatch),
            dispatch_checksum=publication_checksum(dispatch),
            request_checksum=request.checksum
            if isinstance(request, TaskPublicationPreviewRequest)
            else capability_request_hash(request),
            native_checksum=publication_checksum(dispatch.native),
            actor_principal_id=c.actor_principal_id,
            physical_phase="preview"
            if isinstance(dispatch, TaskPublicationPreviewDispatch)
            else dispatch.phase,
            authority_phase=envelope.authority_phase,
            intent_checksum=envelope.intent.checksum,
            confirmed_at=datetime.now(UTC),
            evaluator_checksum=envelope.iam.evaluator_checksum,
            check_count=len(envelope.iam.checks),
            object_key="pending",
            body_checksum=hashlib.sha256(raw).hexdigest(),
            body_bytes=len(raw),
        )
