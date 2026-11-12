"""Shared controlled Artifact/result publication, never a public raw-result API."""

import hashlib
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal, cast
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
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_application.policy import Action
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.assembly import AssetVersionContract, FrozenContract, PayloadReference
from gridcrew_contracts.capability_results import (
    CAPABILITY_RESULT_KIND,
    CAPABILITY_RESULT_SOURCE,
    CapabilityResultDocument,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.gateways import GatewayExecutionContext
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    TaskAgentStepRequest,
    task_step_request_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import ArtifactEvidenceLink, Evidence, Task
from gridcrew_persistence.selected_permissions import require_current_actions


def _parent(request: FileToolRequest) -> TaskAgentStepRequest:
    return request.parent if isinstance(request, TaskAgentNestedToolRequest) else request


def _context(request: FileToolRequest | TaskAgentDeliveryRequest) -> GatewayExecutionContext:
    return (
        request.decision.inputs.context
        if isinstance(request, TaskAgentDeliveryRequest)
        else _parent(request).decision.inputs.context
    )


@dataclass(frozen=True, slots=True)
class CapabilityResultOrigin:
    """Private verified producer state. A verifier must rederive it in the final transaction."""

    kind: Literal["skill_run", "tool_call"]
    registration_id: UUID
    attempt_id: UUID
    task_id: UUID
    capability: AssetVersionContract
    request_checksum: str
    parameter_checksum: str
    implementation_digest: str
    output_schema_checksum: str
    native_attempt: TaskAgentNativeAttempt
    actor_principal_id: UUID
    recorded_at: datetime
    output: FrozenContract
    tool_operations: int = 1
    child_result_ids: tuple[UUID, ...] = ()

    def document(self, output: PayloadReference, collector: UUID) -> CapabilityResultDocument:
        return CapabilityResultDocument(
            kind=self.kind,
            registration_id=self.registration_id,
            attempt_id=self.attempt_id,
            task_id=self.task_id,
            capability=self.capability,
            request_checksum=self.request_checksum,
            parameter_checksum=self.parameter_checksum,
            implementation_digest=self.implementation_digest,
            output_schema_checksum=self.output_schema_checksum,
            output=output,
            native_attempt=self.native_attempt,
            actor_principal_id=self.actor_principal_id,
            collector_principal_id=collector,
            recorded_at=self.recorded_at,
            tool_operations=self.tool_operations,
            child_result_ids=self.child_result_ids,
        )


class SqlCapabilityResultPublication:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
        *,
        publication_key: str,
        output_title: str,
        output_filename: str,
    ) -> None:
        if (
            collector.actor_type != ActorType.SERVICE
            or collector.authentication_method != AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("Capability results require a trusted service collector")
        self._sessions, self._authorization, self._collector, self._artifacts = (
            sessions,
            authorization,
            collector,
            artifacts,
        )
        self._publication_key, self._output_title, self._output_filename = (
            publication_key,
            output_title,
            output_filename,
        )

    async def _collector_context(
        self,
        session: AsyncSession,
        request: FileToolRequest | TaskAgentDeliveryRequest,
        result_id: UUID,
        artifact_id: UUID | None = None,
        *,
        extra_artifact_ids: tuple[UUID, ...] = (),
    ) -> tuple[ActorContext, Task]:
        c = _context(request)
        subject = self._collector
        if subject.tenant_id != c.scope.tenant_id or subject.principal_id == c.actor_principal_id:
            raise AuthorizationDenied(
                "Capability capture needs an independent same-tenant collector"
            )
        task = await session.scalar(
            select(Task).where(Task.tenant_id == subject.tenant_id, Task.id == c.owner_id)
        )
        if task is None or (task.organization_id, task.workspace_id, task.employee_release_id) != (
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ):
            raise InvalidMutation(
                "Capability capture Task differs from its original scope or Release"
            )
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
        for actual_id in (artifact_id, *extra_artifact_ids):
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
                            None if action is Action.ARTIFACT_CREATE else actual_id,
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

    async def _bytes(
        self, pin: PayloadReference, raw: bytes, request: FileToolRequest | TaskAgentDeliveryRequest
    ) -> None:
        c = _context(request)
        artifact = await self._artifacts.get_artifact(self._collector, pin.artifact_id)
        if (
            artifact.tenant_id,
            artifact.organization_id,
            artifact.workspace_id,
            artifact.status,
        ) != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id, "active"):
            raise InvalidMutation("Capability result Artifact is outside its active Task scope")
        versions = await self._artifacts.list_versions(self._collector, pin.artifact_id)
        version = next((v for v in versions if v.version == pin.artifact_version), None)
        if (
            version is None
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
                len(raw),
                "application/json",
                "available",
                self._collector.principal_id,
            )
        ):
            raise InvalidMutation(
                "Capability result output version differs from its actual observation"
            )
        download = await self._artifacts.download_bounded(
            self._collector, pin.artifact_id, pin.artifact_version, max_bytes=len(raw)
        )
        if (download.checksum, download.media_type, download.size_bytes, download.content) != (
            pin.checksum,
            "application/json",
            len(raw),
            raw,
        ) or hashlib.sha256(download.content).hexdigest() != pin.checksum:
            raise InvalidMutation(
                "Capability result output bytes differ from its actual observation"
            )

    async def _publish(
        self,
        request: FileToolRequest,
        verify: Callable[[AsyncSession], Awaitable[CapabilityResultOrigin]],
        *,
        extra_artifact_ids: tuple[UUID, ...] = (),
        finalize: Callable[
            [AsyncSession, CapabilityResultDocument, SkillRunResult | ToolCallResult | None],
            Awaitable[None],
        ]
        | None = None,
    ) -> TaskAgentReceipt:
        async with self._sessions() as session:
            origin = await verify(session)
            parent = _parent(request)
            c = parent.decision.inputs.context
            if isinstance(request, TaskAgentNestedToolRequest):
                ref, operation, digest = (
                    request.tool,
                    nested_tool_operation_id(request),
                    nested_tool_request_hash(request),
                )
            else:
                ref, operation, digest = (
                    parent.step.capability,
                    capability_operation_id(parent),
                    capability_request_hash(parent),
                )
            if (
                origin.registration_id,
                origin.task_id,
                origin.capability,
                origin.request_checksum,
                origin.actor_principal_id,
                origin.native_attempt.request_checksum,
            ) != (
                uuid5(operation, "registration"),
                c.owner_id,
                ref,
                digest,
                c.actor_principal_id,
                task_step_request_checksum(parent),
            ) or origin.kind != ("skill_run" if ref.kind == "skill" else "tool_call"):
                raise InvalidMutation(
                    "Capability publication source differs from its exact original request"
                )
            if origin.attempt_id != uuid5(
                origin.registration_id,
                payload_checksum(origin.native_attempt.model_dump(mode="json")),
            ):
                raise InvalidMutation(
                    "Capability publication attempt is not its actual native fact"
                )
            if origin.recorded_at.tzinfo is None or origin.recorded_at > datetime.now(
                UTC
            ) + timedelta(seconds=1):
                raise InvalidMutation("Capability publication time is invalid")
            result_id = uuid5(origin.attempt_id, "result")
            _, original_task = await self._collector_context(session, request, result_id)
        model = SkillRunResult if origin.kind == "skill_run" else ToolCallResult
        raw = assembly_bytes(origin.output.model_dump(mode="json"))
        if not 0 < len(raw) <= 131072:
            raise InvalidMutation("Capability result output exceeds its bounded contract")
        if (
            parent.approval is not None
            and parent.approval.max_output_bytes is not None
            and len(raw) > parent.approval.max_output_bytes
        ):
            raise InvalidMutation("Capability output exceeds its actual approval condition")
        sha = hashlib.sha256(raw).hexdigest()
        artifact = await self._artifacts.create_artifact(
            self._collector,
            workspace_id=original_task.workspace_id,
            business_key="cap-result-" + result_id.hex,
            title=self._output_title,
            idempotency_key=f"{self._publication_key}:{result_id}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield raw

        upload = await self._artifacts.upload_version(
            self._collector,
            artifact.id,
            filename=self._output_filename,
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=sha,
            idempotency_key=f"{self._publication_key}:{result_id}:output",
        )
        if (
            upload.state != "committed"
            or upload.actor_id != self._collector.principal_id
            or upload.artifact_version.artifact_id != artifact.id
        ):
            raise InvalidMutation("Capability result requires its actual committed M1 upload")
        pin = PayloadReference(
            artifact_id=artifact.id, artifact_version=upload.artifact_version.version, checksum=sha
        )
        await self._bytes(pin, raw, request)
        doc = origin.document(pin, self._collector.principal_id)
        body = doc.model_dump(mode="json")
        checksum = payload_checksum(body)
        evidence_id, link_id = uuid5(result_id, "evidence"), uuid5(result_id, "link")
        async with self._sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
                {"key": f"{self._publication_key}:{self._collector.tenant_id}:{result_id}"},
            )
            if await verify(session) != origin:
                raise IdempotencyConflict("Capability source changed during result publication")
            previous = cast(
                SkillRunResult | ToolCallResult | None,
                await session.scalar(
                    select(model).where(
                        model.tenant_id == self._collector.tenant_id, model.id == result_id
                    )
                ),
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
            context, task = await self._collector_context(
                session, request, result_id, artifact.id, extra_artifact_ids=extra_artifact_ids
            )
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
                    raise IdempotencyConflict(
                        "Capability result identity has different previous facts"
                    )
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
                    raise IdempotencyConflict(
                        "Capability result Evidence or active association differs"
                    )
            else:
                if evidence is not None or link is not None:
                    raise IdempotencyConflict(
                        "Capability result cannot adopt orphan or manually supplied evidence"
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
                    model(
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
                        action=origin.kind + ":result_recorded",
                        idempotency_key=f"{self._publication_key}:{result_id}",
                        request_digest=checksum,
                        policy_versions=context.policy_versions,
                    ),
                    object_type="evidence",
                    object_id=evidence_id,
                    object_version=1,
                    result={
                        "id": str(evidence_id),
                        "result_id": str(result_id),
                        origin.kind + "_id": str(doc.registration_id),
                    },
                    before=None,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                )
            if finalize is not None:
                await finalize(session, doc, previous)
                final_context, _ = await self._collector_context(
                    session, request, result_id, artifact.id, extra_artifact_ids=extra_artifact_ids
                )
                if final_context != context:
                    raise InvalidMutation(
                        "Collector permission snapshot changed during final publication"
                    )
        parent = _parent(request)
        return TaskAgentReceipt(
            execution_id=result_id,
            step_key=parent.step.step_key,
            capability=doc.capability,
            output=pin,
            evidence_id=evidence_id,
            evidence_checksum=checksum,
            tool_operations=doc.tool_operations,
        )
