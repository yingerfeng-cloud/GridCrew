"""Calculate a known, permanently fenced first diagnostic send in the original ledger.

This does not certify framing, a provider bill, or a Temporal Task lifecycle. A missing
native History is not a release proof. The immutable stop that begin_send checks under
the same original run lock prevents further sends, and every actual send must have its
complete protected input/output and independently decoded real usage.
"""

import asyncio
import hashlib
from collections.abc import Callable
from decimal import Decimal
from uuid import UUID

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetScopeContract
from gridcrew_contracts.calibration_test_costs import (
    CALIBRATION_TEST_COST_KIND,
    CALIBRATION_TEST_COST_SOURCE,
    CALIBRATION_TEST_COST_VERSION,
    CalibrationTestCostDocument,
)
from gridcrew_contracts.model_calibration import (
    CalibrationInputDocument,
    CalibrationNativeContext,
    CalibrationObservation,
    CalibrationOutputDocument,
    CalibrationPlan,
    CalibrationProbe,
    CalibrationSend,
    CalibrationWire,
    calibration_identity,
    calibration_messages,
    calibration_workflow_id,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_prices import estimate_observed_usage
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.calibration_funding_facts import original_calibration_hold
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_accounts import SqlBoundModelBudgetAccounts
from gridcrew_persistence.model_budget_models import ModelBudgetReservation, ModelBudgetTaskBinding
from gridcrew_persistence.model_calibration_admission import (
    CALIBRATION_POLICY,
    CalibrationAuthority,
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
from gridcrew_persistence.model_reference_quotes import PublicPriceCatalog
from gridcrew_persistence.model_test_costs import assert_no_billing_discrepancy
from gridcrew_persistence.models import ActivityOperation, Evidence, Task

Encoder = Callable[[CalibrationPlan, CalibrationProbe], bytes]
Decoder = Callable[[CalibrationPlan, CalibrationSend, CalibrationWire, str], CalibrationObservation]


class SqlCalibrationTestCosts:
    def __init__(
        self,
        authority: CalibrationAuthority,
        blobs: ObservationBlobs,
        encoder: Encoder,
        decoder: Decoder,
        prices: PublicPriceCatalog,
        *,
        enabled: bool = False,
    ) -> None:
        self.authority, self.blobs = authority, blobs
        self.encoder, self.decoder, self.prices, self.enabled = encoder, decoder, prices, enabled

    async def assert_available(self, session: AsyncSession, tenant: UUID) -> None:
        if self.enabled is not True:
            raise InvalidMutation("calibration.test_calculation_disabled")
        await assert_no_billing_discrepancy(session, tenant)

    async def _raw(self, key: str, size: int, digest: str, maximum: int) -> bytes:
        info = await asyncio.to_thread(self.blobs.head, key)
        if (info.size_bytes, info.checksum) != (size, digest) or not 0 < size <= maximum:
            raise InvalidMutation("calibration.test_calculation_raw_source_changed")
        raw = await asyncio.to_thread(self.blobs.get_bytes_bounded, key, maximum)
        if len(raw) != size or hashlib.sha256(raw).hexdigest() != digest:
            raise InvalidMutation("calibration.test_calculation_raw_source_changed")
        return raw

    def _source(
        self, evidence: Evidence | None, plan: CalibrationPlan, call: UUID, kind: str
    ) -> Evidence:
        if (
            evidence is None
            or (
                evidence.id,
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.actor_id,
                evidence.source,
                evidence.source_kind,
                evidence.request_id,
                evidence.verification_status,
                evidence.schema_version,
            )
            != (
                calibration_identity(call, kind),
                plan.tenant_id,
                plan.organization_id,
                plan.workspace_id,
                plan.collector_principal_id,
                "gridcrew.model-gateway.calibration.v1",
                f"model_calibration_{kind}_v1",
                str(call),
                "unverified",
                1,
            )
            or evidence.checksum != payload_checksum(evidence.verification_details)
        ):
            raise InvalidMutation("calibration.test_calculation_protected_source_required")
        return evidence

    async def verify(
        self, session: AsyncSession, reservation: ModelBudgetReservation
    ) -> tuple[BudgetGrant, Evidence, Decimal]:
        await self.assert_available(session, reservation.tenant_id)
        tenant = reservation.tenant_id
        operation = await session.get(ActivityOperation, (tenant, reservation.operation_id))
        if (
            operation is None
            or reservation.sent_at is None
            or reservation.state not in {"held", "pending", "settled"}
        ):
            raise InvalidMutation("calibration.test_calculation_original_sent_hold_required")
        binding = await session.get(ModelCalibrationTask, (tenant, operation.task_id))
        original = (
            await session.get(ModelCalibrationRun, (tenant, binding.run_id)) if binding else None
        )
        task = await session.scalar(
            select(Task).where(Task.tenant_id == tenant, Task.id == operation.task_id)
        )
        budget = await session.get(ModelBudgetTaskBinding, (tenant, operation.task_id))
        if not original_calibration_hold(
            tenant,
            reservation,
            operation,
            task,
            binding,
            original,
            budget,
            allow_test_calculated=True,
        ):
            raise InvalidMutation("calibration.test_calculation_original_graph_required")
        plan = original_calibration_plan(original)
        stop = await session.scalar(
            select(ModelCalibrationStop).where(
                ModelCalibrationStop.tenant_id == tenant,
                ModelCalibrationStop.run_id == plan.run_id,
                ModelCalibrationStop.reason == "framing_unverified",
                ModelCalibrationStop.created_at <= func.clock_timestamp(),
            )
        )
        if stop is None:
            raise InvalidMutation("calibration.test_calculation_immutable_send_fence_required")
        sends = tuple(
            await session.scalars(
                select(ModelCalibrationSend)
                .where(
                    ModelCalibrationSend.tenant_id == tenant,
                    ModelCalibrationSend.run_id == plan.run_id,
                )
                .limit(9)
            )
        )
        if len(sends) != 1 or sends[0].task_id != operation.task_id or sends[0].number != 1:
            raise InvalidMutation("calibration.test_calculation_complete_single_send_required")
        sent = sends[0]
        probe = CalibrationProbe.model_validate(sent.probe)
        entry = next(t for t in plan.tasks if t.task_id == operation.task_id)
        parent = calibration_workflow_id(tenant, plan.run_id)
        if (
            (
                probe.plan_checksum,
                probe.run_id,
                probe.tenant_id,
                probe.task_id,
                probe.target_key,
                probe.number,
                probe.call_id,
                sent.workflow_id,
            )
            != (
                plan.checksum,
                plan.run_id,
                tenant,
                entry.task_id,
                entry.target.target_key,
                1,
                sent.call_id,
                f"{parent}-{entry.task_id.hex}",
            )
            or not sent.namespace
            or not sent.workflow_run_id
            or not (plan.created_at <= sent.sent_at < probe.deadline <= plan.expires_at)
            or reservation.sent_at > sent.sent_at
        ):
            raise InvalidMutation("calibration.test_calculation_original_send_required")
        receipt = await session.get(ModelCalibrationReceipt, (tenant, sent.call_id))
        if receipt is None or receipt.checksum != payload_checksum(receipt.document):
            raise InvalidMutation("calibration.test_calculation_known_receipt_required")
        observation = CalibrationObservation.model_validate(receipt.document)
        source_in = self._source(
            await session.get(Evidence, sent.input_evidence_id), plan, sent.call_id, "input"
        )
        source_out = self._source(
            await session.get(Evidence, receipt.output_evidence_id), plan, sent.call_id, "output"
        )
        input_doc = CalibrationInputDocument.model_validate(source_in.verification_details)
        output_doc = CalibrationOutputDocument.model_validate(source_out.verification_details)
        outputs = tuple(
            await session.scalars(
                select(Evidence.id)
                .where(
                    Evidence.tenant_id == tenant,
                    Evidence.source_kind == "model_calibration_output_v1",
                    Evidence.request_id == str(sent.call_id),
                )
                .limit(3)
            )
        )
        if (
            (
                input_doc.probe,
                input_doc.target,
                input_doc.body_checksum,
                input_doc.messages_checksum,
                input_doc.messages_bytes,
                source_in.service_or_model_version,
                output_doc.observation,
                output_doc.expected_target,
                output_doc.sent_at,
                output_doc.workflow_id,
                output_doc.run_id,
                output_doc.first_output_evidence_id,
                source_out.service_or_model_version,
                source_out.data_time,
            )
            != (
                probe,
                entry.target,
                sent.payload_checksum,
                hashlib.sha256(calibration_messages(1)).hexdigest(),
                len(calibration_messages(1)),
                entry.target.model,
                observation,
                entry.target,
                sent.sent_at,
                sent.workflow_id,
                sent.workflow_run_id,
                None,
                entry.target.model,
                observation.observed_at,
            )
            or outputs != (source_out.id,)
            or (
                observation.probe,
                observation.input_evidence_id,
                observation.output_evidence_id,
                observation.stop_reason,
                observation.actual_model,
            )
            != (probe, source_in.id, source_out.id, "framing_unverified", entry.target.model)
            or (
                not sent.sent_at <= observation.observed_at
                # The wire observation uses the host clock; persisted creation
                # times use PostgreSQL's transaction clock. Establish receipt /
                # stop ordering within that one clock, without a drift allowance.
                or source_out.created_at > stop.created_at
                or not observation.completion_id
                or not observation.provider_request_id
            )
        ):
            raise InvalidMutation("calibration.test_calculation_complete_original_sources_required")
        raw_in = await self._raw(
            input_doc.object_key, input_doc.body_bytes, input_doc.body_checksum, 8192
        )
        raw_out = await self._raw(
            output_doc.object_key, output_doc.body_bytes, output_doc.body_checksum, 262144
        )
        send = CalibrationSend(
            probe,
            sent.payload_checksum,
            str(source_in.id),
            sent.sent_at,
            CalibrationNativeContext(
                sent.namespace, sent.workflow_id, sent.workflow_run_id, parent
            ),
        )
        wire = CalibrationWire(
            observation.observed_at,
            raw_out,
            output_doc.http_status,
            observation.provider_request_id,
            output_doc.transport_error,
        )
        if (
            raw_in != self.encoder(plan, probe)
            or self.decoder(plan, send, wire, str(source_out.id)) != observation
        ):
            raise InvalidMutation("calibration.test_calculation_raw_decode_differs")
        context = await self.authority.capture(plan)
        _, decision = await self.authority.authorization.authorize(
            principal_id=context.principal_id,
            actor_type=context.actor_type,
            authentication_method=context.authentication_method,
            tenant_id=tenant,
            request=AuthorizationRequest(
                Action.EVIDENCE_READ.value,
                "model_calibration",
                plan.run_id,
                ResourceScope(tenant, plan.organization_id, plan.workspace_id),
            ),
            resource=ResourceAttributes(plan.requester_principal_id),
            source_fingerprint="internal:calibration-test-cost",
            correlation_id=str(plan.run_id),
            trace_id=plan.run_id.hex,
        )
        if not decision.allowed:
            raise AuthorizationDenied("calibration.test_calculation_source_read_required")
        assert task is not None
        accounts = await SqlBoundModelBudgetAccounts().bound_accounts(
            session, operation, task, CALIBRATION_POLICY
        )
        price = self.prices.quote(
            entry.target, source_out.checksum, plan.created_at, plan.expires_at
        )
        usage = observation.usage
        if usage.input_tokens is None or usage.output_tokens is None:
            raise InvalidMutation("calibration.test_calculation_reported_usage_required")
        amount = estimate_observed_usage(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            input_rate=price.input_cny_per_million,
            output_rate=price.output_cny_per_million,
        )
        doc = CalibrationTestCostDocument(
            scope=AssetScopeContract(
                tenant_id=tenant,
                organization_id=plan.organization_id,
                workspace_id=plan.workspace_id,
            ),
            run_id=plan.run_id,
            task_id=task.id,
            call_id=sent.call_id,
            operation_id=operation.operation_id,
            reservation_id=reservation.id,
            plan_checksum=plan.checksum,
            plan_reference_price_checksum=plan.reference_price_checksum,
            input_evidence_id=source_in.id,
            input_checksum=source_in.checksum,
            output_evidence_id=source_out.id,
            output_checksum=source_out.checksum,
            response_checksum=observation.response_checksum,
            price=price,
            usage=usage,
            fenced_at=stop.created_at,
            calculated_amount_cny=amount,
            collector_principal_id=context.principal_id,
        )
        details, identity = doc.model_dump(mode="json"), doc.evidence_id()
        digest = payload_checksum(details)
        previous = await session.get(Evidence, identity)
        grant = BudgetGrant(
            context, accounts, plan.organization_id, plan.workspace_id, context.policy_versions
        )
        if previous is not None:
            if (
                previous.tenant_id,
                previous.source_kind,
                previous.source,
                previous.verification_status,
                previous.checksum,
                previous.verification_details,
                previous.actor_id,
            ) != (
                tenant,
                CALIBRATION_TEST_COST_KIND,
                CALIBRATION_TEST_COST_SOURCE,
                "verified",
                digest,
                details,
                context.principal_id,
            ):
                raise IdempotencyConflict("calibration.test_calculation_sources_changed")
            return grant, previous, amount
        evidence = Evidence(
            id=identity,
            tenant_id=tenant,
            organization_id=plan.organization_id,
            workspace_id=plan.workspace_id,
            source_kind=CALIBRATION_TEST_COST_KIND,
            source=CALIBRATION_TEST_COST_SOURCE,
            request_id=str(identity),
            service_or_model_version=CALIBRATION_TEST_COST_VERSION,
            schema_version=1,
            data_time=stop.created_at,
            created_at=stop.created_at,
            checksum=digest,
            verification_status="verified",
            verification_details=details,
            actor_id=context.principal_id,
            correlation_id=context.correlation_id,
            trace_id=context.trace_id,
        )
        session.add(evidence)
        await append_change(
            session,
            context=context,
            metadata=MutationMetadata(
                action="model_calibration:test_cost_calculated",
                idempotency_key=f"calibration-test-cost:{identity}",
                request_digest=digest,
                policy_versions=context.policy_versions,
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            result={
                "checksum": digest,
                "calculated_amount_cny": str(amount),
                "actual_cost_status": "unknown",
            },
            before=None,
            organization_id=plan.organization_id,
            workspace_id=plan.workspace_id,
        )
        await session.flush()
        return grant, evidence, amount
