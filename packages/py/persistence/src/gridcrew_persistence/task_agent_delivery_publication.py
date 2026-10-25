"""Publish actual final content atomically; never advance Task lifecycle or run a capability."""

import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import UUID, uuid5

from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.authorization_capture import capture_authorizations
from gridcrew_application.task_delivery import (
    TaskAgentDeliveryAssembler,
    task_delivery_operation_id,
    task_delivery_request_hash,
)
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts import InspectTaskArtifactResult
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest
from gridcrew_contracts.task_delivery import (
    TASK_DELIVERY_KIND,
    TASK_DELIVERY_SOURCE,
    TaskAgentDeliveryEvidence,
)
from gridcrew_contracts.task_delivery_authorizations import TaskDeliveryAuthorizationEnvelope
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_publication import SqlCapabilityResultPublication
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import (
    ActivityOperation,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
    Task,
    TaskDeliverable,
    TaskInputArtifact,
)
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_persistence.task_delivery_authorizations import (
    SqlTaskDeliveryAuthorizations,
    task_delivery_capture_envelope,
)


async def lock_delivery_operation(session: AsyncSession, operation_id: UUID) -> None:
    """Also fences compensation before publication has created any operation row."""
    key = int.from_bytes(hashlib.sha256(operation_id.bytes).digest()[:8], signed=True)
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": key})


class SqlTaskAgentDeliveryPublisher(SqlCapabilityResultPublication):
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        reader: SqlTaskAgentDeliveryReader,
        outputs: SqlTaskCapabilityOutputs,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
        *,
        authorizations: SqlTaskDeliveryAuthorizations | None = None,
    ) -> None:
        if outputs._delivery is not reader:
            raise ValueError("Task publication must use the same complete native delivery reader")
        super().__init__(
            sessions,
            authorization,
            collector,
            artifacts,
            publication_key="task-agent-delivery",
            output_title="M3 Task delivery",
            output_filename="task-delivery.json",
        )
        self._reader, self._assembler = reader, TaskAgentDeliveryAssembler(outputs)
        self._outputs, self._authorizations = outputs, authorizations

    async def _collector_context(
        self,
        session: AsyncSession,
        request: FileToolRequest | TaskAgentDeliveryRequest,
        result_id: UUID,
        artifact_id: UUID | None = None,
        *,
        extra_artifact_ids: tuple[UUID, ...] = (),
    ) -> tuple[ActorContext, Task]:
        if not isinstance(request, TaskAgentDeliveryRequest):
            raise InvalidMutation("Delivery collector requires a delivery request")
        c = request.decision.inputs.context
        await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        actor, task = await super()._collector_context(
            session, request, result_id, artifact_id, extra_artifact_ids=extra_artifact_ids
        )
        subject = self._collector
        if (actor.tenant_id, actor.principal_id, actor.actor_type, actor.authentication_method) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise InvalidMutation("Delivery collector authority differs from its actual identity")
        return actor, task

    async def _primary(
        self, session: AsyncSession, request: TaskAgentDeliveryRequest
    ) -> tuple[PayloadReference, int]:
        c = request.decision.inputs.context
        primary = await session.scalar(
            select(TaskInputArtifact)
            .where(
                TaskInputArtifact.tenant_id == c.scope.tenant_id,
                TaskInputArtifact.task_id == c.owner_id,
                TaskInputArtifact.input_role == "primary",
            )
            .execution_options(populate_existing=True)
        )
        if primary is None:
            raise InvalidMutation("Task delivery requires its actual primary input")
        version = await session.scalar(
            select(ArtifactVersion)
            .where(
                ArtifactVersion.tenant_id == c.scope.tenant_id,
                ArtifactVersion.artifact_id == primary.artifact_id,
                ArtifactVersion.version == primary.artifact_version,
                ArtifactVersion.scan_status.in_(("not_scanned", "clean")),
                ArtifactVersion.storage_status == "available",
            )
            .execution_options(populate_existing=True)
        )
        if version is None or version.size_bytes < 1:
            raise InvalidMutation("Task delivery primary version is unavailable")
        pin = PayloadReference(
            artifact_id=primary.artifact_id,
            artifact_version=primary.artifact_version,
            checksum=version.checksum,
        )
        # Task preparation always fixes goal_input first, followed by source inputs.
        # Authorization of another source cannot change the meaning of the primary receipt.
        if pin != request.decision.inputs.input_references[0]:
            raise InvalidMutation("Task primary input differs from the actual original cognition")
        return pin, version.size_bytes

    async def _operation(
        self,
        session: AsyncSession,
        request: TaskAgentDeliveryRequest,
        binding: ModelExecutionBinding,
    ) -> ActivityOperation | None:
        c = request.decision.inputs.context
        identity = task_delivery_operation_id(c.scope.tenant_id, c.owner_id)
        previous = await session.scalar(
            select(ActivityOperation)
            .where(
                ActivityOperation.tenant_id == c.scope.tenant_id,
                ActivityOperation.operation_id == identity,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if previous is not None and (
            (
                previous.task_id,
                previous.operation_type,
                previous.target_type,
                previous.target_id,
                previous.request_hash,
            )
            != (
                c.owner_id,
                "agent_delivery",
                "task",
                c.owner_id,
                task_delivery_request_hash(c.scope.tenant_id, c.owner_id, binding.workflow_id),
            )
            or previous.state != "applied"
        ):
            raise IdempotencyConflict("Task delivery operation is different, fenced or unresolved")
        return previous

    async def deliver(self, request: TaskAgentDeliveryRequest) -> InspectTaskArtifactResult:
        try:
            request = TaskAgentDeliveryRequest.model_validate_json(
                request.model_dump_json(), strict=True
            )
        except ValidationError:
            raise InvalidMutation("Task delivery requires a complete original request") from None
        _, _, binding = await self._reader.read_execution(request)
        material = await self._assembler.prepare(request)
        c = request.decision.inputs.context
        operation_id = task_delivery_operation_id(c.scope.tenant_id, c.owner_id)
        evidence_id, link_id = uuid5(operation_id, "evidence"), uuid5(operation_id, "link")
        async with self._sessions() as session:
            _, task = await self._collector_context(session, request, operation_id)
            primary = await self._primary(session, request)
            prior = await self._operation(session, request, binding)
            if prior is None and self._authorizations is None:
                raise InvalidMutation(
                    "New Task delivery requires its original authorization writer"
                )
        if (
            request.approval is not None
            and request.approval.max_output_bytes is not None
            and len(material.content) > request.approval.max_output_bytes
        ):
            raise InvalidMutation("Task delivery exceeds its actual approval condition")
        artifact = await self._artifacts.create_artifact(
            self._collector,
            workspace_id=task.workspace_id,
            business_key="task-agent-delivery-" + operation_id.hex,
            title=self._output_title,
            idempotency_key=f"task-agent-delivery:{operation_id}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield material.content

        upload = await self._artifacts.upload_version(
            self._collector,
            artifact.id,
            filename=self._output_filename,
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=material.checksum,
            idempotency_key=(
                f"task-agent-delivery:{operation_id}:output:{material.document.request_checksum}"
            ),
        )
        if (
            upload.state != "committed"
            or upload.actor_id != self._collector.principal_id
            or upload.artifact_version.artifact_id != artifact.id
        ):
            raise InvalidMutation("Task delivery requires its actual committed M1 upload")
        pin = PayloadReference(
            artifact_id=artifact.id,
            artifact_version=upload.artifact_version.version,
            checksum=material.checksum,
        )
        result = InspectTaskArtifactResult(
            task_id=c.owner_id,
            source_artifact_id=primary[0].artifact_id,
            source_artifact_version=primary[0].artifact_version,
            output_artifact_id=pin.artifact_id,
            output_artifact_version=pin.artifact_version,
            evidence_id=evidence_id,
            source_checksum=primary[0].checksum,
            output_checksum=pin.checksum,
            byte_count=primary[1],
            content_summary={
                "profile": material.document.profile,
                "step_count": len(material.document.results),
                "tool_operations": material.document.tool_operations,
                "manifest_checksum": material.checksum,
            },
            operation_id=operation_id,
        )
        receipt = result.model_dump(mode="json")
        async with self._sessions() as session, session.begin():
            await lock_delivery_operation(session, operation_id)
            await session.scalar(
                select(Task)
                .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            reader = self._reader.with_session(session)
            outputs = self._outputs.with_delivery(reader)
            assembler = TaskAgentDeliveryAssembler(outputs)
            operation = await self._operation(session, request, binding)
            evidence = await session.scalar(
                select(Evidence).where(
                    Evidence.tenant_id == c.scope.tenant_id, Evidence.id == evidence_id
                )
            )
            link = await session.scalar(
                select(ArtifactEvidenceLink).where(
                    ArtifactEvidenceLink.tenant_id == c.scope.tenant_id,
                    ArtifactEvidenceLink.id == link_id,
                )
            )
            delivered = await session.scalar(
                select(TaskDeliverable).where(
                    TaskDeliverable.tenant_id == c.scope.tenant_id,
                    TaskDeliverable.task_id == c.owner_id,
                    TaskDeliverable.relation_type == "agent_result",
                )
            )

            async def current_execution() -> None:
                if (await reader.read_execution(request))[2] != binding:
                    raise InvalidMutation("Task delivery execution source changed during upload")
                if await self._primary(session, request) != primary:
                    raise InvalidMutation("Task delivery primary input changed during upload")
                await self._bytes(pin, material.content, request)
                if await assembler.prepare(request) != material:
                    raise InvalidMutation("Task delivery facts changed during upload")

            async def current() -> tuple[ActorContext, Task]:
                context, task = await self._collector_context(
                    session, request, operation_id, artifact.id
                )
                await current_execution()
                return context, task

            original_reference = None
            now = datetime.now(UTC)
            if evidence is not None:
                try:
                    previous_document = TaskAgentDeliveryEvidence.model_validate_json(
                        json.dumps(evidence.verification_details), strict=True
                    )
                    now = previous_document.delivered_at
                    original_reference = previous_document.original_authorization
                except ValidationError:
                    raise IdempotencyConflict(
                        "Existing Task delivery evidence is invalid"
                    ) from None
            doc = TaskAgentDeliveryEvidence(
                scope=c.scope,
                task_id=c.owner_id,
                operation_id=operation_id,
                binding=binding,
                request_checksum=material.document.request_checksum,
                decision=request.plan.decision,
                source=primary[0],
                source_bytes=primary[1],
                output=pin,
                output_bytes=len(material.content),
                actor_principal_id=c.actor_principal_id,
                collector_principal_id=self._collector.principal_id,
                delivered_at=now,
                approval=request.approval,
            )
            original_doc = doc
            writer, prepared = self._authorizations, None

            async def capture_current() -> tuple[
                TaskDeliveryAuthorizationEnvelope, ActorContext, Task
            ]:
                assert writer is not None
                with capture_authorizations(max_checks=8192) as captured:
                    current_context, current_task = await self._collector_context(
                        session, request, operation_id, artifact.id
                    )
                    sources = await writer.sources(session, request, original_doc, outputs)
                    await current_execution()
                envelope = TaskDeliveryAuthorizationEnvelope.model_validate(
                    dict(
                        iam=task_delivery_capture_envelope(captured),
                        request=request,
                        delivery=original_doc,
                        **sources,
                    )
                )
                return envelope, current_context, current_task

            if operation is None:
                if writer is None:
                    raise InvalidMutation(
                        "New Task delivery requires its original authorization writer"
                    )
                first, context, task = await capture_current()
                prepared = await writer.prepare(first)
                second, context, task = await capture_current()
                if second != first:
                    raise InvalidMutation(
                        "Delivery original IAM or sources changed during private storage"
                    )
                original_reference = await writer.commit(session, prepared)
            else:
                context, task = await current()
                if original_reference is not None:
                    if writer is None:
                        raise InvalidMutation(
                            "Recorded delivery authorization reader is unavailable"
                        )
                    await writer.verify_existing(session, request, original_doc, original_reference)
                    context, task = await current()
            if original_reference is not None:
                doc = doc.model_copy(update={"original_authorization": original_reference})
            body = doc.model_dump(mode="json")
            checksum = payload_checksum(body)
            if operation is not None:
                if (
                    operation.external_receipt != receipt
                    or operation.result_digest != payload_checksum(receipt)
                    or operation.first_run_id != binding.run_id
                    or operation.completed_run_id != binding.run_id
                    or operation.outcome_verified_at != now
                    or evidence is None
                    or link is None
                    or delivered is None
                ):
                    raise IdempotencyConflict("Task delivery cannot adopt missing or changed facts")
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
                    evidence.created_at,
                    evidence.organization_id,
                    evidence.workspace_id,
                    evidence.schema_version,
                    link.artifact_id,
                    link.artifact_version,
                    link.evidence_id,
                    link.relation_type,
                    link.status,
                    link.created_by,
                    link.created_at,
                    delivered.artifact_id,
                    delivered.artifact_version,
                    delivered.created_at,
                ) != (
                    TASK_DELIVERY_KIND,
                    TASK_DELIVERY_SOURCE,
                    str(operation_id),
                    binding.workflow_build_id,
                    checksum,
                    "verified",
                    body,
                    context.principal_id,
                    now,
                    now,
                    task.organization_id,
                    task.workspace_id,
                    1,
                    pin.artifact_id,
                    pin.artifact_version,
                    evidence_id,
                    "supports",
                    "active",
                    context.principal_id,
                    now,
                    pin.artifact_id,
                    pin.artifact_version,
                    now,
                ):
                    raise IdempotencyConflict("Task delivery evidence, link or result differs")
            else:
                if evidence is not None or link is not None or delivered is not None:
                    raise IdempotencyConflict("Task delivery cannot adopt orphan publication facts")
                session.add(
                    ActivityOperation(
                        tenant_id=c.scope.tenant_id,
                        operation_id=operation_id,
                        task_id=c.owner_id,
                        operation_type="agent_delivery",
                        target_type="task",
                        target_id=c.owner_id,
                        request_hash=task_delivery_request_hash(
                            c.scope.tenant_id, c.owner_id, binding.workflow_id
                        ),
                        state="applied",
                        external_receipt=receipt,
                        result_digest=payload_checksum(receipt),
                        first_run_id=binding.run_id,
                        completed_run_id=binding.run_id,
                        attempt_count=1,
                        outcome_verified_at=now,
                    )
                )
                await session.flush()
                session.add(
                    Evidence(
                        id=evidence_id,
                        tenant_id=c.scope.tenant_id,
                        organization_id=task.organization_id,
                        workspace_id=task.workspace_id,
                        source_kind=TASK_DELIVERY_KIND,
                        source=TASK_DELIVERY_SOURCE,
                        request_id=str(operation_id),
                        service_or_model_version=binding.workflow_build_id,
                        data_time=now,
                        checksum=checksum,
                        verification_status="verified",
                        verification_details=body,
                        schema_version=1,
                        actor_id=context.principal_id,
                        correlation_id=context.correlation_id,
                        trace_id=context.trace_id,
                        created_at=now,
                    )
                )
                await session.flush()
                session.add(
                    ArtifactEvidenceLink(
                        id=link_id,
                        tenant_id=c.scope.tenant_id,
                        artifact_id=pin.artifact_id,
                        artifact_version=pin.artifact_version,
                        evidence_id=evidence_id,
                        relation_type="supports",
                        status="active",
                        created_by=context.principal_id,
                        revoked_by=None,
                        revoked_at=None,
                        created_at=now,
                    )
                )
                session.add(
                    TaskDeliverable(
                        tenant_id=c.scope.tenant_id,
                        task_id=c.owner_id,
                        artifact_id=pin.artifact_id,
                        artifact_version=pin.artifact_version,
                        relation_type="agent_result",
                        created_at=now,
                    )
                )
                await append_change(
                    session,
                    context=context,
                    metadata=MutationMetadata(
                        action="task:agent_delivery_recorded",
                        idempotency_key=f"task-agent-delivery:{operation_id}",
                        request_digest=checksum,
                        policy_versions=context.policy_versions,
                    ),
                    object_type="task",
                    object_id=c.owner_id,
                    object_version=task.version,
                    result={
                        "operation_id": str(operation_id),
                        "evidence_id": str(evidence_id),
                        "output_artifact_id": str(pin.artifact_id),
                        "output_artifact_version": pin.artifact_version,
                        "output_checksum": pin.checksum,
                    },
                    before=None,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                )
                await session.flush()
            if prepared is not None:
                assert writer is not None
                await writer.collector_context(session, request, original_doc)
                final, _, _ = await capture_current()
                if final != prepared.envelope:
                    raise InvalidMutation(
                        "Delivery source or IAM changed during atomic fact writes"
                    )
                deadline = (
                    request.approval.deadline
                    if request.approval
                    else request.decision.inputs.deadline
                )
                if datetime.now(UTC) >= deadline:
                    raise InvalidMutation("Delivery expired before atomic acceptance")
        return result
