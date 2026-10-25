"""Capture physical previews via real M1 uploads and separate private Evidence facts."""

import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import uuid5

from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthenticationMethod,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.document_publications import PublicationObservation
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetVersionContract, FrozenContract, PayloadReference
from gridcrew_contracts.document_publications import (
    DocumentPublicationInput,
    DocumentPublicationPreview,
    publication_checksum,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent import TaskAgentPreviewRequirement
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalPreviewReference,
)
from gridcrew_contracts.task_publication_previews import (
    PREVIEW_EVIDENCE_KIND,
    PREVIEW_EVIDENCE_SOURCE,
    TaskPublicationPreviewEvidence,
    TaskPublicationPreviewRequest,
    TaskPublicationPreviewTarget,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import ArtifactEvidenceLink, Evidence, Task
from gridcrew_persistence.selected_permissions import require_current_actions
from gridcrew_persistence.task_publication_previews import SqlTaskPublicationPreviews


class SqlPublicationPreviewEvidence:
    def __init__(
        self,
        store: SqlTaskPublicationPreviews,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
    ) -> None:
        if (
            collector.actor_type is not ActorType.SERVICE
            or collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("Preview capture requires an independent trusted collector")
        self.store, self.sessions = store, store.sessions
        self.authorization, self.collector, self.artifacts = authorization, collector, artifacts

    async def preflight(self, request: TaskPublicationPreviewRequest) -> None:
        async with self.sessions() as session:
            await self._collector(session, request)

    async def _collector(
        self,
        session: AsyncSession,
        request: TaskPublicationPreviewRequest,
        pins: tuple[PayloadReference, ...] = (),
    ) -> tuple[ActorContext, Task]:
        c = request.opening.decision.inputs.context
        if (
            self.collector.tenant_id != c.scope.tenant_id
            or self.collector.principal_id == c.actor_principal_id
        ):
            raise InvalidMutation("Preview collector must be independent in the same tenant")
        task = await session.scalar(
            select(Task).where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
        )
        if task is None or (task.organization_id, task.workspace_id, task.employee_release_id) != (
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise InvalidMutation("Preview capture Task differs from its original scope")
        scope = ResourceScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
        targets = [
            (
                AuthorizationRequest(
                    Action.EXECUTION_READ.value, "workflow_execution", task.id, scope
                ),
                ResourceAttributes(task.owner_principal_id),
            ),
            (
                AuthorizationRequest(Action.ARTIFACT_CREATE.value, "artifact", None, scope),
                ResourceAttributes(),
            ),
            (
                AuthorizationRequest(Action.EVIDENCE_CREATE.value, "evidence", None, scope),
                ResourceAttributes(status="active"),
            ),
            (
                AuthorizationRequest(
                    Action.EVIDENCE_READ.value,
                    "evidence",
                    uuid5(request.operation_id, "evidence"),
                    scope,
                ),
                ResourceAttributes(status="active"),
            ),
        ]
        for pin in pins:
            for action in (
                Action.ARTIFACT_CREATE_VERSION,
                Action.ARTIFACT_READ,
                Action.ARTIFACT_DOWNLOAD,
                Action.ARTIFACT_EVIDENCE_LINK,
            ):
                targets.append(
                    (
                        AuthorizationRequest(action.value, "artifact", pin.artifact_id, scope),
                        ResourceAttributes(status="active"),
                    )
                )
        return await require_current_actions(
            self.authorization, self.collector, tuple(targets)
        ), task

    async def _bytes(
        self, request: TaskPublicationPreviewRequest, pin: PayloadReference, expected: bytes
    ) -> None:
        c = request.opening.decision.inputs.context
        artifact = await self.artifacts.get_artifact(self.collector, pin.artifact_id)
        versions = await self.artifacts.list_versions(self.collector, pin.artifact_id)
        version = next((v for v in versions if v.version == pin.artifact_version), None)
        if (
            (artifact.tenant_id, artifact.organization_id, artifact.workspace_id, artifact.status)
            != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id, "active")
            or version is None
            or version.scan_status not in {"not_scanned", "clean"}
            or (
                version.checksum,
                version.size_bytes,
                version.media_type,
                version.storage_status,
                version.created_by,
            )
            != (
                pin.checksum,
                len(expected),
                "application/json",
                "available",
                self.collector.principal_id,
            )
        ):
            raise InvalidMutation("Preview Artifact differs from its committed collector version")
        actual = await self.artifacts.download_bounded(
            self.collector, pin.artifact_id, pin.artifact_version, max_bytes=max(len(expected), 1)
        )
        if (
            actual.content != expected
            or (actual.checksum, actual.media_type, actual.size_bytes)
            != (pin.checksum, "application/json", len(expected))
            or hashlib.sha256(expected).hexdigest() != pin.checksum
        ):
            raise InvalidMutation("Preview Artifact bytes do not match their immutable source")

    async def _save(
        self, request: TaskPublicationPreviewRequest, kind: str, raw: bytes
    ) -> PayloadReference:
        async with self.sessions() as session:
            _, task = await self._collector(session, request)
        artifact = await self.artifacts.create_artifact(
            self.collector,
            workspace_id=task.workspace_id,
            business_key="pub-preview-" + uuid5(request.operation_id, kind).hex,
            title="M3 isolated publication preview " + kind,
            idempotency_key=f"publication-preview:{request.operation_id}:{kind}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield raw

        sha = hashlib.sha256(raw).hexdigest()
        uploaded = await self.artifacts.upload_version(
            self.collector,
            artifact.id,
            filename=f"publication-preview-{kind}.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=sha,
            idempotency_key=f"publication-preview:{request.operation_id}:{kind}:upload",
        )
        if (uploaded.state, uploaded.actor_id, uploaded.artifact_version.artifact_id) != (
            "committed",
            self.collector.principal_id,
            artifact.id,
        ):
            raise InvalidMutation("Preview requires its actual committed M1 upload")
        pin = PayloadReference(
            artifact_id=artifact.id,
            artifact_version=uploaded.artifact_version.version,
            checksum=sha,
        )
        await self._bytes(request, pin, raw)
        return pin

    async def capture(
        self, request: TaskPublicationPreviewRequest, observation: PublicationObservation
    ) -> TaskAgentApprovalPreviewReference:
        request = TaskPublicationPreviewRequest.model_validate(request.model_dump())
        async with self.sessions() as session:
            operation, sent = await self.store.recorded(session, request)
            await self._collector(session, request)
            old = (operation.external_receipt or {}).get("capture")
        value = DocumentPublicationPreview.model_validate(
            decode_json(observation.raw_response, max_bytes=8192)
        )
        if (
            not isinstance(observation.value, DocumentPublicationPreview)
            or value != observation.value
            or observation.intent != sent.intent
            or observation.observed_at < sent.dispatched_at
            or observation.observed_at > datetime.now(UTC) + timedelta(seconds=1)
        ):
            raise InvalidMutation(
                "Preview observation differs from its actual dispatched HTTP read"
            )
        if old is not None:
            document = TaskPublicationPreviewEvidence.model_validate(old)
            if (
                document.preview != value
                or document.raw.checksum != hashlib.sha256(observation.raw_response).hexdigest()
            ):
                raise IdempotencyConflict("Original preview capture cannot be replaced")
            return await self._verified(request, document)
        raw = await self._save(request, "raw", observation.raw_response)
        target = await self._save(
            request,
            "target",
            assembly_bytes(
                TaskPublicationPreviewTarget(intent=sent.intent).model_dump(mode="json")
            ),
        )
        parameters = await self._save(
            request, "parameters", assembly_bytes(sent.intent.parameters.model_dump(mode="json"))
        )
        document = TaskPublicationPreviewEvidence(
            dispatch=sent,
            preview=value,
            raw=raw,
            target=target,
            parameters=parameters,
            collector_principal_id=self.collector.principal_id,
            received_at=observation.observed_at,
            body_bytes=len(observation.raw_response),
        )
        c = request.opening.decision.inputs.context
        evidence_id = uuid5(request.operation_id, "evidence")
        async with self.sessions() as session, session.begin():
            await self.store._lock(session, request)
            operation, latest = await self.store.recorded(session, request)
            if latest != sent:
                raise IdempotencyConflict("Preview dispatch changed during capture")
            previous = (operation.external_receipt or {}).get("capture")
            if previous is not None:
                original = TaskPublicationPreviewEvidence.model_validate(previous)
                if original != document:
                    raise IdempotencyConflict("Concurrent preview capture differs")
            else:
                if await session.get(Evidence, evidence_id) is not None:
                    raise IdempotencyConflict("Preview has orphaned Evidence")
                context, task = await self._collector(session, request, (raw, target, parameters))
                session.add(
                    Evidence(
                        id=evidence_id,
                        tenant_id=c.scope.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        source_kind=PREVIEW_EVIDENCE_KIND,
                        source=PREVIEW_EVIDENCE_SOURCE,
                        request_id=str(request.operation_id),
                        service_or_model_version=value.service_version,
                        data_time=value.observed_at,
                        checksum=publication_checksum(value),
                        verification_status="verified",
                        verification_details=document.model_dump(mode="json"),
                        schema_version=1,
                        actor_id=self.collector.principal_id,
                        correlation_id=request.opening.correlation_id,
                        trace_id=request.opening.trace_id,
                    )
                )
                await session.flush()
                for kind, pin in (("raw", raw), ("target", target), ("parameters", parameters)):
                    link_id = uuid5(request.operation_id, "preview-" + kind + "-link")
                    if await session.get(ArtifactEvidenceLink, link_id) is not None:
                        raise IdempotencyConflict("Preview has an orphaned Artifact association")
                    session.add(
                        ArtifactEvidenceLink(
                            id=link_id,
                            tenant_id=c.scope.tenant_id,
                            artifact_id=pin.artifact_id,
                            artifact_version=pin.artifact_version,
                            evidence_id=evidence_id,
                            relation_type="publication_preview_" + kind,
                            status="active",
                            created_by=self.collector.principal_id,
                        )
                    )
                operation.external_receipt = {
                    "dispatch": sent.model_dump(mode="json"),
                    "capture": document.model_dump(mode="json"),
                }
                operation.result_digest = payload_checksum(document.model_dump(mode="json"))
                operation.state, operation.completed_run_id = "applied", sent.native.binding.run_id
                operation.outcome_verified_at = datetime.now(UTC)
                await append_change(
                    session,
                    context=context,
                    metadata=MutationMetadata(
                        action="tool_call:preview_captured",
                        idempotency_key=f"publication-preview:{request.operation_id}:capture",
                        request_digest=request.checksum,
                        policy_versions=context.policy_versions,
                    ),
                    object_type="tool_call",
                    object_id=uuid5(request.operation_id, "registration"),
                    object_version=1,
                    result={
                        "operation_id": str(request.operation_id),
                        "evidence_id": str(evidence_id),
                        "preview_checksum": publication_checksum(value),
                    },
                    before=None,
                    organization_id=c.scope.organization_id,
                    workspace_id=c.scope.workspace_id,
                )
        return await self._verified(request, document)

    async def _facts(
        self, request: TaskPublicationPreviewRequest, document: TaskPublicationPreviewEvidence
    ) -> None:
        c = request.opening.decision.inputs.context
        evidence_id = uuid5(request.operation_id, "evidence")
        async with self.sessions() as session:
            operation, sent = await self.store.recorded(session, request)
            row = await session.get(Evidence, evidence_id)
            if (
                row is None
                or document.dispatch != sent
                or document.collector_principal_id != self.collector.principal_id
                or (
                    operation.state,
                    operation.completed_run_id,
                    operation.result_digest,
                    (operation.external_receipt or {}).get("capture"),
                )
                != (
                    "applied",
                    sent.native.binding.run_id,
                    payload_checksum(document.model_dump(mode="json")),
                    document.model_dump(mode="json"),
                )
            ):
                raise InvalidMutation(
                    "Preview has no exact independently captured physical Evidence"
                )
            if (
                row.tenant_id,
                row.organization_id,
                row.workspace_id,
                row.source_kind,
                row.source,
                row.request_id,
                row.service_or_model_version,
                row.data_time,
                row.checksum,
                row.verification_status,
                row.verification_details,
                row.schema_version,
                row.actor_id,
            ) != (
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                PREVIEW_EVIDENCE_KIND,
                PREVIEW_EVIDENCE_SOURCE,
                str(request.operation_id),
                document.preview.service_version,
                document.preview.observed_at,
                publication_checksum(document.preview),
                "verified",
                document.model_dump(mode="json"),
                1,
                self.collector.principal_id,
            ):
                raise InvalidMutation("Preview Evidence source, scope or verified facts changed")
            for kind, pin in (
                ("raw", document.raw),
                ("target", document.target),
                ("parameters", document.parameters),
            ):
                link = await session.get(
                    ArtifactEvidenceLink, uuid5(request.operation_id, "preview-" + kind + "-link")
                )
                if link is None or (
                    link.tenant_id,
                    link.artifact_id,
                    link.artifact_version,
                    link.evidence_id,
                    link.relation_type,
                    link.status,
                    link.created_by,
                ) != (
                    c.scope.tenant_id,
                    pin.artifact_id,
                    pin.artifact_version,
                    evidence_id,
                    "publication_preview_" + kind,
                    "active",
                    self.collector.principal_id,
                ):
                    raise InvalidMutation("Preview has no unchanged active Artifact association")
            await self._collector(
                session, request, (document.raw, document.target, document.parameters)
            )

    async def _verified(
        self, request: TaskPublicationPreviewRequest, document: TaskPublicationPreviewEvidence
    ) -> TaskAgentApprovalPreviewReference:
        evidence_id = uuid5(request.operation_id, "evidence")
        sent = document.dispatch
        await self._facts(request, document)
        # Keep the original received bytes, including original JSON formatting.
        raw = await self.artifacts.download_bounded(
            self.collector, document.raw.artifact_id, document.raw.artifact_version, max_bytes=8192
        )
        await self._bytes(request, document.raw, raw.content)
        if (
            len(raw.content) != document.body_bytes
            or DocumentPublicationPreview.model_validate(decode_json(raw.content, max_bytes=8192))
            != document.preview
        ):
            raise InvalidMutation("Preview raw HTTP bytes no longer match the actual receipt")
        await self._bytes(
            request,
            document.target,
            assembly_bytes(
                TaskPublicationPreviewTarget(intent=sent.intent).model_dump(mode="json")
            ),
        )
        await self._bytes(
            request,
            document.parameters,
            assembly_bytes(sent.intent.parameters.model_dump(mode="json")),
        )
        await self._facts(request, document)
        return document.reference(evidence_id)

    async def require(
        self,
        request: TaskAgentApprovalOpenRequest,
        step_key: str,
        capability: AssetVersionContract,
        parameters: FrozenContract,
        subject: AuthorizationSubject,
    ) -> TaskAgentApprovalPreviewReference:
        reference, _ = await self.read(request, step_key, capability, parameters, subject)
        return reference

    async def read(
        self,
        request: TaskAgentApprovalOpenRequest,
        step_key: str,
        capability: AssetVersionContract,
        parameters: FrozenContract,
        subject: AuthorizationSubject,
    ) -> tuple[TaskAgentApprovalPreviewReference, TaskPublicationPreviewEvidence]:
        if type(parameters) is not DocumentPublicationInput:
            raise InvalidMutation("Approval requires exact publication parameters")
        requirement = TaskAgentPreviewRequirement(
            step_key=step_key,
            capability=capability,
            binding_id=self.store.checks.tool_binding.binding_id,
            input_schema_checksum=self.store.checks.tool_binding.input_schema_checksum,
        )
        lookup = TaskPublicationPreviewRequest(opening=request, requirement=requirement)
        async with self.sessions() as session:
            _, tool = await self.store._rows(session, lookup)
            if tool is None:
                raise InvalidMutation("Write approval requires its real governed preview producer")
            original = TaskPublicationPreviewRequest.model_validate(tool.snapshot)
            if (
                original.opening.decision != request.decision
                or original.opening.plan_checksum != request.plan_checksum
                or original.requirement != requirement
            ):
                raise InvalidMutation("Preview originated from another exact plan or input")
            operation, sent = await self.store.recorded(session, original)
            document = TaskPublicationPreviewEvidence.model_validate(
                (operation.external_receipt or {}).get("capture")
            )
            _, intent = await self.store.checks.resources(
                session, request, step_key, capability, parameters, subject
            )
            if intent != sent.intent or datetime.now(UTC) >= document.preview.expires_at:
                raise InvalidMutation("Preview source, parameters, target or validity changed")
        reference = await self._verified(original, document)
        scope = ResourceScope(
            intent.scope.tenant_id, intent.scope.organization_id, intent.scope.workspace_id
        )
        targets = [
            (
                AuthorizationRequest(
                    Action.EVIDENCE_READ.value, "evidence", reference.evidence_id, scope
                ),
                ResourceAttributes(status="verified"),
            )
        ]
        for pin in (document.raw, document.target, document.parameters):
            for action in (Action.ARTIFACT_READ, Action.ARTIFACT_DOWNLOAD):
                targets.append(
                    (
                        AuthorizationRequest(action.value, "artifact", pin.artifact_id, scope),
                        ResourceAttributes(status="active"),
                    )
                )
        await require_current_actions(self.authorization, subject, tuple(targets))
        # Recheck current target/source after potentially slow object-storage reads.
        async with self.sessions() as session:
            _, latest = await self.store.checks.resources(
                session, request, step_key, capability, parameters, subject
            )
            if latest != sent.intent or datetime.now(UTC) >= document.preview.expires_at:
                raise InvalidMutation("Preview authority changed while reading its Evidence")
        await self._facts(original, document)
        await require_current_actions(self.authorization, subject, tuple(targets))
        return reference, document
