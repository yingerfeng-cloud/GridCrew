"""Private original final-acceptance IAM, committed with the original delivery graph."""

import asyncio
import hashlib
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any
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
from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.capability_results import CAPABILITY_RESULT_KIND, CapabilityResultDocument
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.file_tool_authorizations import (
    CapturedFileArtifact,
    CapturedFileArtifactVersion,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.task_agent import TaskAgentDeliveryRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_contracts.task_delivery import (
    TaskAgentDeliveryEvidence,
    TaskDeliveryAuthorizationReference,
)
from gridcrew_contracts.task_delivery_authorizations import (
    TASK_DELIVERY_AUTHORIZATION_KIND,
    CapturedDeliveryArtifactVersion,
    CapturedDeliveryResult,
    TaskDeliveryAuthorizationDocument,
    TaskDeliveryAuthorizationEnvelope,
    TaskDeliveryAuthorizationInputs,
    task_delivery_authorization_bytes,
    task_delivery_authorization_checksum,
    task_delivery_authorization_identity,
    task_delivery_authorization_key,
)
from gridcrew_contracts.task_publication_results import (
    PUBLICATION_RESULT_KIND,
    TaskPublicationResultDocument,
)
from gridcrew_contracts.tool_authorizations import CapturedToolResource
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_result_models import ToolCallResult
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_observation_documents import ModelSourceBlobs
from gridcrew_persistence.model_observations import ObservationBlobs
from gridcrew_persistence.models import EmployeeRelease, Evidence, Principal, Task, Workspace
from gridcrew_persistence.selected_permissions import require_current_actions

KIND = TASK_DELIVERY_AUTHORIZATION_KIND
SOURCE = "gridcrew.task.delivery.authorization.v1"


def task_delivery_capture_envelope(
    capture: AuthorizationCapture,
) -> TaskDeliveryAuthorizationInputs:
    try:
        if capture.unavailable:
            raise ValueError
        result = TaskDeliveryAuthorizationInputs(
            evaluator_checksum=authorization_evaluator_checksum(),
            snapshots=dict(capture.snapshots),
            checks=tuple(capture.checks),
        )
        if len(task_delivery_authorization_bytes(result)) > 4194304:
            raise ValueError
        return result
    except ValueError:
        raise InvalidMutation(
            "Original delivery authorization is unavailable or exceeds its bound"
        ) from None


async def read_task_delivery_authorization_bytes(
    blobs: ModelSourceBlobs,
    key: str,
    checksum: str,
    size: int,
    *,
    before_get: Callable[[], Awaitable[None]] | None = None,
) -> bytes:
    if type(size) is not int or not 1 <= size <= 8388608:
        raise InvalidMutation("Delivery authorization exceeds its private byte bound")
    meta = await asyncio.to_thread(blobs.head, key)
    if (meta.size_bytes, meta.checksum, meta.media_type) != (
        size,
        checksum,
        "application/octet-stream",
    ):
        raise InvalidMutation("Delivery authorization metadata differs")
    if before_get is not None:
        await before_get()
    raw = await asyncio.to_thread(blobs.get_bytes_bounded, key, 8388608)
    if len(raw) != size or hashlib.sha256(raw).hexdigest() != checksum:
        raise InvalidMutation("Delivery authorization private bytes differ")
    return raw


@dataclass(frozen=True, slots=True)
class PreparedTaskDeliveryAuthorization:
    envelope: TaskDeliveryAuthorizationEnvelope
    document: TaskDeliveryAuthorizationDocument


class SqlTaskDeliveryAuthorizations:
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
            raise ValueError("Explicit delivery authorization environment is required")
        if (
            collector.actor_type is not ActorType.SERVICE
            or collector.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
        ):
            raise ValueError("Delivery authorization requires a trusted independent collector")
        self.sessions, self.authorization, self.collector, self.blobs, self.environment = (
            sessions,
            authorization,
            collector,
            blobs,
            environment,
        )

    async def require_unused(self, session: AsyncSession, operation_id: UUID) -> None:
        if (
            await session.get(Evidence, task_delivery_authorization_identity(operation_id))
            is not None
        ):
            raise IdempotencyConflict("Delivery authorization identity has already been used")

    async def collector_context(
        self,
        session: AsyncSession,
        request: TaskAgentDeliveryRequest,
        delivery: TaskAgentDeliveryEvidence,
    ) -> ActorContext:
        c, subject = request.decision.inputs.context, self.collector
        task = await session.scalar(
            select(Task)
            .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
            .execution_options(populate_existing=True)
        )
        if (
            task is None
            or subject.tenant_id != c.scope.tenant_id
            or subject.principal_id == c.actor_principal_id
            or (task.organization_id, task.workspace_id, task.employee_release_id)
            != (c.scope.organization_id, c.scope.workspace_id, c.release.object_id)
            or delivery.collector_principal_id != subject.principal_id
        ):
            raise AuthorizationDenied(
                "Delivery collector requires the original independent Task scope"
            )
        scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        actor = await require_current_actions(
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
                    AuthorizationRequest(
                        "evidence:read",
                        "evidence",
                        task_delivery_authorization_identity(delivery.operation_id),
                        scope,
                    ),
                    ResourceAttributes(status="active"),
                ),
            ),
        )
        if (actor.tenant_id, actor.principal_id, actor.actor_type, actor.authentication_method) != (
            subject.tenant_id,
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
        ):
            raise AuthorizationDenied("Delivery collector authority has another identity")
        return actor

    async def sources(
        self,
        session: AsyncSession,
        request: TaskAgentDeliveryRequest,
        delivery: TaskAgentDeliveryEvidence,
        outputs: SqlTaskCapabilityOutputs,
    ) -> dict[str, Any]:
        """Derive fixed source sets from the original request and result closure."""
        c = request.decision.inputs.context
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
            raise InvalidMutation("Delivery sources differ from the original active Task/Release")
        body = AssembledReleaseSnapshot.model_validate(release.snapshot)
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        if (
            payload_checksum(manifest.model_dump(mode="json")) != task.input_digest
            or manifest.execution_principal_id != c.actor_principal_id
        ):
            raise InvalidMutation("Delivery requires its original immutable input and executor")
        principal = await session.scalar(
            select(Principal)
            .where(Principal.id == c.actor_principal_id)
            .execution_options(populate_existing=True)
        )
        if (
            principal is None
            or principal.status != "active"
            or principal.actor_type not in {"service", "digital_employee"}
        ):
            raise AuthorizationDenied("Delivery executor is unavailable")
        subject = AuthorizationSubject(
            c.actor_principal_id,
            ActorType(principal.actor_type),
            AuthenticationMethod.TRUSTED_SYSTEM,
            c.scope.tenant_id,
            "internal:delivery-authorization",
            str(c.correlation_id),
            c.correlation_id.hex,
        )
        pin = body.content.data_scope_policy
        if pin is None:
            raise InvalidMutation("Delivery requires its original data scope policy")
        owner = await outputs._policies.get_object(
            subject, AssetKind.DATA_SCOPE_POLICY, pin.object_id
        )
        policy = await outputs._policies.get_version(
            subject, AssetKind.DATA_SCOPE_POLICY, pin.object_id, pin.version
        )
        if (
            policy.checksum != pin.checksum
            or policy.snapshot.scope != pin.scope
            or owner.status != "active"
        ):
            raise InvalidMutation("Delivery data scope source changed")

        results: dict[UUID, CapturedDeliveryResult] = {}
        pins: dict[tuple[UUID, int], PayloadReference] = {}

        def add_pin(value: PayloadReference) -> None:
            key = value.artifact_id, value.artifact_version
            if key in pins and pins[key] != value:
                raise InvalidMutation("Delivery source version has conflicting checksums")
            pins[key] = value

        for value in (*request.decision.inputs.input_references, delivery.source, delivery.output):
            add_pin(value)

        async def result(
            identity: UUID, evidence_id: UUID, checksum: str, active: frozenset[UUID]
        ) -> None:
            if identity in active or len(results) >= 64:
                raise InvalidMutation("Delivery result source graph is cyclic or too large")
            if identity in results:
                if (results[identity].evidence_id, results[identity].evidence_checksum) != (
                    evidence_id,
                    checksum,
                ):
                    raise InvalidMutation("Delivery result source identity is ambiguous")
                return
            evidence = await outputs._artifacts.get_evidence(subject, evidence_id)
            if evidence.checksum != checksum:
                raise InvalidMutation("Delivery original result Evidence changed")
            doc: CapabilityResultDocument | TaskPublicationResultDocument
            if evidence.source_kind == CAPABILITY_RESULT_KIND:
                doc = CapabilityResultDocument.model_validate(evidence.verification_details)
            elif evidence.source_kind == PUBLICATION_RESULT_KIND:
                doc = TaskPublicationResultDocument.model_validate(evidence.verification_details)
                add_pin(doc.raw)
                add_pin(doc.intent.parameters.source)
            else:
                raise InvalidMutation("Delivery result has an unsupported original Evidence type")
            if payload_checksum(doc.model_dump(mode="json")) != checksum:
                raise InvalidMutation("Delivery result source checksum differs")
            results[identity] = CapturedDeliveryResult(
                result_id=identity,
                evidence_id=evidence_id,
                evidence_checksum=checksum,
                document=doc,
            )
            add_pin(doc.output)
            if isinstance(doc, CapabilityResultDocument):
                for child in doc.child_result_ids:
                    row = await session.scalar(
                        select(ToolCallResult)
                        .where(
                            ToolCallResult.tenant_id == c.scope.tenant_id,
                            ToolCallResult.id == child,
                        )
                        .execution_options(populate_existing=True)
                    )
                    if row is None:
                        raise InvalidMutation("Delivery nested result has no original row")
                    await result(child, row.evidence_id, row.checksum, active | {identity})

        for receipt in request.receipts:
            await result(
                receipt.execution_id, receipt.evidence_id, receipt.evidence_checksum, frozenset()
            )

        nodes = {n.descriptor.reference: n for n in body.dependency_manifest.nodes}
        pending = [s.capability for s in request.plan.steps]
        resources, environments = [], []
        seen: set[AssetVersionContract] = set()
        while pending:
            ref = pending.pop()
            if ref in seen:
                continue
            if (
                len(seen) >= 128
                or ref not in nodes
                or ref.kind not in {"skill", "tool", "connector", "workflow"}
            ):
                raise InvalidMutation(
                    "Delivery capability closure differs from its original Release"
                )
            seen.add(ref)
            obj = await outputs._registry.get_object(subject, AssetKind(ref.kind), ref.object_id)
            version = await outputs._registry.get_version(
                subject, AssetKind(ref.kind), ref.object_id, ref.version
            )
            if version.reference != asset_reference_from_contract(
                ref
            ) or version.descriptor().to_payload() != nodes[ref].descriptor.model_dump(mode="json"):
                raise InvalidMutation("Delivery capability version changed")
            resources.append(
                CapturedToolResource(
                    reference=ref, owner_principal_id=obj.owner_principal_id, status=obj.status
                )
            )
            pending.extend(d.reference for d in nodes[ref].dependencies)
        for ref in body.content.environments:
            if outputs._environments is None:
                raise InvalidMutation("Delivery environment source reader is unavailable")
            env = await outputs._environments.get_version(subject, ref)
            resources.append(
                CapturedToolResource(
                    reference=ref,
                    owner_principal_id=env.object.owner_principal_id,
                    status=env.object.status,
                )
            )
            environments.append(env.snapshot)
        artifacts = []
        for value in sorted(pins.values(), key=lambda p: (str(p.artifact_id), p.artifact_version)):
            artifact = await outputs._artifacts.get_artifact(subject, value.artifact_id)
            versions = await outputs._artifacts.list_versions(subject, value.artifact_id)
            version_record = next(
                (v for v in versions if v.version == value.artifact_version), None
            )
            if version_record is None or version_record.checksum != value.checksum:
                raise InvalidMutation("Delivery Artifact version source differs")
            artifacts.append(
                CapturedDeliveryArtifactVersion(
                    artifact=CapturedFileArtifact.model_validate(artifact, from_attributes=True),
                    version=CapturedFileArtifactVersion.model_validate(
                        version_record, from_attributes=True
                    ),
                )
            )
        return dict(
            task_input_manifest=manifest,
            task_input_digest=task.input_digest,
            task_owner_principal_id=task.owner_principal_id,
            requester_principal_id=task.requester_principal_id,
            task_version=task.version,
            release=body,
            release_status=release.status,
            workspace_status=workspace.status,
            data_scope_policy=policy.snapshot,
            data_scope_policy_owner_principal_id=owner.owner_principal_id,
            data_scope_policy_status=owner.status,
            resources=tuple(sorted(resources, key=lambda r: str(r.reference.object_id))),
            environments=tuple(environments),
            artifacts=tuple(artifacts),
            results=tuple(results[k] for k in sorted(results, key=str)),
        )

    async def prepare(
        self, envelope: TaskDeliveryAuthorizationEnvelope
    ) -> PreparedTaskDeliveryAuthorization:
        from gridcrew_application.historical_task_delivery_authorization import (
            original_task_delivery_authorization_violations,
        )

        async with self.sessions() as session:
            await self.require_unused(session, envelope.delivery.operation_id)
            await self.collector_context(session, envelope.request, envelope.delivery)
        if (
            original_task_delivery_authorization_violations(
                envelope, request=envelope.request, delivery=envelope.delivery
            )
            != ()
        ):
            raise InvalidMutation("Delivery acceptance requires allowed complete original IAM")
        raw = task_delivery_authorization_bytes(envelope)
        TaskDeliveryAuthorizationEnvelope.model_validate(
            decode_json(raw, max_bytes=8388608, max_depth=48, max_nodes=1048576)
        )
        proof = envelope.delivery
        doc = TaskDeliveryAuthorizationDocument(
            tenant_id=proof.scope.tenant_id,
            organization_id=proof.scope.organization_id,
            workspace_id=proof.scope.workspace_id,
            task_id=proof.task_id,
            operation_id=proof.operation_id,
            request_checksum=proof.request_checksum,
            delivery_checksum=task_delivery_authorization_checksum(proof),
            binding_checksum=task_delivery_authorization_checksum(proof.binding),
            actor_principal_id=proof.actor_principal_id,
            collector_principal_id=proof.collector_principal_id,
            confirmed_at=proof.delivered_at,
            evaluator_checksum=envelope.iam.evaluator_checksum,
            check_count=len(envelope.iam.checks),
            object_key="pending",
            body_checksum=hashlib.sha256(raw).hexdigest(),
            body_bytes=len(raw),
        )
        doc = doc.model_copy(
            update={"object_key": task_delivery_authorization_key(self.environment, doc)}
        )
        await asyncio.to_thread(
            self.blobs.put_bytes,
            doc.object_key,
            raw,
            media_type="application/octet-stream",
            checksum=doc.body_checksum,
        )

        async def current() -> None:
            async with self.sessions() as session:
                await self.collector_context(session, envelope.request, envelope.delivery)

        await read_task_delivery_authorization_bytes(
            self.blobs, doc.object_key, doc.body_checksum, doc.body_bytes, before_get=current
        )
        await current()
        return PreparedTaskDeliveryAuthorization(envelope, doc)

    async def verify_existing(
        self,
        session: AsyncSession,
        request: TaskAgentDeliveryRequest,
        delivery: TaskAgentDeliveryEvidence,
        reference: TaskDeliveryAuthorizationReference,
    ) -> None:
        identity = task_delivery_authorization_identity(delivery.operation_id)
        if reference.evidence_id != identity:
            raise IdempotencyConflict("Recorded delivery authorization has another identity")
        row = await session.scalar(
            select(Evidence)
            .where(Evidence.tenant_id == delivery.scope.tenant_id, Evidence.id == identity)
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise IdempotencyConflict("Recorded delivery authorization is missing")
        doc = TaskDeliveryAuthorizationDocument.model_validate(row.verification_details)

        def row_stamp(value: Evidence) -> tuple[object, ...]:
            return tuple(
                deepcopy(getattr(value, column.name)) for column in Evidence.__table__.columns
            )

        stamp = row_stamp(row)
        if (
            (
                row.id,
                row.tenant_id,
                row.source_kind,
                row.source,
                row.checksum,
                row.actor_id,
                row.request_id,
                row.verification_status,
                row.schema_version,
                row.organization_id,
                row.workspace_id,
                row.service_or_model_version,
                row.data_time,
                row.created_at,
            )
            != (
                identity,
                delivery.scope.tenant_id,
                KIND,
                SOURCE,
                reference.evidence_checksum,
                delivery.collector_principal_id,
                str(identity),
                "verified",
                1,
                delivery.scope.organization_id,
                delivery.scope.workspace_id,
                delivery.binding.workflow_build_id,
                delivery.delivered_at,
                delivery.delivered_at,
            )
            or (
                doc.tenant_id,
                doc.organization_id,
                doc.workspace_id,
                doc.task_id,
                doc.operation_id,
                doc.actor_principal_id,
                doc.collector_principal_id,
                doc.confirmed_at,
            )
            != (
                delivery.scope.tenant_id,
                delivery.scope.organization_id,
                delivery.scope.workspace_id,
                delivery.task_id,
                delivery.operation_id,
                delivery.actor_principal_id,
                delivery.collector_principal_id,
                delivery.delivered_at,
            )
            or reference.evidence_checksum != task_delivery_authorization_checksum(doc)
            or doc.delivery_checksum != task_delivery_authorization_checksum(delivery)
            or doc.request_checksum != delivery.request_checksum
            or doc.binding_checksum != task_delivery_authorization_checksum(delivery.binding)
            or doc.object_key != task_delivery_authorization_key(self.environment, doc)
        ):
            raise IdempotencyConflict(
                "Recorded delivery authorization differs from its original graph"
            )

        async def current() -> None:
            await self.collector_context(session, request, delivery)

        await current()
        raw = await read_task_delivery_authorization_bytes(
            self.blobs, doc.object_key, doc.body_checksum, doc.body_bytes, before_get=current
        )
        envelope = TaskDeliveryAuthorizationEnvelope.model_validate(
            decode_json(raw, max_bytes=8388608, max_depth=48, max_nodes=1048576)
        )
        if (
            envelope.request != request
            or envelope.delivery != delivery
            or len(envelope.iam.checks) != doc.check_count
            or envelope.iam.evaluator_checksum != doc.evaluator_checksum
        ):
            raise IdempotencyConflict("Recorded delivery private body differs")
        latest = await session.scalar(
            select(Evidence)
            .where(Evidence.tenant_id == delivery.scope.tenant_id, Evidence.id == identity)
            .execution_options(populate_existing=True)
        )
        if (
            latest is None
            or row_stamp(latest) != stamp
            or latest.checksum != reference.evidence_checksum
        ):
            raise IdempotencyConflict("Recorded delivery authorization changed during reads")
        await current()

    async def commit(
        self, session: AsyncSession, prepared: PreparedTaskDeliveryAuthorization
    ) -> TaskDeliveryAuthorizationReference:
        doc, envelope = prepared.document, prepared.envelope
        await self.require_unused(session, doc.operation_id)
        actor = await self.collector_context(session, envelope.request, envelope.delivery)
        identity, checksum = (
            task_delivery_authorization_identity(doc.operation_id),
            task_delivery_authorization_checksum(doc),
        )
        session.add(
            Evidence(
                id=identity,
                tenant_id=doc.tenant_id,
                organization_id=doc.organization_id,
                workspace_id=doc.workspace_id,
                source_kind=KIND,
                source=SOURCE,
                request_id=str(identity),
                service_or_model_version=envelope.delivery.binding.workflow_build_id,
                data_time=doc.confirmed_at,
                checksum=checksum,
                verification_status="verified",
                verification_details=doc.model_dump(mode="json"),
                schema_version=1,
                actor_id=actor.principal_id,
                correlation_id=actor.correlation_id,
                trace_id=actor.trace_id,
                created_at=doc.confirmed_at,
            )
        )
        await append_change(
            session,
            context=actor,
            metadata=MutationMetadata(
                action="task:delivery_authorization_captured",
                idempotency_key=f"delivery-authorization:{identity}",
                request_digest=checksum,
                policy_versions=actor.policy_versions,
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            before=None,
            organization_id=doc.organization_id,
            workspace_id=doc.workspace_id,
            result={"id": str(identity), "operation_id": str(doc.operation_id)},
        )
        return TaskDeliveryAuthorizationReference(evidence_id=identity, evidence_checksum=checksum)
