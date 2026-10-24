"""Account reachability from original calibration receipts, never metering or billing.

This explicit, default-disabled operation performs no send. Original unverified
calibration evidence and its failed/stopped Task remain unchanged.
"""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import UUID

from gridcrew_application import IdempotencyConflict, InvalidMutation
from gridcrew_config.model_targets import ModelTargetInventory
from gridcrew_contracts.model_calibration import (
    CalibrationInputDocument,
    CalibrationNativeContext,
    CalibrationObservation,
    CalibrationOutputDocument,
    CalibrationProbe,
    CalibrationSend,
    CalibrationTaskRequest,
    CalibrationWire,
    calibration_identity,
    calibration_messages,
)
from gridcrew_contracts.model_targets import ModelAccountAccessDocument
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.model_calibration import SOURCE, SqlCalibrationStore, budget_operation_id
from gridcrew_persistence.model_calibration_models import (
    ModelCalibrationReceipt,
    ModelCalibrationSend,
)
from gridcrew_persistence.models import (
    ActivityOperation,
    DigitalEmployee,
    EmployeeRelease,
    Evidence,
    Principal,
    ServiceIdentity,
    Workspace,
)


class SqlCalibrationAccountAccess:
    def __init__(
        self,
        store: SqlCalibrationStore,
        inventory: ModelTargetInventory,
        *,
        enabled: bool = False,
    ) -> None:
        self.store, self.inventory, self.enabled = store, inventory, enabled

    async def _original(
        self,
        session: AsyncSession,
        request: CalibrationTaskRequest,
        identity: UUID,
        kind: str,
    ) -> Evidence:
        p = request.plan
        row = await session.get(Evidence, identity)
        if (
            row is None
            or (
                row.id,
                row.tenant_id,
                row.organization_id,
                row.workspace_id,
                row.source_kind,
                row.source,
                row.service_or_model_version,
                row.verification_status,
                row.schema_version,
                row.actor_id,
                row.correlation_id,
                row.trace_id,
            )
            != (
                identity,
                p.tenant_id,
                p.organization_id,
                p.workspace_id,
                f"model_calibration_{kind}_v1",
                SOURCE,
                request.task.target.model,
                "unverified",
                1,
                p.collector_principal_id,
                str(p.run_id),
                p.run_id.hex,
            )
            or row.checksum != payload_checksum(row.verification_details)
        ):
            raise InvalidMutation("account_access.original_calibration_evidence_required")
        return row

    async def _bytes(
        self,
        request: CalibrationTaskRequest,
        probe: CalibrationProbe,
        kind: str,
        document: CalibrationInputDocument | CalibrationOutputDocument,
    ) -> bytes:
        if document.object_key != self.store._key(
            request.plan, probe, kind, document.body_checksum
        ):
            raise InvalidMutation("account_access.original_object_scope_required")
        bound = 8192 if kind == "input" else 262144
        info = await asyncio.to_thread(self.store.blobs.head, document.object_key)
        raw = await asyncio.to_thread(
            self.store.blobs.get_bytes_bounded, document.object_key, bound
        )
        if (
            len(raw) > bound
            or (info.checksum, info.size_bytes, info.media_type)
            != (document.body_checksum, document.body_bytes, "application/octet-stream")
            or len(raw) != document.body_bytes
            or hashlib.sha256(raw).hexdigest() != document.body_checksum
        ):
            raise InvalidMutation("account_access.original_bounded_bytes_required")
        return raw

    async def capture(
        self, request: CalibrationTaskRequest, *, evaluation_workspaces: bool = False
    ) -> UUID:
        if self.enabled is not True:
            raise InvalidMutation("Account access capture is disabled")
        if type(evaluation_workspaces) is not bool:
            raise InvalidMutation("Account access scope requires an explicit boolean")
        p, target = request.plan, request.task.target
        # Only the first fixed probe is eligible. A failed/unknown first observation
        # cannot be replaced with a later successful response.
        call_id = calibration_identity(p.run_id, f"{request.task.task_id}/probe/1")
        if (
            not self.inventory.authorized_configuration
            or self.inventory.tenant_id != p.tenant_id
            or target.credential_binding_id != self.inventory.binding_id
            or any(
                target.model_dump()[key] != value
                for key, value in self.inventory.descriptor_data(target.target_key).items()
            )
        ):
            raise InvalidMutation("account_access.same_loaded_inventory_required")
        self.store.authority.switch.require(p.run_id, p.checksum, p.created_at, p.expires_at)
        async with self.store.sessions() as session, session.begin():
            await self.store._lock(session, p)
            await self.store.require_original(session, p)
            operation = await session.get(
                ActivityOperation, (p.tenant_id, budget_operation_id(p, request.task.task_id))
            )
            if operation is None:
                raise InvalidMutation("account_access.original_funding_operation_required")
            await self.store.admission.verify_operation(session, operation)
            row = await session.get(ModelCalibrationSend, (p.tenant_id, call_id))
            receipt = await session.get(ModelCalibrationReceipt, (p.tenant_id, call_id))
            if (
                row is None
                or receipt is None
                or (
                    row.tenant_id,
                    row.call_id,
                    row.run_id,
                    row.task_id,
                    row.number,
                    row.input_evidence_id,
                    receipt.tenant_id,
                    receipt.call_id,
                    receipt.output_evidence_id,
                )
                != (
                    p.tenant_id,
                    call_id,
                    p.run_id,
                    request.task.task_id,
                    1,
                    calibration_identity(call_id, "input"),
                    p.tenant_id,
                    call_id,
                    calibration_identity(call_id, "output"),
                )
                or receipt.checksum != payload_checksum(receipt.document)
            ):
                raise InvalidMutation("account_access.first_persisted_send_and_receipt_required")
            probe = CalibrationProbe.model_validate(row.probe)
            original = CalibrationObservation.model_validate(receipt.document)
            source = await self._original(session, request, row.input_evidence_id, "input")
            output = await self._original(session, request, receipt.output_evidence_id, "output")
            input_doc = CalibrationInputDocument.model_validate(source.verification_details)
            output_doc = CalibrationOutputDocument.model_validate(output.verification_details)
            if (
                input_doc.probe != probe
                or input_doc.target != target
                or output_doc.expected_target != target
                or output_doc.observation != original
                or output_doc.first_output_evidence_id is not None
                or (
                    probe.tenant_id,
                    probe.run_id,
                    probe.plan_checksum,
                    probe.task_id,
                    probe.target_key,
                    probe.number,
                )
                != (p.tenant_id, p.run_id, p.checksum, request.task.task_id, target.target_key, 1)
                or original.probe != probe
                or original.input_evidence_id != source.id
                or original.output_evidence_id != output.id
                or source.request_id != str(call_id)
                or output.request_id != str(call_id)
                or source.data_time is None
                or not p.created_at <= source.data_time <= row.sent_at <= original.observed_at
                or not original.observed_at <= probe.deadline <= p.expires_at
                or output.data_time != original.observed_at
                or original.observed_at > datetime.now(UTC)
                or (output_doc.sent_at, output_doc.workflow_id, output_doc.run_id)
                != (row.sent_at, row.workflow_id, row.workflow_run_id)
                or not all((row.namespace, row.workflow_id, row.workflow_run_id))
                or input_doc.body_checksum != row.payload_checksum
                or input_doc.messages_bytes != len(calibration_messages(1))
                or input_doc.messages_checksum
                != hashlib.sha256(calibration_messages(1)).hexdigest()
            ):
                raise InvalidMutation("account_access.original_observation_graph_required")
            payload = await self._bytes(request, probe, "input", input_doc)
            raw = await self._bytes(request, probe, "output", output_doc)
            sent = CalibrationSend(
                probe,
                row.payload_checksum,
                str(row.input_evidence_id),
                row.sent_at,
                CalibrationNativeContext(row.namespace, row.workflow_id, row.workflow_run_id, ""),
            )
            observed = self.store.decoder(
                p,
                sent,
                CalibrationWire(
                    original.observed_at,
                    raw,
                    output_doc.http_status,
                    original.provider_request_id,
                    output_doc.transport_error,
                ),
                str(output.id),
            )
            if (
                payload != self.store.encoder(p, probe)
                or observed != original
                or original.stop_reason != "framing_unverified"
                or original.actual_model != target.model
                or not original.provider_request_id
                or not original.completion_id
            ):
                raise InvalidMutation("account_access.successful_actual_model_reply_required")
            # Recheck the real current authority after reading the protected originals.
            grant = await self.store.authority.require(session, p)
            context = grant.collector
            if (context.tenant_id, context.principal_id, context.actor_type) != (
                p.tenant_id,
                p.collector_principal_id,
                ActorType.SERVICE,
            ):
                raise InvalidMutation("account_access.current_original_collector_required")
            destinations = [p.workspace_id]
            if evaluation_workspaces:
                if p.organization_id not in context.organization_scope:
                    raise InvalidMutation("account_access.current_organization_scope_required")
                rows = await session.scalars(
                    select(EmployeeEvaluationContext.workspace_id)
                    .join(
                        Workspace,
                        (Workspace.tenant_id == EmployeeEvaluationContext.tenant_id)
                        & (Workspace.id == EmployeeEvaluationContext.workspace_id)
                        & (Workspace.organization_id == EmployeeEvaluationContext.organization_id),
                    )
                    .join(Principal, Principal.id == EmployeeEvaluationContext.principal_id)
                    .join(
                        ServiceIdentity,
                        (ServiceIdentity.tenant_id == EmployeeEvaluationContext.tenant_id)
                        & (ServiceIdentity.principal_id == Principal.id),
                    )
                    .join(
                        DigitalEmployee,
                        (DigitalEmployee.tenant_id == EmployeeEvaluationContext.tenant_id)
                        & (DigitalEmployee.id == EmployeeEvaluationContext.employee_id),
                    )
                    .join(
                        EmployeeReleaseEvaluationBinding,
                        (EmployeeReleaseEvaluationBinding.tenant_id == p.tenant_id)
                        & (
                            EmployeeReleaseEvaluationBinding.context_id
                            == EmployeeEvaluationContext.id
                        )
                        & (EmployeeReleaseEvaluationBinding.employee_id == DigitalEmployee.id),
                    )
                    .join(
                        EmployeeRelease,
                        (EmployeeRelease.tenant_id == p.tenant_id)
                        & (EmployeeRelease.id == EmployeeReleaseEvaluationBinding.release_id)
                        & (EmployeeRelease.digital_employee_id == DigitalEmployee.id),
                    )
                    .where(
                        EmployeeEvaluationContext.tenant_id == p.tenant_id,
                        EmployeeEvaluationContext.organization_id == p.organization_id,
                        Workspace.status == "active",
                        Principal.status == "active",
                        Principal.actor_type == "service",
                        ServiceIdentity.status == "active",
                        DigitalEmployee.status == "active",
                        EmployeeRelease.source_kind == "assembly",
                        EmployeeRelease.status == "executable",
                    )
                    .distinct()
                    .order_by(EmployeeEvaluationContext.workspace_id)
                    .limit(33)
                )
                workspaces = list(rows)
                if (
                    len(workspaces) > 32
                    or len(set(workspaces)) != len(workspaces)
                    or any(w not in context.workspace_scope for w in workspaces)
                ):
                    raise InvalidMutation("account_access.current_evaluation_scope_required")
                destinations.extend(w for w in workspaces if w != p.workspace_id)
            document = ModelAccountAccessDocument(
                profile="gridcrew.model.account-access.v1",
                target=target,
                observed_at=original.observed_at,
                expires_at=original.observed_at + timedelta(hours=24),
                provider_request_id=original.provider_request_id,
            ).model_dump(mode="json")
            # Metadata proofs stay in concrete spaces; raw source rows are never copied.
            for destination in destinations:
                identity = calibration_identity(
                    call_id,
                    "account-access"
                    if destination == p.workspace_id
                    else "account-access-evaluation:" + str(destination),
                )
                digest = payload_checksum(document)
                value = Evidence(
                    id=identity,
                    tenant_id=p.tenant_id,
                    organization_id=p.organization_id,
                    workspace_id=destination,
                    source_kind="model_account_access_v1",
                    source=target.base_url,
                    request_id=original.provider_request_id,
                    service_or_model_version=target.model,
                    data_time=original.observed_at,
                    checksum=digest,
                    verification_status="verified",
                    verification_details=document,
                    schema_version=1,
                    actor_id=context.principal_id,
                    correlation_id=str(p.run_id),
                    trace_id=p.run_id.hex,
                )
                old = await session.get(Evidence, identity)
                if old is not None:
                    fields = (
                        "tenant_id",
                        "organization_id",
                        "workspace_id",
                        "source_kind",
                        "source",
                        "request_id",
                        "service_or_model_version",
                        "data_time",
                        "checksum",
                        "verification_status",
                        "verification_details",
                        "schema_version",
                        "actor_id",
                        "correlation_id",
                        "trace_id",
                    )
                    if any(getattr(old, k) != getattr(value, k) for k in fields):
                        raise IdempotencyConflict("account_access.first_proof_must_be_preserved")
                    continue
                session.add(value)
                await session.flush()
                await self.store._event(
                    session,
                    p,
                    context,
                    "evidence",
                    identity,
                    "model_account:observe",
                    {
                        "checksum": digest,
                        "source_kind": "model_account_access_v1",
                        "input_evidence_id": str(source.id),
                        "input_checksum": source.checksum,
                        "output_evidence_id": str(output.id),
                        "output_checksum": output.checksum,
                        "call_id": str(call_id),
                        "plan_checksum": p.checksum,
                        "metering_status": "unverified",
                        "actual_cost_status": "unknown",
                    },
                )
            return calibration_identity(call_id, "account-access")
