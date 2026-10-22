"""Current IAM and the original four-dimensional funding accounts for diagnostic Tasks."""

from dataclasses import dataclass
from decimal import Decimal

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.policy import Action
from gridcrew_config.model_calibration import CalibrationSwitch
from gridcrew_contracts.model_calibration import CALIBRATION_OPERATION, CalibrationPlan
from gridcrew_contracts.runtime_policies import BudgetLimits, ModelPolicyDefinition
from gridcrew_domain import ActorType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_budget_accounts import SqlBoundModelBudgetAccounts
from gridcrew_persistence.model_budget_models import ModelBudgetReservation
from gridcrew_persistence.model_calibration_models import ModelCalibrationRun, ModelCalibrationTask
from gridcrew_persistence.models import (
    ActivityOperation,
    DigitalEmployee,
    EmployeeRelease,
    Evidence,
    Position,
    Task,
    Workspace,
)

CALIBRATION_POLICY = ModelPolicyDefinition(
    name="M3 bounded diagnostic funding",
    budgets=BudgetLimits(round=2_000_000),
    max_output_tokens=64,
    max_model_calls=4,
)


@dataclass(frozen=True, slots=True)
class CalibrationAuthorityGrant:
    requester: ActorContext
    executor: ActorContext
    collector: ActorContext
    policy_versions: tuple[str, ...]


class CalibrationAuthority:
    def __init__(
        self,
        authorization: AuthorizationService,
        switch: CalibrationSwitch,
        executor: AuthorizationSubject,
        collector: AuthorizationSubject,
        *,
        environment: str,
    ) -> None:
        if environment not in {"development", "test"}:
            raise ValueError("calibration.acceptance_environment_required")
        if any(
            s.actor_type is not ActorType.SERVICE
            or s.authentication_method is not AuthenticationMethod.TRUSTED_SYSTEM
            for s in (executor, collector)
        ):
            raise ValueError("calibration.trusted_service_bindings_required")
        self.authorization, self.switch = authorization, switch
        self.executor, self.collector, self.environment = executor, collector, environment

    async def require(
        self,
        session: AsyncSession,
        plan: CalibrationPlan,
        *,
        sending: bool = True,
    ) -> CalibrationAuthorityGrant:
        if sending:
            self.switch.require(plan.run_id, plan.checksum, plan.created_at, plan.expires_at)
        if (
            self.executor.tenant_id,
            self.collector.tenant_id,
            self.executor.principal_id,
            self.collector.principal_id,
        ) != (
            plan.tenant_id,
            plan.tenant_id,
            plan.executor_principal_id,
            plan.collector_principal_id,
        ):
            raise AuthorizationDenied("calibration.exact_service_scope_required")
        workspace = await session.scalar(
            select(Workspace).where(
                Workspace.tenant_id == plan.tenant_id,
                Workspace.id == plan.workspace_id,
            )
        )
        if workspace is None or (workspace.organization_id, workspace.status) != (
            plan.organization_id,
            "active",
        ):
            raise AuthorizationDenied("calibration.active_original_workspace_required")
        scope = ResourceScope(plan.tenant_id, plan.organization_id, plan.workspace_id)
        requester = AuthorizationSubject(
            plan.requester_principal_id,
            ActorType.HUMAN,
            AuthenticationMethod.TRUSTED_SYSTEM,
            plan.tenant_id,
            "internal:calibration-requester",
            str(plan.run_id),
            plan.run_id.hex,
        )
        contexts: list[ActorContext] = []
        versions: set[str] = set()
        for subject, actions in (
            (requester, (Action.MODEL_POLICY_MANAGE, Action.TASK_CREATE, Action.EXECUTION_OPERATE)),
            (self.executor, (Action.MODEL_POLICY_READ, Action.TASK_READ, Action.EXECUTION_OPERATE)),
            (self.collector, (Action.EVIDENCE_CREATE, Action.EVIDENCE_READ, Action.EXECUTION_READ)),
        ):
            context = None
            for action in actions:
                context, decision = await self.authorization.authorize(
                    principal_id=subject.principal_id,
                    actor_type=subject.actor_type,
                    authentication_method=subject.authentication_method,
                    tenant_id=plan.tenant_id,
                    request=AuthorizationRequest(
                        action.value, "model_calibration", plan.run_id, scope
                    ),
                    resource=ResourceAttributes(plan.requester_principal_id, "active"),
                    source_fingerprint="internal:model-calibration",
                    correlation_id=str(plan.run_id),
                    trace_id=plan.run_id.hex,
                )
                if (
                    context is None
                    or not decision.allowed
                    or (
                        context.tenant_id,
                        context.principal_id,
                        context.actor_type,
                    )
                    != (plan.tenant_id, subject.principal_id, subject.actor_type)
                ):
                    raise AuthorizationDenied("calibration.current_scoped_permission_required")
                versions.update(decision.policy_versions)
            assert context is not None
            contexts.append(context)
        for task in plan.tasks:
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == plan.tenant_id,
                    EmployeeRelease.id == task.employee_release_id,
                )
            )
            if release is None or release.status != "executable":
                raise AuthorizationDenied("calibration.existing_release_association_required")
            employee = await session.scalar(
                select(DigitalEmployee).where(
                    DigitalEmployee.tenant_id == plan.tenant_id,
                    DigitalEmployee.id == release.digital_employee_id,
                )
            )
            position = (
                await session.scalar(
                    select(Position).where(
                        Position.tenant_id == plan.tenant_id,
                        Position.id == employee.position_id,
                    )
                )
                if employee is not None
                else None
            )
            if (
                employee is None
                or employee.status != "active"
                or position is None
                or position.status != "active"
                or position.organization_id != plan.organization_id
            ):
                raise AuthorizationDenied("calibration.original_employee_organization_required")
            for subject in (requester, self.executor):
                context, decision = await self.authorization.authorize(
                    principal_id=subject.principal_id,
                    actor_type=subject.actor_type,
                    authentication_method=subject.authentication_method,
                    tenant_id=plan.tenant_id,
                    request=AuthorizationRequest(
                        Action.EMPLOYEE_RELEASE_READ.value, "employee_release", release.id, scope
                    ),
                    resource=ResourceAttributes(employee.owner_principal_id, release.status),
                    source_fingerprint="internal:calibration-release-association",
                    correlation_id=str(plan.run_id),
                    trace_id=plan.run_id.hex,
                )
                if context is None or not decision.allowed:
                    raise AuthorizationDenied("calibration.release_read_permission_required")
                versions.update(decision.policy_versions)
        return CalibrationAuthorityGrant(
            contexts[0], contexts[1], contexts[2], tuple(sorted(versions))
        )

    async def capture(self, plan: CalibrationPlan) -> ActorContext:
        """Late receipts remain capturable after requester revocation or run expiry."""
        subject = self.collector
        if (subject.tenant_id, subject.principal_id) != (
            plan.tenant_id,
            plan.collector_principal_id,
        ):
            raise AuthorizationDenied("calibration.original_collector_required")
        context = None
        for action in (Action.EVIDENCE_CREATE, Action.EXECUTION_READ):
            context, decision = await self.authorization.authorize(
                principal_id=subject.principal_id,
                actor_type=subject.actor_type,
                authentication_method=subject.authentication_method,
                tenant_id=plan.tenant_id,
                request=AuthorizationRequest(
                    action.value,
                    "model_calibration",
                    plan.run_id,
                    ResourceScope(plan.tenant_id, plan.organization_id, plan.workspace_id),
                ),
                resource=ResourceAttributes(plan.requester_principal_id),
                source_fingerprint="internal:calibration-capture",
                correlation_id=str(plan.run_id),
                trace_id=plan.run_id.hex,
            )
            if context is None or not decision.allowed:
                raise AuthorizationDenied("calibration.current_collector_permission_required")
        assert context is not None
        return context


def original_calibration_plan(row: ModelCalibrationRun | None) -> CalibrationPlan:
    if row is None:
        raise InvalidMutation("calibration.original_plan_missing")
    plan = CalibrationPlan.model_validate(row.document)
    if (plan.tenant_id, plan.run_id, plan.checksum) != (row.tenant_id, row.run_id, row.checksum):
        raise InvalidMutation("calibration.original_plan_changed")
    return plan


class SqlCalibrationBudgetAdmission:
    def __init__(self, authority: CalibrationAuthority) -> None:
        self.authority = authority

    async def verify_operation(
        self,
        session: AsyncSession,
        operation: ActivityOperation,
    ) -> BudgetGrant:
        binding = await session.get(ModelCalibrationTask, (operation.tenant_id, operation.task_id))
        if binding is None or (
            operation.operation_type,
            operation.target_type,
            operation.target_id,
        ) != (
            CALIBRATION_OPERATION,
            "task",
            operation.task_id,
        ):
            raise InvalidMutation("calibration.concrete_budget_purpose_required")
        plan = original_calibration_plan(
            await session.get(
                ModelCalibrationRun,
                (binding.tenant_id, binding.run_id),
            )
        )
        if operation.request_hash != plan.checksum:
            raise InvalidMutation("calibration.budget_plan_changed")
        grant = await self.authority.require(session, plan)
        task = await session.scalar(
            select(Task).where(
                Task.tenant_id == operation.tenant_id,
                Task.id == operation.task_id,
            )
        )
        entry = next((t for t in plan.tasks if t.task_id == operation.task_id), None)
        if (
            task is None
            or entry is None
            or binding.target_key != entry.target.target_key
            or (
                task.organization_id,
                task.workspace_id,
                task.employee_release_id,
                task.requester_principal_id,
                task.owner_principal_id,
                task.input_digest,
            )
            != (
                plan.organization_id,
                plan.workspace_id,
                entry.employee_release_id,
                plan.requester_principal_id,
                plan.requester_principal_id,
                plan.checksum,
            )
        ):
            raise InvalidMutation("calibration.original_task_scope_changed")
        if task.input_manifest != {
            "profile": plan.profile,
            "plan_checksum": plan.checksum,
            "run_id": str(plan.run_id),
            "target_key": entry.target.target_key,
        }:
            raise InvalidMutation("calibration.original_task_manifest_changed")
        accounts = await SqlBoundModelBudgetAccounts().bound_accounts(
            session,
            operation,
            task,
            CALIBRATION_POLICY,
        )
        return BudgetGrant(
            grant.requester,
            accounts,
            plan.organization_id,
            plan.workspace_id,
            grant.policy_versions,
            4,
            (entry.target.target_key,),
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
        # There is no provider bill in a calibration inference reply. Retain the original hold.
        raise InvalidMutation("calibration.verified_billing_source_required")
