"""Publish real file observations using M1 Artifacts and atomic result/Evidence facts.

No public raw-result endpoint, implicit role grant, lifecycle update or provider call.
An interrupted publication may leave an ordinary uploaded Artifact, never a fake result.
"""

import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid5

from gridcrew_application import (
    ActorContext,
    ArtifactService,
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
from gridcrew_application.policy import Action
from gridcrew_application.task_file_tools import FileToolObservation, FileToolRequest
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.capability_results import (
    CAPABILITY_RESULT_KIND,
    CAPABILITY_RESULT_SOURCE,
    CapabilityResultDocument,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.platform_skills import FileInspectionOutput
from gridcrew_contracts.task_agent import TaskAgentReceipt
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.file_tool_dispatches import SqlFileToolDispatches, _identity, _request
from gridcrew_persistence.models import ArtifactEvidenceLink, Evidence, Task
from gridcrew_persistence.selected_permissions import require_current_actions


class SqlFileToolResults:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        dispatches: SqlFileToolDispatches,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
        outputs: SqlTaskCapabilityOutputs,
    ) -> None:
        if (
            collector.actor_type != ActorType.SERVICE
            or collector.authentication_method != AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("File results require a trusted service collector")
        self._sessions, self._dispatches, self._authorization = sessions, dispatches, authorization
        self._collector, self._artifacts, self._outputs = collector, artifacts, outputs

    async def _collector_context(
        self,
        session: AsyncSession,
        request: FileToolRequest,
        result_id: UUID,
        artifact_id: UUID | None = None,
    ) -> tuple[ActorContext, Task]:
        parent, _, _ = _identity(request)
        c = parent.decision.inputs.context
        subject = self._collector
        if subject.tenant_id != c.scope.tenant_id or subject.principal_id == c.actor_principal_id:
            raise AuthorizationDenied("File capture needs an independent same-tenant collector")
        task = await session.scalar(
            select(Task).where(Task.tenant_id == subject.tenant_id, Task.id == c.owner_id)
        )
        if task is None or (task.organization_id, task.workspace_id, task.employee_release_id) != (
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise InvalidMutation("File capture Task differs from its original scope or Release")
        scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        targets = [
            (
                AuthorizationRequest(
                    Action.EXECUTION_READ.value, "workflow_execution", task.id, scope
                ),
                ResourceAttributes(task.owner_principal_id),
            )
        ]
        # Concrete output ID is checked after idempotent creation; no inferred actor bypass.
        for action in (
            Action.ARTIFACT_CREATE,
            Action.ARTIFACT_CREATE_VERSION,
            Action.ARTIFACT_READ,
            Action.ARTIFACT_DOWNLOAD,
            Action.ARTIFACT_EVIDENCE_LINK,
        ):
            targets.append(
                (
                    AuthorizationRequest(
                        action.value,
                        "artifact",
                        None if action is Action.ARTIFACT_CREATE else artifact_id,
                        scope,
                    ),
                    ResourceAttributes()
                    if action is Action.ARTIFACT_CREATE
                    else ResourceAttributes(status="active"),
                )
            )
        for action in (Action.EVIDENCE_CREATE, Action.EVIDENCE_READ):
            targets.append(
                (
                    AuthorizationRequest(
                        action.value,
                        "evidence",
                        None if action is Action.EVIDENCE_CREATE else uuid5(result_id, "evidence"),
                        scope,
                    ),
                    ResourceAttributes(status="active"),
                )
            )
        context = await require_current_actions(self._authorization, subject, tuple(targets))
        return context, task

    async def _bytes(self, pin: PayloadReference, raw: bytes, request: FileToolRequest) -> None:
        parent, _, _ = _identity(request)
        c = parent.decision.inputs.context
        artifact = await self._artifacts.get_artifact(self._collector, pin.artifact_id)
        if (
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
            artifact.status,
        ) != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id, "active"):
            raise InvalidMutation("File result Artifact is outside its active Task scope")
        versions = await self._artifacts.list_versions(self._collector, pin.artifact_id)
        version = next((v for v in versions if v.version == pin.artifact_version), None)
        if version is None or (
            version.checksum,
            version.size_bytes,
            version.media_type,
            version.scan_status,
            version.storage_status,
            version.created_by,
        ) != (
            pin.checksum,
            len(raw),
            "application/json",
            "clean",
            "available",
            self._collector.principal_id,
        ):
            raise InvalidMutation("File result output version differs from its actual observation")
        download = await self._artifacts.download_bounded(
            self._collector, pin.artifact_id, pin.artifact_version, max_bytes=len(raw)
        )
        if (download.checksum, download.media_type, download.size_bytes, download.content) != (
            pin.checksum,
            "application/json",
            len(raw),
            raw,
        ) or hashlib.sha256(download.content).hexdigest() != pin.checksum:
            raise InvalidMutation("File result output bytes differ from its actual observation")

    async def capture(self, observation: FileToolObservation) -> TaskAgentReceipt:
        request = _request(observation.dispatch.request)
        async with self._sessions() as session:
            document = await self._dispatches.recorded(session, observation.dispatch)
            result_id = uuid5(document.attempt_id, "result")
            _, original_task = await self._collector_context(session, request, result_id)
        output = FileInspectionOutput.model_validate(observation.output.model_dump())
        parameters = document.parameters
        observed_at = observation.observed_at
        if (
            not isinstance(observed_at, datetime)
            or observed_at.tzinfo is None
            or observed_at < document.dispatched_at
            or observed_at > datetime.now(UTC) + timedelta(seconds=1)
            or (output.artifact, output.media_type, output.size_bytes, output.json_valid)
            != (
                parameters.artifact,
                parameters.expected_media_type,
                parameters.expected_size_bytes,
                True if parameters.expected_media_type == "application/json" else None,
            )
            or not output.line_count <= output.character_count <= output.size_bytes
        ):
            raise InvalidMutation("File observation differs from its exact dispatched input")
        raw = assembly_bytes(output.model_dump(mode="json"))
        if not 0 < len(raw) <= 131072:
            raise InvalidMutation("File result output exceeds its bounded contract")
        sha = hashlib.sha256(raw).hexdigest()
        artifact = await self._artifacts.create_artifact(
            self._collector,
            workspace_id=original_task.workspace_id,
            business_key="cap-result-" + result_id.hex,
            title="M3 file Tool output",
            idempotency_key=f"file-result:{result_id}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield raw

        upload = await self._artifacts.upload_version(
            self._collector,
            artifact.id,
            filename="file-result.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=sha,
            idempotency_key=f"file-result:{result_id}:output",
        )
        if (
            upload.state != "committed"
            or upload.actor_id != self._collector.principal_id
            or upload.artifact_version.artifact_id != artifact.id
        ):
            raise InvalidMutation("File result requires its actual committed M1 upload")
        pin = PayloadReference(
            artifact_id=artifact.id, artifact_version=upload.artifact_version.version, checksum=sha
        )
        await self._bytes(pin, raw, request)
        doc = CapabilityResultDocument(
            kind="tool_call",
            registration_id=document.registration_id,
            attempt_id=document.attempt_id,
            task_id=document.task_id,
            capability=document.capability,
            request_checksum=document.request_checksum,
            parameter_checksum=document.parameter_checksum,
            implementation_digest=document.implementation_digest,
            output_schema_checksum=document.output_schema_checksum,
            output=pin,
            native_attempt=document.native_attempt,
            actor_principal_id=document.actor_principal_id,
            collector_principal_id=self._collector.principal_id,
            recorded_at=observed_at,
            tool_operations=1,
        )
        body = doc.model_dump(mode="json")
        checksum = payload_checksum(body)
        evidence_id, link_id = uuid5(result_id, "evidence"), uuid5(result_id, "link")
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"file-result:{self._collector.tenant_id}:{result_id}"},
            )
            if await self._dispatches.recorded(session, observation.dispatch) != document:
                raise IdempotencyConflict("File dispatch changed during result publication")
            previous = await session.scalar(
                select(ToolCallResult).where(
                    ToolCallResult.tenant_id == self._collector.tenant_id,
                    ToolCallResult.id == result_id,
                )
            )
            evidence = await session.scalar(
                select(Evidence).where(
                    Evidence.tenant_id == self._collector.tenant_id, Evidence.id == evidence_id
                )
            )
            link = await session.scalar(
                select(ArtifactEvidenceLink).where(
                    ArtifactEvidenceLink.tenant_id == self._collector.tenant_id,
                    ArtifactEvidenceLink.id == link_id,
                )
            )
            await self._bytes(pin, raw, request)
            context, task = await self._collector_context(session, request, result_id, artifact.id)
            if previous is not None:
                if (
                    (
                        previous.registration_id,
                        previous.attempt_id,
                        previous.task_id,
                        previous.output_artifact_id,
                        previous.output_artifact_version,
                        previous.output_checksum,
                        previous.evidence_id,
                        previous.link_id,
                        previous.body,
                        previous.checksum,
                        previous.created_by,
                        previous.created_at,
                    )
                    != (
                        doc.registration_id,
                        doc.attempt_id,
                        doc.task_id,
                        pin.artifact_id,
                        pin.artifact_version,
                        pin.checksum,
                        evidence_id,
                        link_id,
                        body,
                        checksum,
                        context.principal_id,
                        doc.recorded_at,
                    )
                    or evidence is None
                    or link is None
                ):
                    raise IdempotencyConflict("File result identity has different previous facts")
                if (
                    evidence.source_kind,
                    evidence.source,
                    evidence.request_id,
                    evidence.service_or_model_version,
                    evidence.checksum,
                    evidence.verification_status,
                    evidence.verification_details,
                    evidence.actor_id,
                    evidence.data_time,
                    evidence.organization_id,
                    evidence.workspace_id,
                    evidence.schema_version,
                    link.artifact_id,
                    link.artifact_version,
                    link.evidence_id,
                    link.status,
                    link.created_by,
                ) != (
                    CAPABILITY_RESULT_KIND,
                    CAPABILITY_RESULT_SOURCE,
                    str(result_id),
                    doc.implementation_digest,
                    checksum,
                    "verified",
                    body,
                    context.principal_id,
                    doc.recorded_at,
                    task.organization_id,
                    task.workspace_id,
                    1,
                    pin.artifact_id,
                    pin.artifact_version,
                    evidence_id,
                    "active",
                    context.principal_id,
                ):
                    raise IdempotencyConflict("File result Evidence or active association differs")
            else:
                if evidence is not None or link is not None:
                    raise IdempotencyConflict(
                        "File result cannot adopt orphan or manually supplied evidence"
                    )
                session.add(
                    Evidence(
                        id=evidence_id,
                        tenant_id=task.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        source_kind=CAPABILITY_RESULT_KIND,
                        source=CAPABILITY_RESULT_SOURCE,
                        request_id=str(result_id),
                        service_or_model_version=doc.implementation_digest,
                        data_time=doc.recorded_at,
                        checksum=checksum,
                        verification_status="verified",
                        verification_details=body,
                        schema_version=1,
                        actor_id=context.principal_id,
                        correlation_id=context.correlation_id,
                        trace_id=context.trace_id,
                        created_at=doc.recorded_at,
                    )
                )
                await session.flush()
                session.add(
                    ArtifactEvidenceLink(
                        id=link_id,
                        tenant_id=task.tenant_id,
                        artifact_id=pin.artifact_id,
                        artifact_version=pin.artifact_version,
                        evidence_id=evidence_id,
                        relation_type="supports",
                        status="active",
                        created_by=context.principal_id,
                        revoked_by=None,
                        revoked_at=None,
                        created_at=doc.recorded_at,
                    )
                )
                await session.flush()
                session.add(
                    ToolCallResult(
                        id=result_id,
                        tenant_id=task.tenant_id,
                        registration_id=doc.registration_id,
                        attempt_id=doc.attempt_id,
                        task_id=task.id,
                        output_artifact_id=pin.artifact_id,
                        output_artifact_version=pin.artifact_version,
                        output_checksum=pin.checksum,
                        evidence_id=evidence_id,
                        link_id=link_id,
                        body=body,
                        checksum=checksum,
                        created_by=context.principal_id,
                        created_at=doc.recorded_at,
                    )
                )
                await session.flush()
                await append_change(
                    session,
                    context=context,
                    metadata=MutationMetadata(
                        action="tool_call:result_recorded",
                        idempotency_key=f"file-result:{result_id}",
                        request_digest=checksum,
                        policy_versions=context.policy_versions,
                    ),
                    object_type="evidence",
                    object_id=evidence_id,
                    object_version=1,
                    result={
                        "id": str(evidence_id),
                        "result_id": str(result_id),
                        "tool_call_id": str(doc.registration_id),
                    },
                    before=None,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                )
        parent, _, _ = _identity(request)
        return TaskAgentReceipt(
            execution_id=result_id,
            step_key=parent.step.step_key,
            capability=doc.capability,
            output=pin,
            evidence_id=evidence_id,
            evidence_checksum=checksum,
            tool_operations=1,
        )

    async def reuse(self, request: FileToolRequest) -> TaskAgentReceipt | None:
        request = _request(request)
        await self._dispatches._check(request)
        parent, operation_id, _ = _identity(request)
        c = parent.decision.inputs.context
        async with self._sessions() as session:
            previous = await session.scalar(
                select(ToolCallResult)
                .where(
                    ToolCallResult.tenant_id == c.scope.tenant_id,
                    ToolCallResult.registration_id == uuid5(operation_id, "registration"),
                    ToolCallResult.task_id == c.owner_id,
                )
                .order_by(ToolCallResult.created_at, ToolCallResult.id)
                .limit(1)
            )
        if previous is None:
            return None
        doc = CapabilityResultDocument.model_validate(previous.body)
        receipt = TaskAgentReceipt(
            execution_id=previous.id,
            step_key=parent.step.step_key,
            capability=doc.capability,
            output=doc.output,
            evidence_id=previous.evidence_id,
            evidence_checksum=previous.checksum,
            tool_operations=1,
        )
        await self._outputs.read_result(request, receipt)
        return receipt
