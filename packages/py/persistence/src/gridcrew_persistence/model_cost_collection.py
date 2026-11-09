"""Bounded collection on the original ledger and Temporal closure projection.

This neither advances Tasks nor runs a scheduler. A caller invokes it after native
closure; an absent/stale projection keeps funds. All calculations use the original
ledger verifier and its current collector/usage/reference proofs.
"""

from uuid import UUID

from gridcrew_application import (
    Action,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
    TaskRecord,
    TaskService,
)
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_application.model_cost_collection import ClosedTaskTestCosts, ModelTestCostUnavailable
from gridcrew_contracts.model_preparation import (
    EstimatedModelPreparationDocument,
    read_model_preparation,
)
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.model_budget import SqlModelBudgetLedger
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_call_models import ModelCall
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_closed_task import closed_model_task
from gridcrew_persistence.models import ActivityOperation


class SqlClosedTaskTestCosts:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        tasks: TaskService,
        ledger: SqlModelBudgetLedger,
        *,
        enabled: bool = False,
        release_unsent: bool = False,
    ) -> None:
        self._sessions, self._authorization, self._tasks = sessions, authorization, tasks
        self._ledger, self._enabled = ledger, enabled
        self._release_unsent = release_unsent

    async def _require(self, subject: AuthorizationSubject, identity: UUID) -> TaskRecord:
        task = await self._tasks.get_task(subject, identity)
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EXECUTION_READ.value,
                "workflow_execution",
                identity,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(
                task.owner_principal_id, task.execution.state if task.execution else "pending"
            ),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or (context.tenant_id, context.principal_id, context.actor_type)
            != (subject.tenant_id, subject.principal_id, subject.actor_type)
            or (task.id, task.tenant_id) != (identity, subject.tenant_id)
        ):
            raise AuthorizationDenied("Closed Task cost collection requires current scoped reads")
        return task

    async def collect(self, subject: AuthorizationSubject, task_id: UUID) -> ClosedTaskTestCosts:
        if self._enabled is not True:
            raise InvalidMutation("Closed Task test cost collection is disabled")
        task = await self._require(subject, task_id)
        tenant = subject.tenant_id
        async with self._sessions() as session, session.begin():
            try:
                await closed_model_task(session, tenant, task_id)
            except ModelTestCostUnavailable:
                return ClosedTaskTestCosts(False)
            rows = tuple(
                (
                    await session.execute(
                        select(ModelCall, ActivityOperation, ModelBudgetReservation)
                        .join(
                            ActivityOperation,
                            (ActivityOperation.tenant_id == ModelCall.tenant_id)
                            & (ActivityOperation.operation_id == ModelCall.operation_id),
                        )
                        .outerjoin(
                            ModelBudgetReservation,
                            (ModelBudgetReservation.tenant_id == ModelCall.tenant_id)
                            & (ModelBudgetReservation.id == ModelCall.budget_reservation_id),
                        )
                        .where(ModelCall.tenant_id == tenant, ActivityOperation.task_id == task_id)
                        .order_by(ModelCall.id)
                        .limit(7)
                    )
                ).all()
            )
            if len(rows) > 6 or len({call.id for call, _, _ in rows}) != len(rows):
                raise InvalidMutation("Closed Task model call set exceeds its fixed bound")
            operations, releases, retained, legacy = [], [], 0, 0
            for call, operation, reservation in rows:
                request = _request(call)
                c = request.context
                try:
                    prepared = read_model_preparation(
                        operation.external_receipt, estimated_inputs_enabled=True
                    )
                except ValueError:
                    raise InvalidMutation("Closed Task original preparation is invalid") from None
                if (
                    c.owner_type != "task"
                    or c.owner_id != task_id
                    or request.request_hash != model_request_hash(request)
                    or (
                        c.scope.tenant_id,
                        c.scope.organization_id,
                        c.scope.workspace_id,
                        c.release.object_id,
                    )
                    != (tenant, task.organization_id, task.workspace_id, task.employee_release_id)
                    or (
                        call.tenant_id,
                        operation.tenant_id,
                        operation.task_id,
                        operation.operation_type,
                        operation.target_type,
                        operation.target_id,
                        call.operation_id,
                        operation.operation_id,
                        operation.request_hash,
                        call.request_hash,
                        call.call_key,
                    )
                    != (
                        tenant,
                        tenant,
                        task_id,
                        "model_call",
                        "employee_release",
                        c.release.object_id,
                        model_operation_id(request),
                        model_operation_id(request),
                        model_request_hash(request),
                        model_request_hash(request),
                        model_call_key(request),
                    )
                    or operation.result_digest != payload_checksum(prepared.model_dump(mode="json"))
                    or (
                        prepared.tenant_id,
                        prepared.task_id,
                        prepared.operation_id,
                        prepared.request_hash,
                        prepared.reservation_id,
                    )
                    != (
                        tenant,
                        task_id,
                        call.operation_id,
                        request.request_hash,
                        request.budget_reservation_id,
                    )
                    or reservation is None
                    or (
                        reservation.tenant_id,
                        reservation.id,
                        reservation.operation_id,
                        reservation.request_hash,
                        reservation.amount,
                    )
                    != (
                        tenant,
                        prepared.reservation_id,
                        call.operation_id,
                        request.request_hash,
                        prepared.amount_cny,
                    )
                ):
                    raise InvalidMutation(
                        "Closed Task cost sources differ from their original scope"
                    )
                if (
                    self._release_unsent is True
                    and reservation.sent_at is None
                    and reservation.state in {"held", "released"}
                ):
                    releases.append((call.operation_id, call.request_hash))
                elif not isinstance(prepared, EstimatedModelPreparationDocument):
                    legacy += 1
                elif reservation.sent_at is None:
                    retained += 1
                else:
                    operations.append((call.operation_id, call.request_hash))
        # Release the read/closure lock before the original ledger's advisory lock.
        calculated = 0
        released = 0
        for identity, digest in releases:
            if await self._require(subject, task_id) != task:
                raise InvalidMutation("Task changed while releasing its unsent funds")
            await self._ledger.release_unsent(tenant, identity, digest)
            released += 1
        for identity, digest in operations:
            if await self._require(subject, task_id) != task:
                raise InvalidMutation("Task changed while collecting its test cost")
            try:
                await self._ledger.record_test_cost(tenant, identity, digest)
            except ModelTestCostUnavailable:
                retained += 1
            else:
                calculated += 1
        if await self._require(subject, task_id) != task:
            raise InvalidMutation("Task changed while collecting its test cost")
        return ClosedTaskTestCosts(True, calculated, retained, legacy, released)
