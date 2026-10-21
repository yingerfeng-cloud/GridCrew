"""Current server authorization over concrete Tasks and frozen assembly policies.

Account allocation and provider receipt verification remain mandatory, separate ports.
There is no model HTTP route, provider I/O, automatic role grant or Task state change.
"""

from decimal import Decimal, localcontext
from typing import Protocol
from uuid import UUID

from gridcrew_application import (
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.authorization import AuthenticationMethod
from gridcrew_application.execution import ExecutionFactService
from gridcrew_application.model_egress_capture import record_model_policy
from gridcrew_application.policy import Action, AuthorizationService
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.release_use import ReleasePurpose
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_accounts import verify_sending_day
from gridcrew_persistence.model_budget_models import ModelBudgetAccount, ModelBudgetReservation
from gridcrew_persistence.models import (
    ActivityOperation,
    DigitalEmployee,
    EmployeeRelease,
    Evidence,
    Principal,
    Task,
)


class BudgetAccountAllocation(Protocol):
    async def bound_accounts(
        self,
        session: AsyncSession,
        operation: ActivityOperation,
        task: Task,
        policy: ModelPolicyDefinition,
    ) -> tuple[UUID, ...]: ...


class BudgetChargeVerification(Protocol):
    async def verified_charge(
        self,
        session: AsyncSession,
        reservation: ModelBudgetReservation,
        evidence: Evidence,
        amount: Decimal,
        *,
        additional: bool,
    ) -> BudgetGrant: ...


class SqlTaskModelBudgetAdmission:
    def __init__(
        self,
        authorization: AuthorizationService,
        execution: ExecutionFactService,
        policies: RuntimePolicyService,
        accounts: BudgetAccountAllocation,
        charges: BudgetChargeVerification,
    ) -> None:
        self._authorization, self._execution, self._policies = authorization, execution, policies
        self._accounts, self._charges = accounts, charges

    async def verify_operation(
        self, session: AsyncSession, operation: ActivityOperation
    ) -> BudgetGrant:
        task = await session.scalar(
            select(Task).where(Task.tenant_id == operation.tenant_id, Task.id == operation.task_id)
        )
        if (
            task is None
            or operation.target_id != task.employee_release_id
            or operation.operation_type != "model_call"
            or operation.target_type != "employee_release"
        ):
            raise InvalidMutation("Model budget operation is not bound to its concrete Task")
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == task.tenant_id,
                EmployeeRelease.id == task.employee_release_id,
            )
        )
        if release is None or release.source_kind != "assembly":
            raise AuthorizationDenied("Model use requires an assembled employee release")
        requester = await session.get(Principal, task.requester_principal_id)
        if requester is None or requester.actor_type not in {"human", "service"}:
            raise AuthorizationDenied("Task requester has no current supported identity")
        requester_context, request_decision = await self._authorization.authorize(
            principal_id=requester.id,
            actor_type=ActorType(requester.actor_type),
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=task.tenant_id,
            request=AuthorizationRequest(
                Action.TASK_CREATE.value,
                "task",
                task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(task.owner_principal_id),
            source_fingerprint=f"model-task:{operation.operation_id}",
            correlation_id=str(operation.operation_id),
            trace_id=operation.operation_id.hex,
        )
        if requester_context is None or not request_decision.allowed:
            raise AuthorizationDenied("Task requester no longer has the required scoped permission")
        employee = await session.scalar(
            select(DigitalEmployee).where(
                DigitalEmployee.tenant_id == task.tenant_id,
                DigitalEmployee.id == release.digital_employee_id,
            )
        )
        if employee is None:
            raise InvalidMutation("Task employee is unavailable")
        evaluation = await session.scalar(
            select(EmployeeEvaluationContext)
            .join(
                EmployeeReleaseEvaluationBinding,
                (EmployeeReleaseEvaluationBinding.tenant_id == EmployeeEvaluationContext.tenant_id)
                & (EmployeeReleaseEvaluationBinding.context_id == EmployeeEvaluationContext.id)
                & (
                    EmployeeReleaseEvaluationBinding.employee_id
                    == EmployeeEvaluationContext.employee_id
                ),
            )
            .where(
                EmployeeReleaseEvaluationBinding.tenant_id == task.tenant_id,
                EmployeeReleaseEvaluationBinding.release_id == release.id,
                EmployeeEvaluationContext.organization_id == task.organization_id,
                EmployeeEvaluationContext.workspace_id == task.workspace_id,
            )
        )
        try:
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        except ValueError:
            raise InvalidMutation("Model Task has no valid fixed execution purpose") from None
        if manifest.employee_id != employee.id:
            raise InvalidMutation("Model Task manifest belongs to another employee")
        if manifest.purpose == "formal":
            if evaluation is not None or manifest.execution_principal_id != employee.principal_id:
                raise AuthorizationDenied("Formal Task cannot borrow an isolated execution context")
            actor_id = employee.principal_id
        else:
            if evaluation is None or (
                manifest.execution_principal_id,
                manifest.evaluation_context_id,
            ) != (evaluation.principal_id, evaluation.id):
                raise AuthorizationDenied("Model Task has no exact original isolated context")
            actor_id = evaluation.principal_id
        actor = await session.get(Principal, actor_id)
        if actor is None or actor.actor_type not in {"digital_employee", "service"}:
            raise AuthorizationDenied("Model actor has no supported server identity")
        subject = AuthorizationSubject(
            actor.id,
            ActorType(actor.actor_type),
            AuthenticationMethod.TRUSTED_SYSTEM,
            task.tenant_id,
            f"model-operation:{operation.operation_id}",
            str(operation.operation_id),
            operation.operation_id.hex,
        )
        qualified = await self._execution.resolve_employee_release(
            subject,
            release.id,
            employee_id=employee.id,
            purpose=ReleasePurpose.FORMAL
            if manifest.purpose == "formal"
            else ReleasePurpose.EVALUATION,
            organization_id=task.organization_id,
            workspace_id=task.workspace_id,
            evaluation_context_id=evaluation.id if evaluation is not None else None,
            task_id=task.id if manifest.purpose == "formal" else None,
        )
        # Qualification checks immutable bytes, current dependencies, context and purpose.
        from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot

        try:
            snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
        except ValueError:
            raise InvalidMutation("Qualified assembly cannot be parsed") from None
        if (
            qualified.checksum != release.checksum
            or payload_checksum(snapshot.model_dump(mode="json")) != qualified.checksum
        ):
            raise InvalidMutation("Model release changed during qualification")
        ref = snapshot.content.model_policy
        if ref is None:
            raise InvalidMutation("Model policy is absent from the frozen assembly")
        parent = await self._policies.get_object(subject, AssetKind.MODEL_POLICY, ref.object_id)
        version = await self._policies.get_version(
            subject, AssetKind.MODEL_POLICY, ref.object_id, ref.version
        )
        policy = version.snapshot.definition
        if (
            parent.status != "active"
            or ref.schema_version != 1
            or version.checksum != ref.checksum
            or version.snapshot.scope != ref.scope
            or not isinstance(policy, ModelPolicyDefinition)
        ):
            raise AuthorizationDenied("Frozen model policy is disabled, damaged or incompatible")
        context, decision = await self._authorization.authorize(
            principal_id=actor.id,
            actor_type=ActorType(actor.actor_type),
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=task.tenant_id,
            request=AuthorizationRequest(
                Action.MODEL_POLICY_READ.value,
                "model_policy",
                ref.object_id,
                ResourceScope(task.tenant_id, ref.scope.organization_id, ref.scope.workspace_id),
            ),
            resource=ResourceAttributes(parent.owner_principal_id, parent.status),
            source_fingerprint=subject.source_fingerprint,
            correlation_id=subject.correlation_id,
            trace_id=subject.trace_id,
        )
        if context is None or not decision.allowed:
            raise AuthorizationDenied("Model policy is no longer readable by the operation actor")
        ids = await self._accounts.bound_accounts(session, operation, task, policy)
        if len(ids) != 4 or len(set(ids)) != 4:
            raise InvalidMutation("Server account allocation must bind all four dimensions")
        accounts = tuple(
            (
                await session.scalars(
                    select(ModelBudgetAccount).where(
                        ModelBudgetAccount.tenant_id == task.tenant_id,
                        ModelBudgetAccount.id.in_(ids),
                    )
                )
            ).all()
        )
        with localcontext() as precision:
            precision.prec = 50
            caps = {
                name: Decimal(getattr(policy.budgets, name)) / Decimal(policy.budgets.scale)
                for name in ("total", "daily", "round", "task")
            }
        if (
            len(accounts) != 4
            or {a.kind for a in accounts} != set(caps)
            or any(a.limit_amount > caps[a.kind] for a in accounts)
        ):
            raise InvalidMutation("Allocated accounts exceed the fixed model policy limits")
        record_model_policy(operation.request_hash, version.snapshot, parent.status)
        return BudgetGrant(
            context,
            ids,
            task.organization_id,
            task.workspace_id,
            tuple(sorted(set((*request_decision.policy_versions, *decision.policy_versions)))),
            policy.max_model_calls,
            (policy.primary_target, policy.fallback_target),
            ref,
            policy,
        )

    async def verify_charge(
        self,
        session: AsyncSession,
        reservation: ModelBudgetReservation,
        evidence: Evidence,
        amount: Decimal,
        *,
        additional: bool,
    ) -> BudgetGrant:
        # Collecting a receipt does not reapply a cancelled Task's execution permission.
        return await self._charges.verified_charge(
            session, reservation, evidence, amount, additional=additional
        )

    async def verify_sending_day(self, session: AsyncSession, grant: BudgetGrant) -> None:
        await verify_sending_day(session, grant.context.tenant_id, grant.account_ids)
