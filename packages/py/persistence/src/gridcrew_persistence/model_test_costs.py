"""Default-disabled test calculations over existing raw usage and the one budget ledger."""

import json
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from uuid import UUID

from gridcrew_application import (
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceNotFound,
)
from gridcrew_application.model_cost_collection import ModelTestCostUnavailable
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_test_costs import (
    TEST_COST_KIND,
    TEST_COST_SOURCE,
    TEST_COST_VERSION,
    ModelTestCostDocument,
    TestCostUsageReference,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_models import ModelBudgetReservation, ModelBudgetSettlement
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_closed_task import closed_model_task
from gridcrew_persistence.model_reference_quotes import KIND as REFERENCE_KIND
from gridcrew_persistence.model_usage import SqlModelUsageEstimates
from gridcrew_persistence.models import ActivityOperation, Evidence


def test_cost_document(evidence: Evidence) -> ModelTestCostDocument:
    try:
        doc = ModelTestCostDocument.model_validate_json(
            json.dumps(evidence.verification_details), strict=True
        )
    except ValueError:
        raise InvalidMutation("Test calculation Evidence is invalid") from None
    if (
        evidence.source_kind != TEST_COST_KIND
        or evidence.source != TEST_COST_SOURCE
        or evidence.service_or_model_version != TEST_COST_VERSION
        or evidence.schema_version != 1
        or evidence.verification_status != "verified"
        or evidence.id != doc.evidence_id()
        or evidence.request_id != str(evidence.id)
        or evidence.checksum != payload_checksum(doc.model_dump(mode="json"))
        or (
            evidence.tenant_id,
            evidence.organization_id,
            evidence.workspace_id,
            evidence.actor_id,
            evidence.data_time,
            evidence.created_at,
        )
        != (
            doc.scope.tenant_id,
            doc.scope.organization_id,
            doc.scope.workspace_id,
            doc.collector_principal_id,
            doc.closed_at,
            doc.closed_at,
        )
        or doc.closed_at > datetime.now(UTC)
    ):
        raise InvalidMutation("Test calculation is not its exact protected server Evidence")
    return doc


async def assert_no_billing_discrepancy(session: AsyncSession, tenant: UUID) -> None:
    test, actual = aliased(ModelBudgetSettlement), aliased(ModelBudgetSettlement)
    discrepancy = (
        select(actual.reservation_id)
        .join(
            test,
            (test.tenant_id == actual.tenant_id)
            & (test.reservation_id == actual.reservation_id)
            & (test.kind == "test_calculation"),
        )
        .where(
            actual.tenant_id == tenant,
            actual.kind.in_(("primary", "additional")),
        )
        .group_by(actual.tenant_id, actual.reservation_id, test.amount)
        .having(func.sum(actual.amount) > test.amount)
    )
    if await session.scalar(select(discrepancy.exists())):
        raise InvalidMutation("Actual billing discrepancy stops further test reservations")


class SqlModelTestCosts:
    def __init__(self, usage: SqlModelUsageEstimates, *, enabled: bool = False) -> None:
        self._usage, self._enabled = usage, enabled

    async def assert_available(self, session: AsyncSession, tenant: UUID) -> None:
        if self._enabled is not True:
            raise InvalidMutation("Test cost calculation is disabled")
        await assert_no_billing_discrepancy(session, tenant)

    async def verify(
        self, session: AsyncSession, reservation: ModelBudgetReservation
    ) -> tuple[BudgetGrant, Evidence, Decimal]:
        if self._enabled is not True:
            raise InvalidMutation("Test cost calculation is disabled")
        if reservation.sent_at is None or reservation.state not in {"held", "pending", "settled"}:
            raise InvalidMutation("Test calculation requires an original sent reservation")
        call = await session.scalar(
            select(ModelCall)
            .where(
                ModelCall.tenant_id == reservation.tenant_id,
                ModelCall.operation_id == reservation.operation_id,
            )
            .with_for_update()
        )
        if call is None:
            raise InvalidMutation("Test calculation has no original call")
        request = _request(call)
        c = request.context
        operation = await session.get(
            ActivityOperation, (reservation.tenant_id, reservation.operation_id)
        )
        if (
            operation is None
            or not isinstance(operation.external_receipt, dict)
            or operation.external_receipt.get("profile") != "gridcrew.model.preparation.v2"
            or (
                operation.task_id,
                operation.operation_type,
                operation.target_type,
                operation.target_id,
            )
            != (c.owner_id, "model_call", "employee_release", c.release.object_id)
            or (request.budget_reservation_id, request.request_hash, operation.request_hash)
            != (reservation.id, reservation.request_hash, reservation.request_hash)
        ):
            raise InvalidMutation("Test calculation cannot rewrite old preparation or scope")
        run = await closed_model_task(session, reservation.tenant_id, c.owner_id)
        attempts = tuple(
            await session.scalars(
                select(ModelCallAttempt)
                .where(
                    ModelCallAttempt.tenant_id == reservation.tenant_id,
                    ModelCallAttempt.call_id == call.id,
                )
                .order_by(ModelCallAttempt.number)
                .limit(7)
            )
        )
        if (
            not attempts
            or len(attempts) > 6
            or sorted(a.number for a in attempts) != list(range(1, len(attempts) + 1))
            or call.attempt_count != len(attempts)
        ):
            raise InvalidMutation("Test calculation attempt set is missing or exceeds its bound")
        sources, total, grant = [], Decimal("0"), None
        for attempt in sorted(attempts, key=lambda a: a.number):
            if attempt.sent_at is None:
                continue
            receipts = tuple(
                await session.scalars(
                    select(ModelCallStoredReceipt)
                    .where(
                        ModelCallStoredReceipt.tenant_id == reservation.tenant_id,
                        ModelCallStoredReceipt.call_id == call.id,
                        ModelCallStoredReceipt.attempt_number == attempt.number,
                    )
                    .order_by(ModelCallStoredReceipt.created_at, ModelCallStoredReceipt.id)
                    .limit(3)
                )
            )
            if not receipts:
                raise ModelTestCostUnavailable("Unknown receipt retains its original hold")
            if len(receipts) > 2 or any(
                r.checksum != payload_checksum(r.body) or r.body != receipts[0].body
                for r in receipts
            ):
                raise InvalidMutation("Unknown or conflicting receipt retains its original hold")
            try:
                receipt = ModelCallReceipt.model_validate_json(
                    json.dumps(receipts[0].body), strict=True
                )
            except ValueError:
                raise InvalidMutation("Test calculation receipt is invalid") from None
            try:
                usage_doc, observed, usage = await self._usage.read(session, request, receipt)
            except ResourceNotFound:
                raise ModelTestCostUnavailable(
                    "Original usage source is unavailable; funds retained"
                ) from None
            price = (
                await session.get(Evidence, usage_doc.quote_pin.price_evidence_id)
                if usage_doc.quote_pin
                else None
            )
            if (
                usage_doc.attempt != attempt.number
                or usage_doc.call_id != call.id
                or (
                    receipt.actual_model is not None
                    and receipt.actual_model != usage_doc.target.model
                )
            ):
                raise InvalidMutation("Test calculation usage identity or actual model differs")
            if (
                usage_doc.status != "estimated"
                or usage_doc.estimated_amount_cny is None
                or price is None
                or price.source_kind != REFERENCE_KIND
                or receipt.outcome == "unknown"
                or receipt.actual_model is None
            ):
                raise ModelTestCostUnavailable(
                    "Missing actual usage or public reference retains its hold"
                )
            if grant is not None and (
                grant.context != observed.grant.context
                or set(grant.account_ids) != set(observed.grant.account_ids)
            ):
                raise InvalidMutation("Test calculation authority changed between attempts")
            grant = observed.grant
            sources.append(
                TestCostUsageReference(
                    attempt=attempt.number, evidence_id=usage.id, checksum=usage.checksum
                )
            )
            with localcontext() as decimal_context:
                decimal_context.prec = 50
                total += usage_doc.estimated_amount_cny
        if grant is None or not sources:
            raise InvalidMutation("Test calculation cannot substitute zero for missing sends")
        assert run.closed_at is not None
        doc = ModelTestCostDocument(
            scope=c.scope,
            task_id=c.owner_id,
            call_id=call.id,
            operation_id=reservation.operation_id,
            reservation_id=reservation.id,
            request_hash=request.request_hash,
            closed_run_id=run.run_id,
            closed_run_generation=run.run_generation,
            closed_at=run.closed_at,
            usage_sources=tuple(sources),
            calculated_amount_cny=total,
            collector_principal_id=grant.context.principal_id,
        )
        details, identity = doc.model_dump(mode="json"), doc.evidence_id()
        digest = payload_checksum(details)
        previous = await session.get(Evidence, identity)
        if previous is not None:
            if test_cost_document(previous) != doc:
                raise IdempotencyConflict("Test calculation differs from its original sources")
            return grant, previous, total
        evidence = Evidence(
            id=identity,
            tenant_id=c.scope.tenant_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            source_kind=TEST_COST_KIND,
            source=TEST_COST_SOURCE,
            request_id=str(identity),
            service_or_model_version=TEST_COST_VERSION,
            data_time=doc.closed_at,
            created_at=doc.closed_at,
            checksum=digest,
            verification_status="verified",
            verification_details=details,
            schema_version=1,
            actor_id=grant.context.principal_id,
            correlation_id=grant.context.correlation_id,
            trace_id=grant.context.trace_id,
        )
        session.add(evidence)
        await append_change(
            session,
            context=grant.context,
            metadata=MutationMetadata(
                action="model_call:test_cost_calculated",
                idempotency_key=f"test-cost:{identity}",
                request_digest=digest,
                policy_versions=grant.policy_versions,
            ),
            object_type="evidence",
            object_id=identity,
            object_version=1,
            result={
                "id": str(identity),
                "calculated_amount_cny": str(total),
                "actual_cost_status": "unknown",
                "checksum": digest,
            },
            before=None,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
        )
        await session.flush()
        return grant, evidence, total
