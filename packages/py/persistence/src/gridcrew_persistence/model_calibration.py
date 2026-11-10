"""Actual Task/funding/send facts and private originals for the bounded diagnostic path."""

import asyncio
import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from gridcrew_application import (
    ActorContext,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
)
from gridcrew_application.model_calibration import CalibrationNativeVerifier
from gridcrew_contracts.model_calibration import (
    CALIBRATION_BUILD,
    CALIBRATION_OPERATION,
    CALIBRATION_QUEUE,
    CALIBRATION_TASK_WORKFLOW,
    CalibrationInputDocument,
    CalibrationObservation,
    CalibrationOutputDocument,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationProjection,
    CalibrationSend,
    CalibrationTaskRequest,
    CalibrationWire,
    calibration_identity,
    calibration_messages,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.model_budget import (
    BudgetGrant,
    SqlModelBudgetLedger,
    TestCostVerification,
    _event,
)
from gridcrew_persistence.model_budget_accounts import PROFILE, verify_sending_day
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.model_calibration_admission import (
    CalibrationAuthority,
    SqlCalibrationBudgetAdmission,
    original_calibration_plan,
)
from gridcrew_persistence.model_calibration_models import (
    ModelCalibrationReceipt,
    ModelCalibrationRun,
    ModelCalibrationSend,
    ModelCalibrationStop,
    ModelCalibrationTask,
)
from gridcrew_persistence.model_observations import ObservationBlobs
from gridcrew_persistence.models import (
    ActivityOperation,
    Evidence,
    Task,
    TemporalDispatchRecord,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)

CalibrationEncoder = Callable[[CalibrationPlan, CalibrationProbe], bytes]
CalibrationDecoder = Callable[
    [CalibrationPlan, CalibrationSend, CalibrationWire, str], CalibrationObservation
]
SOURCE = "gridcrew.model-gateway.calibration.v1"


def budget_operation_id(plan: CalibrationPlan, task_id: UUID) -> UUID:
    return calibration_identity(plan.run_id, f"budget/{task_id}")


class SqlCalibrationStore:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authority: CalibrationAuthority,
        native: CalibrationNativeVerifier,
        blobs: ObservationBlobs,
        encoder: CalibrationEncoder,
        decoder: CalibrationDecoder,
        *,
        test_costs: TestCostVerification | None = None,
    ) -> None:
        self.sessions, self.authority, self.native, self.blobs = sessions, authority, native, blobs
        self.encoder, self.decoder = encoder, decoder
        self.admission = SqlCalibrationBudgetAdmission(authority)
        self.ledger = SqlModelBudgetLedger(sessions, self.admission, test_costs=test_costs)

    async def _lock(self, session: AsyncSession, plan: CalibrationPlan) -> None:
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
            {"key": f"model-calibration:{plan.tenant_id}:{plan.run_id}"},
        )

    async def require_original(self, session: AsyncSession, plan: CalibrationPlan) -> None:
        original = original_calibration_plan(
            await session.get(
                ModelCalibrationRun,
                (plan.tenant_id, plan.run_id),
            )
        )
        if original != plan:
            raise IdempotencyConflict("calibration.original_plan_required")

    async def register_plan(self, plan: CalibrationPlan) -> None:
        # Fail closed before even opening a database connection.
        self.authority.switch.require(plan.run_id, plan.checksum, plan.created_at, plan.expires_at)
        async with self.sessions() as session, session.begin():
            await self._lock(session, plan)
            grant = await self.authority.require(session, plan)
            original = await session.get(ModelCalibrationRun, (plan.tenant_id, plan.run_id))
            if original is not None:
                if original_calibration_plan(original) != plan:
                    raise IdempotencyConflict("calibration.run_identity_reused")
                return
            pool = await session.scalar(
                select(ModelBudgetPool)
                .where(
                    ModelBudgetPool.profile_key == PROFILE,
                    ModelBudgetPool.tenant_id == plan.tenant_id,
                )
                .with_for_update()
            )
            if pool is None:
                raise InvalidMutation("calibration.original_funding_pool_required")
            session.add(
                ModelCalibrationRun(
                    tenant_id=plan.tenant_id,
                    run_id=plan.run_id,
                    checksum=plan.checksum,
                    document=plan.model_dump(mode="json"),
                )
            )
            round_id = calibration_identity(plan.run_id, "round")
            session.add(
                ModelBudgetAccount(
                    id=round_id,
                    tenant_id=plan.tenant_id,
                    profile_key=PROFILE,
                    kind="round",
                    bucket_key=f"calibration:{plan.run_id}",
                    limit_amount=Decimal("2"),
                    held_amount=Decimal("0"),
                    settled_amount=Decimal("0"),
                )
            )
            await session.flush()
            for entry in plan.tasks:
                request = CalibrationTaskRequest(plan=plan, task=entry)
                session.add(
                    Task(
                        id=entry.task_id,
                        tenant_id=plan.tenant_id,
                        business_key=f"calibration-{entry.task_id.hex}",
                        organization_id=plan.organization_id,
                        workspace_id=plan.workspace_id,
                        requester_principal_id=plan.requester_principal_id,
                        owner_principal_id=plan.requester_principal_id,
                        employee_release_id=entry.employee_release_id,
                        goal="Bounded synthetic model metering calibration",
                        risk_level="low",
                        input_manifest={
                            "profile": plan.profile,
                            "plan_checksum": plan.checksum,
                            "run_id": str(plan.run_id),
                            "target_key": entry.target.target_key,
                        },
                        input_digest=plan.checksum,
                        version=1,
                    )
                )
                await session.flush()
                session.add(
                    ModelCalibrationTask(
                        tenant_id=plan.tenant_id,
                        run_id=plan.run_id,
                        task_id=entry.task_id,
                        target_key=entry.target.target_key,
                    )
                )
                session.add(
                    ModelBudgetTaskBinding(
                        tenant_id=plan.tenant_id,
                        task_id=entry.task_id,
                        profile_key=PROFILE,
                        round_account_id=round_id,
                        created_by=plan.requester_principal_id,
                    )
                )
                operation = budget_operation_id(plan, entry.task_id)
                session.add(
                    ActivityOperation(
                        tenant_id=plan.tenant_id,
                        operation_id=operation,
                        task_id=entry.task_id,
                        operation_type=CALIBRATION_OPERATION,
                        target_type="task",
                        target_id=entry.task_id,
                        request_hash=plan.checksum,
                        state="claimed",
                        first_run_id="",
                        attempt_count=0,
                    )
                )
                dispatch_payload = request.model_dump(mode="json")
                session.add(
                    TemporalDispatchRecord(
                        id=calibration_identity(plan.run_id, f"dispatch/{entry.task_id}"),
                        tenant_id=plan.tenant_id,
                        kind="calibration",
                        target_id=entry.task_id,
                        command_id=calibration_identity(plan.run_id, f"start/{entry.task_id}"),
                        payload=dispatch_payload,
                        payload_hash=payload_checksum(dispatch_payload),
                        actor_id=plan.requester_principal_id,
                        expires_at=plan.expires_at,
                        status="pending",
                        attempt_count=0,
                        available_at=plan.created_at,
                    )
                )
                await session.flush()
                # Both real Tasks and both holds are one transaction; any refusal rolls all back.
                await self.ledger.reserve_in_session(
                    session, plan.tenant_id, operation, plan.checksum, Decimal("1")
                )
                await self._event(
                    session,
                    plan,
                    grant.requester,
                    "task",
                    entry.task_id,
                    "task:create",
                    dispatch_payload,
                )

    def _key(self, plan: CalibrationPlan, probe: CalibrationProbe, kind: str, digest: str) -> str:
        return (
            f"{self.authority.environment}/tenants/{plan.tenant_id}/model-calibration/"
            f"{plan.run_id}/{probe.call_id}/{kind}/{digest}.bin"
        )

    async def _archive(self, key: str, raw: bytes) -> None:
        checksum = hashlib.sha256(raw).hexdigest()
        await asyncio.to_thread(
            self.blobs.put_bytes, key, raw, media_type="application/octet-stream", checksum=checksum
        )
        info = await asyncio.to_thread(self.blobs.head, key)
        actual = await asyncio.to_thread(self.blobs.get_bytes_bounded, key, 262144)
        if (info.checksum, info.size_bytes, info.media_type, actual) != (
            checksum,
            len(raw),
            "application/octet-stream",
            raw,
        ):
            raise InvalidMutation("calibration.archived_original_differs")

    async def _current(
        self,
        session: AsyncSession,
        request: CalibrationTaskRequest,
        probe: CalibrationProbe,
    ) -> None:
        plan = request.plan
        await self.require_original(session, plan)
        if (
            probe.tenant_id,
            probe.run_id,
            probe.plan_checksum,
            probe.task_id,
            probe.target_key,
        ) != (
            plan.tenant_id,
            plan.run_id,
            plan.checksum,
            request.task.task_id,
            request.task.target.target_key,
        ) or not datetime.now(UTC) < probe.deadline <= plan.expires_at:
            raise InvalidMutation("calibration.current_original_probe_required")
        if await session.get(ModelCalibrationStop, (plan.tenant_id, plan.run_id)) is not None:
            raise InvalidMutation("calibration.run_already_stopped")
        await self.authority.require(session, plan)
        operation = await session.get(
            ActivityOperation, (plan.tenant_id, budget_operation_id(plan, request.task.task_id))
        )
        if operation is None:
            raise InvalidMutation("calibration.original_budget_operation_missing")
        await self.admission.verify_operation(session, operation)

    async def stage_input(
        self,
        request: CalibrationTaskRequest,
        probe: CalibrationProbe,
        payload: bytes,
    ) -> str:
        native = await self.native.verify(request, probe)
        plan = request.plan
        if payload != self.encoder(plan, probe):
            raise InvalidMutation("calibration.fixed_payload_required")
        identity = calibration_identity(probe.call_id, "input")
        checksum = hashlib.sha256(payload).hexdigest()
        key = self._key(plan, probe, "input", checksum)
        async with self.sessions() as session:
            await self._current(session, request, probe)
        await self._archive(key, payload)
        if native != await self.native.verify(request, probe):
            raise InvalidMutation("calibration.native_run_changed")
        async with self.sessions() as session, session.begin():
            await self._lock(session, plan)
            await self._current(session, request, probe)
            context = await self.authority.capture(plan)
            document = {
                "profile": "gridcrew.model.calibration.input.v1",
                "probe": probe.model_dump(mode="json"),
                "target": request.task.target.model_dump(mode="json"),
                "object_key": key,
                "body_checksum": checksum,
                "body_bytes": len(payload),
                "messages_checksum": hashlib.sha256(calibration_messages(probe.number)).hexdigest(),
                "messages_bytes": len(calibration_messages(probe.number)),
                "metering_status": "unverified",
                "price_status": "public_reference_only",
                "actual_cost_status": "unknown",
            }
            await self._evidence(
                session, plan, probe, context, identity, "input", document, datetime.now(UTC)
            )
        return str(identity)

    async def begin_send(
        self,
        request: CalibrationTaskRequest,
        probe: CalibrationProbe,
        payload: bytes,
        input_evidence_id: str,
    ) -> CalibrationSend | None:
        native = await self.native.verify(request, probe)
        plan = request.plan
        if payload != self.encoder(plan, probe) or input_evidence_id != str(
            calibration_identity(probe.call_id, "input")
        ):
            raise InvalidMutation("calibration.original_input_required")
        async with self.sessions() as session, session.begin():
            await self._lock(session, plan)
            await self._current(session, request, probe)
            old = await session.get(ModelCalibrationSend, (plan.tenant_id, probe.call_id))
            if old is not None:
                return None
            # Preceding probes need complete, non-stopping receipts. Unknown never retries.
            sends = tuple(
                (
                    await session.scalars(
                        select(ModelCalibrationSend).where(
                            ModelCalibrationSend.tenant_id == plan.tenant_id,
                            ModelCalibrationSend.run_id == plan.run_id,
                        )
                    )
                ).all()
            )
            task_sends = [s for s in sends if s.task_id == probe.task_id]
            if len(sends) >= 8 or len(task_sends) != probe.number - 1:
                raise InvalidMutation("calibration.probe_order_or_limit")
            for sent in sends:
                receipt = await session.get(ModelCalibrationReceipt, (plan.tenant_id, sent.call_id))
                if (
                    receipt is None
                    or CalibrationObservation.model_validate(receipt.document).stop_reason != "none"
                ):
                    raise InvalidMutation("calibration.prior_probe_unresolved")
            evidence = await session.get(Evidence, UUID(input_evidence_id))
            if evidence is None or evidence.tenant_id != plan.tenant_id:
                raise InvalidMutation("calibration.persisted_input_missing")
            if (
                evidence.organization_id,
                evidence.workspace_id,
                evidence.source,
                evidence.source_kind,
                evidence.verification_status,
                evidence.request_id,
            ) != (
                plan.organization_id,
                plan.workspace_id,
                SOURCE,
                "model_calibration_input_v1",
                "unverified",
                str(probe.call_id),
            ):
                raise InvalidMutation("calibration.original_input_provenance_required")
            doc = evidence.verification_details
            if (
                doc.get("probe"),
                doc.get("body_checksum"),
                doc.get("target"),
                evidence.checksum,
            ) != (
                probe.model_dump(mode="json"),
                hashlib.sha256(payload).hexdigest(),
                request.task.target.model_dump(mode="json"),
                payload_checksum(doc),
            ):
                raise InvalidMutation("calibration.persisted_input_changed")
            await self._archive(str(doc["object_key"]), payload)
            chain = await session.get(WorkflowExecutionChain, (plan.tenant_id, probe.task_id))
            if chain is None or (chain.namespace, chain.workflow_id, chain.current_run_id) != (
                native.namespace,
                native.workflow_id,
                native.run_id,
            ):
                raise InvalidMutation("calibration.current_task_run_required")
            operation_id = budget_operation_id(plan, probe.task_id)
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"model-budget:{plan.tenant_id}:{operation_id}"},
            )
            reservation = await session.scalar(
                select(ModelBudgetReservation)
                .where(
                    ModelBudgetReservation.tenant_id == plan.tenant_id,
                    ModelBudgetReservation.operation_id == operation_id,
                )
                .with_for_update()
            )
            if (
                reservation is None
                or reservation.state not in {"held", "pending"}
                or reservation.amount != Decimal("1")
            ):
                raise InvalidMutation("calibration.original_task_hold_required")
            accounts = tuple(
                (
                    await session.scalars(
                        select(ModelBudgetReservationAccount.account_id).where(
                            ModelBudgetReservationAccount.tenant_id == plan.tenant_id,
                            ModelBudgetReservationAccount.reservation_id == reservation.id,
                        )
                    )
                ).all()
            )
            await verify_sending_day(session, plan.tenant_id, accounts)
            if probe.number == 1:
                if not await self.ledger.mark_sending_in_session(
                    session, plan.tenant_id, operation_id, plan.checksum
                ):
                    raise InvalidMutation("calibration.original_hold_already_sent")
            elif reservation.sent_at is None:
                raise InvalidMutation("calibration.prior_send_missing")
            if native != await self.native.verify(request, probe):
                raise InvalidMutation("calibration.native_send_permission_changed")
            sent_at = datetime.now(UTC)
            if sent_at >= probe.deadline:
                raise InvalidMutation("calibration.deadline_expired")
            send = CalibrationSend(
                probe, hashlib.sha256(payload).hexdigest(), input_evidence_id, sent_at, native
            )
            session.add(
                ModelCalibrationSend(
                    tenant_id=plan.tenant_id,
                    call_id=probe.call_id,
                    run_id=plan.run_id,
                    task_id=probe.task_id,
                    number=probe.number,
                    input_evidence_id=UUID(input_evidence_id),
                    payload_checksum=send.payload_checksum,
                    namespace=native.namespace,
                    workflow_id=native.workflow_id,
                    workflow_run_id=native.run_id,
                    sent_at=sent_at,
                    probe=probe.model_dump(mode="json"),
                )
            )
            await session.flush()
            context = await self.authority.capture(plan)
            await self._event(
                session,
                plan,
                context,
                "model_calibration_send",
                probe.call_id,
                "model_calibration:send",
                {"task_id": str(probe.task_id), "number": probe.number},
            )
            return send

    async def record(
        self,
        request: CalibrationTaskRequest,
        send: CalibrationSend,
        wire: CalibrationWire,
    ) -> CalibrationObservation:
        plan, probe = request.plan, send.probe
        if len(wire.body) > 262144 or wire.observed_at < send.sent_at:
            raise InvalidMutation("calibration.bounded_physical_observation_required")
        context = await self.authority.capture(plan)
        identity = calibration_identity(probe.call_id, "output")
        key = self._key(plan, probe, "output", hashlib.sha256(wire.body).hexdigest())
        observation = self.decoder(plan, send, wire, str(identity))
        await self._archive(key, wire.body)
        async with self.sessions() as session, session.begin():
            await self._lock(session, plan)
            await self.require_original(session, plan)
            row = await session.get(ModelCalibrationSend, (plan.tenant_id, probe.call_id))
            if row is None or (
                row.task_id,
                row.number,
                row.payload_checksum,
                row.workflow_run_id,
                row.namespace,
                row.workflow_id,
                row.input_evidence_id,
                row.sent_at,
                row.probe,
            ) != (
                probe.task_id,
                probe.number,
                send.payload_checksum,
                send.native.run_id,
                send.native.namespace,
                send.native.workflow_id,
                UUID(send.input_evidence_id),
                send.sent_at,
                probe.model_dump(mode="json"),
            ):
                raise InvalidMutation("calibration.original_send_missing")
            old = await session.get(ModelCalibrationReceipt, (plan.tenant_id, probe.call_id))
            context = await self.authority.capture(plan)
            document = {
                "profile": "gridcrew.model.calibration.output.v1",
                "observation": observation.model_dump(mode="json"),
                "object_key": key,
                "body_checksum": observation.response_checksum,
                "body_bytes": len(wire.body),
                "http_status": wire.http_status,
                "transport_error": wire.transport_error,
                "expected_target": request.task.target.model_dump(mode="json"),
                "sent_at": send.sent_at.isoformat(),
                "workflow_id": send.native.workflow_id,
                "run_id": send.native.run_id,
            }
            if old is not None:
                original = CalibrationObservation.model_validate(old.document)
                if (
                    old.checksum != payload_checksum(old.document)
                    or old.output_evidence_id != original.output_evidence_id
                ):
                    raise InvalidMutation("calibration.original_receipt_changed")
                if original != observation:
                    # A late physical observation is a separate original, never a
                    # replacement for the first failure or a reason to free/resend.
                    late_id = calibration_identity(
                        probe.call_id, "late/" + payload_checksum(document)
                    )
                    document["observation"] = observation.model_copy(
                        update={"output_evidence_id": late_id}
                    ).model_dump(mode="json")
                    document["first_output_evidence_id"] = str(original.output_evidence_id)
                    await self._evidence(
                        session, plan, probe, context, late_id, "output", document, wire.observed_at
                    )
                    if observation.stop_reason != "none":
                        await self._stop(session, plan, observation.stop_reason)
                return original
            await self._evidence(
                session, plan, probe, context, identity, "output", document, wire.observed_at
            )
            value = observation.model_dump(mode="json")
            session.add(
                ModelCalibrationReceipt(
                    tenant_id=plan.tenant_id,
                    call_id=probe.call_id,
                    output_evidence_id=identity,
                    checksum=payload_checksum(value),
                    document=value,
                )
            )
            if observation.stop_reason != "none":
                await self._stop(session, plan, observation.stop_reason)
            # Inference usage is not billing. Every sent Task keeps its entire original hold.
            operation = budget_operation_id(plan, probe.task_id)
            reservation = await session.scalar(
                select(ModelBudgetReservation)
                .where(
                    ModelBudgetReservation.tenant_id == plan.tenant_id,
                    ModelBudgetReservation.operation_id == operation,
                )
                .with_for_update()
            )
            if (
                reservation is None
                or reservation.sent_at is None
                or reservation.state not in {"held", "pending"}
            ):
                raise InvalidMutation("calibration.sent_hold_missing")
            if reservation.state == "held":
                accounts = tuple(
                    (
                        await session.scalars(
                            select(ModelBudgetReservationAccount.account_id).where(
                                ModelBudgetReservationAccount.tenant_id == plan.tenant_id,
                                ModelBudgetReservationAccount.reservation_id == reservation.id,
                            )
                        )
                    ).all()
                )
                reservation.state = "pending"
                # Recording a late unknown charge cannot release or settle any funds and
                # must remain possible when the original requester has been revoked.
                await _event(
                    session,
                    BudgetGrant(
                        context,
                        accounts,
                        plan.organization_id,
                        plan.workspace_id,
                        context.policy_versions,
                    ),
                    reservation,
                    "unknown",
                )
            await self._event(
                session,
                plan,
                context,
                "model_calibration_receipt",
                probe.call_id,
                "model_calibration:observe",
                {
                    "task_id": str(probe.task_id),
                    "stop_reason": observation.stop_reason,
                    "actual_cost_status": "unknown",
                },
            )
            return observation

    async def _evidence(
        self,
        session: AsyncSession,
        plan: CalibrationPlan,
        probe: CalibrationProbe,
        context: ActorContext,
        identity: UUID,
        kind: str,
        document: dict[str, object],
        observed: datetime,
    ) -> None:
        if kind == "input":
            CalibrationInputDocument.model_validate(document)
        elif kind == "output":
            CalibrationOutputDocument.model_validate(document)
        else:
            raise InvalidMutation("calibration.private_evidence_kind_required")
        old = await session.get(Evidence, identity)
        checksum = payload_checksum(document)
        if old is not None:
            if (old.tenant_id, old.checksum, old.verification_details) != (
                plan.tenant_id,
                checksum,
                document,
            ):
                raise IdempotencyConflict("calibration.first_evidence_must_be_preserved")
            return
        session.add(
            Evidence(
                id=identity,
                tenant_id=plan.tenant_id,
                organization_id=plan.organization_id,
                workspace_id=plan.workspace_id,
                source_kind=f"model_calibration_{kind}_v1",
                source=SOURCE,
                request_id=str(probe.call_id),
                service_or_model_version=next(
                    t.target.model for t in plan.tasks if t.task_id == probe.task_id
                ),
                data_time=observed,
                checksum=checksum,
                verification_status="unverified",
                verification_details=document,
                schema_version=1,
                actor_id=context.principal_id,
                correlation_id=str(plan.run_id),
                trace_id=plan.run_id.hex,
            )
        )
        await session.flush()
        await self._event(
            session,
            plan,
            context,
            "evidence",
            identity,
            "evidence:create",
            {
                "checksum": checksum,
                "source_kind": f"model_calibration_{kind}_v1",
                "verification_status": "unverified",
            },
        )

    async def _stop(self, session: AsyncSession, plan: CalibrationPlan, reason: str) -> None:
        if await session.get(ModelCalibrationStop, (plan.tenant_id, plan.run_id)) is None:
            session.add(
                ModelCalibrationStop(tenant_id=plan.tenant_id, run_id=plan.run_id, reason=reason)
            )
            await session.flush()

    async def _event(
        self,
        session: AsyncSession,
        plan: CalibrationPlan,
        context: ActorContext,
        kind: str,
        identity: UUID,
        action: str,
        result: dict[str, object],
    ) -> None:
        await append_change(
            session,
            context=context,
            metadata=MutationMetadata(
                action=action,
                idempotency_key=f"calibration:{action}:{identity}",
                request_digest=payload_checksum(result),
                policy_versions=context.policy_versions,
                reason="Explicit bounded diagnostic run; no execution or billing qualification",
            ),
            object_type=kind,
            object_id=identity,
            object_version=1,
            result=result,
            before=None,
            organization_id=plan.organization_id,
            workspace_id=plan.workspace_id,
        )

    async def project(self, value: CalibrationProjection) -> None:
        request, plan = value.request, value.request.plan
        native = await self.native.verify(request, None)
        context = await self.authority.capture(plan)
        async with self.sessions() as session, session.begin():
            await self._lock(session, plan)
            await self.require_original(session, plan)
            task_id = request.task.task_id
            chain = await session.get(WorkflowExecutionChain, (plan.tenant_id, task_id))
            if value.state == "started":
                if chain is None:
                    session.add(
                        WorkflowExecutionChain(
                            tenant_id=plan.tenant_id,
                            task_id=task_id,
                            namespace=native.namespace,
                            workflow_id=native.workflow_id,
                            workflow_type=CALIBRATION_TASK_WORKFLOW,
                            task_queue=CALIBRATION_QUEUE,
                            first_run_id=native.run_id,
                            current_run_id=native.run_id,
                            current_generation=1,
                            worker_build_id=CALIBRATION_BUILD,
                        )
                    )
                    session.add(
                        WorkflowExecutionRun(
                            tenant_id=plan.tenant_id,
                            task_id=task_id,
                            run_generation=1,
                            run_id=native.run_id,
                            worker_build_id=CALIBRATION_BUILD,
                            started_at=datetime.now(UTC),
                        )
                    )
                    await session.flush()
                dispatch = await session.get(
                    TemporalDispatchRecord, calibration_identity(plan.run_id, f"dispatch/{task_id}")
                )
                if dispatch is None or dispatch.payload != request.model_dump(mode="json"):
                    raise InvalidMutation("calibration.original_start_intent_missing")
                dispatch.status, dispatch.acknowledged_run_id = "acknowledged", native.run_id
                operation = await session.get(
                    ActivityOperation, (plan.tenant_id, budget_operation_id(plan, task_id))
                )
                if operation is None or operation.first_run_id not in {"", native.run_id}:
                    raise InvalidMutation("calibration.original_budget_run_changed")
                operation.first_run_id = native.run_id
            elif value.state in {"failed", "cancelled"}:
                await self._stop(session, plan, value.state)
            chain = await session.get(WorkflowExecutionChain, (plan.tenant_id, task_id))
            if chain is None or (chain.namespace, chain.workflow_id, chain.current_run_id) != (
                native.namespace,
                native.workflow_id,
                native.run_id,
            ):
                raise InvalidMutation("calibration.original_execution_chain_required")
            await _append_execution_event(
                session,
                tenant_id=plan.tenant_id,
                task_id=task_id,
                namespace=native.namespace,
                workflow_id=native.workflow_id,
                run_id=native.run_id,
                state=value.state,
                progress=0 if value.state == "started" else 100,
                source="workflow_activity",
                source_event_id=f"calibration:{native.run_id}:{value.state}",
                observed_at=datetime.now(UTC),
                actor_id=context.principal_id,
                correlation_id=str(plan.run_id),
                trace_id=plan.run_id.hex,
                detail_code="calibration_metering_unverified",
                run_sequence=1 if value.state == "started" else 2,
            )
