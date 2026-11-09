"""Verify closure and original unsent funds without granting another model execution."""

from gridcrew_application import (
    Action,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
    TaskService,
)
from gridcrew_application.model_call_identity import (
    model_call_key,
    model_operation_id,
    model_request_hash,
)
from gridcrew_contracts.model_preparation import read_model_preparation
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.model_budget import CEILINGS
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_accounts import PROFILE, SqlBoundModelBudgetAccounts
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetReservation,
    ModelBudgetReservationAccount,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_closed_task import closed_model_task
from gridcrew_persistence.models import ActivityOperation, Task


class SqlClosedTaskUnsentReleases:
    def __init__(
        self,
        authorization: AuthorizationService,
        tasks: TaskService,
        collector: AuthorizationSubject,
    ) -> None:
        self._authorization, self._tasks, self._collector = authorization, tasks, collector

    async def verify(self, session: AsyncSession, operation: ActivityOperation) -> BudgetGrant:
        subject = self._collector
        if operation.tenant_id != subject.tenant_id:
            raise AuthorizationDenied("Unsent release belongs to another tenant")
        current = await self._tasks.get_task(subject, operation.task_id)
        context, decision = await self._authorization.authorize(
            principal_id=subject.principal_id,
            actor_type=subject.actor_type,
            authentication_method=subject.authentication_method,
            tenant_id=subject.tenant_id,
            request=AuthorizationRequest(
                Action.EXECUTION_READ.value,
                "workflow_execution",
                current.id,
                ResourceScope(current.tenant_id, current.organization_id, current.workspace_id),
            ),
            resource=ResourceAttributes(
                current.owner_principal_id,
                current.execution.state if current.execution else "pending",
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
            or (current.tenant_id, current.id) != (operation.tenant_id, operation.task_id)
        ):
            raise AuthorizationDenied("Unsent release requires current scoped Task reads")
        tenant = operation.tenant_id
        await closed_model_task(session, tenant, operation.task_id)
        task = await session.get(Task, operation.task_id)
        call = await session.scalar(
            select(ModelCall).where(
                ModelCall.tenant_id == tenant, ModelCall.operation_id == operation.operation_id
            )
        )
        reservation = await session.scalar(
            select(ModelBudgetReservation).where(
                ModelBudgetReservation.tenant_id == tenant,
                ModelBudgetReservation.operation_id == operation.operation_id,
            )
        )
        if task is None or call is None or reservation is None:
            raise InvalidMutation("Unsent release has no complete original model operation")
        request = _request(call)
        c = request.context
        try:
            prepared = read_model_preparation(
                operation.external_receipt, estimated_inputs_enabled=True
            )
        except ValueError:
            raise InvalidMutation("Unsent release preparation is invalid") from None
        if (
            task.tenant_id != tenant
            or (task.organization_id, task.workspace_id, task.employee_release_id)
            != (current.organization_id, current.workspace_id, current.employee_release_id)
            or (c.owner_type, c.owner_id) != ("task", task.id)
            or (
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                c.release.object_id,
            )
            != (tenant, task.organization_id, task.workspace_id, task.employee_release_id)
            or (operation.operation_type, operation.target_type, operation.target_id)
            != ("model_call", "employee_release", task.employee_release_id)
            or operation.operation_id != model_operation_id(request)
            or call.call_key != model_call_key(request)
            or request.request_hash != model_request_hash(request)
            or (operation.request_hash, call.request_hash, reservation.request_hash)
            != (request.request_hash,) * 3
            or operation.result_digest != payload_checksum(prepared.model_dump(mode="json"))
            or (
                prepared.tenant_id,
                prepared.task_id,
                prepared.operation_id,
                prepared.request_hash,
                prepared.reservation_id,
                prepared.amount_cny,
            )
            != (
                tenant,
                task.id,
                operation.operation_id,
                request.request_hash,
                request.budget_reservation_id,
                reservation.amount,
            )
            or reservation.id != request.budget_reservation_id
            or reservation.state not in {"held", "released"}
            or reservation.sent_at is not None
            or call.state not in {"registered", "claimed"}
        ):
            raise InvalidMutation("Unsent release differs from its original unsent scope")
        # The ledger holds the original operation lock before this reader. A sender
        # must obtain that same lock and commit sent_at before any provider I/O.
        attempts = tuple(
            await session.scalars(
                select(ModelCallAttempt)
                .where(ModelCallAttempt.tenant_id == tenant, ModelCallAttempt.call_id == call.id)
                .limit(7)
            )
        )
        receipt = await session.scalar(
            select(ModelCallStoredReceipt)
            .where(
                ModelCallStoredReceipt.tenant_id == tenant,
                ModelCallStoredReceipt.call_id == call.id,
            )
            .limit(1)
        )
        if (
            len(attempts) > 6
            or call.attempt_count != len(attempts)
            or sorted(a.number for a in attempts) != list(range(1, len(attempts) + 1))
            or any(a.sent_at is not None or a.state != "claimed" for a in attempts)
            or receipt is not None
        ):
            raise InvalidMutation("A sent, unknown or received attempt cannot release as unsent")
        binding = await session.get(ModelBudgetTaskBinding, (tenant, task.id))
        if binding is None or (binding.tenant_id, binding.task_id, binding.profile_key) != (
            tenant,
            task.id,
            PROFILE,
        ):
            raise InvalidMutation("Unsent release has no original Task budget assignment")
        accounts = tuple(
            await session.scalars(
                select(ModelBudgetAccount)
                .join(
                    ModelBudgetReservationAccount,
                    (ModelBudgetReservationAccount.tenant_id == ModelBudgetAccount.tenant_id)
                    & (ModelBudgetReservationAccount.account_id == ModelBudgetAccount.id),
                )
                .where(
                    ModelBudgetReservationAccount.tenant_id == tenant,
                    ModelBudgetReservationAccount.reservation_id == reservation.id,
                )
                .order_by(ModelBudgetAccount.kind)
            )
        )
        SqlBoundModelBudgetAccounts._validate(
            accounts, task, binding.round_account_id, dict(CEILINGS)
        )
        return BudgetGrant(
            context,
            tuple(a.id for a in accounts),
            task.organization_id,
            task.workspace_id,
            decision.policy_versions,
        )
