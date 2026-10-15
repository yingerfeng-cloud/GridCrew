"""Build original bounded Task cognition inputs from authorized persisted facts.

Preparation is a fact, never permission to send a model request or execute a Tool.
The cognitive Activity still needs its independent native, egress and funding proofs.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import cast
from uuid import NAMESPACE_URL, UUID, uuid5

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.agent_decisions import agent_decision_validator
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.execution import BUILTIN_TASK_WORKFLOW, ExecutionFactService
from gridcrew_application.model_input_exports import classify_model_input
from gridcrew_application.policy import Action
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts import PrepareTaskActivityResult, TaskWorkflowInput
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.execution import TaskRiskLevel
from gridcrew_contracts.gateways import GatewayExecutionContext, ModelCallInputs
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, ModelPolicyDefinition
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_inputs import (
    TaskAgentInputManifest,
    TaskAgentPreparationDocument,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.release_use import ReleasePurpose
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.model_budget_accounts import PROFILE, policy_caps
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import (
    ActivityOperation,
    DigitalEmployee,
    EmployeeRelease,
    InputRevision,
    Principal,
    Task,
    TaskInputArtifact,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)

NAMESPACE = uuid5(NAMESPACE_URL, "gridcrew/task-agent/preparation/v1")
OPERATION = "task_agent_prepare"


def preparation_operation_id(task: Task) -> UUID:
    return uuid5(NAMESPACE, f"{task.tenant_id}:{task.id}:{task.input_digest}:initial-plan")


class SqlTaskAgentPreparer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        execution: ExecutionFactService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
    ) -> None:
        self._sessions, self._authorization, self._execution = sessions, authorization, execution
        self._policies, self._artifacts = policies, artifacts

    async def prepare_task(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> PrepareTaskActivityResult:
        async with self._sessions() as session, session.begin():
            # A stable preparation identity retains its original deadline across Activity
            # retries and replacement Workers. No model reservation is made here.
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"task-agent-prepare:{request.tenant_id}:{request.task_id}"},
            )
            task = await session.scalar(
                select(Task).where(Task.tenant_id == request.tenant_id, Task.id == request.task_id)
            )
            if task is None:
                raise ResourceNotFound("Task preparation source is unavailable")
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
            if payload_checksum(manifest.model_dump(mode="json")) != task.input_digest:
                raise InvalidMutation("Task Agent input manifest checksum differs")
            chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
            generation = request.continuation.run_generation if request.continuation else 1
            run = await session.get(WorkflowExecutionRun, (task.tenant_id, task.id, generation))
            if (
                chain is None
                or run is None
                or (
                    chain.tenant_id,
                    chain.task_id,
                    chain.namespace,
                    chain.workflow_id,
                    chain.current_run_id,
                    chain.current_generation,
                )
                != (task.tenant_id, task.id, namespace, workflow_id, run_id, generation)
                or (run.tenant_id, run.task_id, run.run_id, run.worker_build_id)
                != (task.tenant_id, task.id, run_id, chain.worker_build_id)
                or run.closed_at is not None
                or run.close_status is not None
            ):
                raise InvalidMutation("Task preparation requires its exact current unclosed run")
            revision = await session.scalar(
                select(InputRevision)
                .where(InputRevision.tenant_id == task.tenant_id, InputRevision.task_id == task.id)
                .limit(1)
            )
            if revision is not None:
                raise InvalidMutation("Revised Task input requires its own controlled continuation")
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == task.tenant_id,
                    EmployeeRelease.id == task.employee_release_id,
                )
            )
            employee = await session.scalar(
                select(DigitalEmployee).where(
                    DigitalEmployee.tenant_id == task.tenant_id,
                    DigitalEmployee.id == manifest.employee_id,
                )
            )
            if (
                release is None
                or employee is None
                or release.tenant_id != task.tenant_id
                or release.id != task.employee_release_id
                or release.source_kind != "assembly"
                or release.status != "executable"
                or employee.tenant_id != task.tenant_id
                or employee.id != manifest.employee_id
                or employee.status != "active"
                or release.digital_employee_id != employee.id
            ):
                raise InvalidMutation("Task preparation requires its exact assembled employee")
            snapshot = AssembledReleaseSnapshot.model_validate(release.snapshot)
            if (
                payload_checksum(snapshot.model_dump(mode="json")) != release.checksum
                or snapshot.employee_id != employee.id
                or snapshot.release_version != release.release_version
                or snapshot.scope.tenant_id != task.tenant_id
                or snapshot.scope.organization_id != task.organization_id
                or snapshot.scope.workspace_id not in {None, task.workspace_id}
                or snapshot.workflow.type != chain.workflow_type
                or snapshot.workflow.type != BUILTIN_TASK_WORKFLOW
                or snapshot.workflow.build_id != chain.worker_build_id
            ):
                raise InvalidMutation("Task preparation release or actual Workflow pin differs")
            await self._authorize_requester(session, task, request)
            actor = await session.get(Principal, manifest.execution_principal_id)
            if (
                actor is None
                or actor.id != manifest.execution_principal_id
                or actor.actor_type not in {"digital_employee", "service"}
            ):
                raise AuthorizationDenied("Task execution actor has no supported current identity")
            if manifest.purpose == "formal" and actor.id != employee.principal_id:
                raise AuthorizationDenied("Formal Task must use the employee's exact principal")
            subject = AuthorizationSubject(
                actor.id,
                ActorType(actor.actor_type),
                AuthenticationMethod.TRUSTED_SYSTEM,
                task.tenant_id,
                f"task-agent-prepare:{task.id}",
                request.correlation_id,
                request.trace_id,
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
                evaluation_context_id=manifest.evaluation_context_id,
            )
            if qualified.checksum != release.checksum:
                raise InvalidMutation("Task release changed during current qualification")
            model = await self._policy(
                subject, snapshot.content.model_policy, ModelPolicyDefinition
            )
            autonomy = await self._policy(
                subject, snapshot.content.autonomy_policy, AutonomyPolicyDefinition
            )
            assert isinstance(model, ModelPolicyDefinition)
            assert isinstance(autonomy, AutonomyPolicyDefinition)
            assert snapshot.content.model_policy is not None
            await self._budget_binding(session, task, model)
            expected = (
                (manifest.goal_input, "primary"),
                *((s, "source") for s in manifest.sources),
            )
            rows = (
                await session.scalars(
                    select(TaskInputArtifact).where(
                        TaskInputArtifact.tenant_id == task.tenant_id,
                        TaskInputArtifact.task_id == task.id,
                    )
                )
            ).all()
            if len(rows) != len(expected) or {
                (r.tenant_id, r.task_id, r.artifact_id, r.artifact_version, r.input_role)
                for r in rows
            } != {
                (task.tenant_id, task.id, r.artifact_id, r.artifact_version, role)
                for r, role in expected
            }:
                raise InvalidMutation(
                    "Task Artifact rows differ from the complete fixed input manifest"
                )
            for reference, role in expected:
                artifact = await self._artifacts.get_artifact(subject, reference.artifact_id)
                if (
                    artifact.tenant_id,
                    artifact.organization_id,
                    artifact.workspace_id,
                    artifact.status,
                ) != (task.tenant_id, task.organization_id, task.workspace_id, "active"):
                    raise InvalidMutation("Task input is not active in its exact execution scope")
                source = await self._artifacts.download(
                    subject, reference.artifact_id, reference.artifact_version
                )
                approved = classify_model_input(source)
                if reference.checksum != source.checksum or (
                    (
                        role == "primary"
                        and (approved.kind != "case_input" or approved.case_goal != task.goal)
                    )
                    or (role == "source" and approved.kind != "source_fixture")
                ):
                    raise InvalidMutation(
                        "Task input bytes or goal differ from the approved corpus"
                    )
            now = await session.scalar(text("SELECT clock_timestamp()"))
            if not isinstance(now, datetime) or now.tzinfo is None:
                raise InvalidMutation("Task preparation requires aware database time")
            operation_id = preparation_operation_id(task)
            operation = await session.get(ActivityOperation, (task.tenant_id, operation_id))
            previous = None
            if operation is not None:
                if (
                    operation.tenant_id,
                    operation.operation_id,
                    operation.task_id,
                    operation.operation_type,
                    operation.target_type,
                    operation.target_id,
                    operation.request_hash,
                    operation.state,
                    operation.first_run_id,
                    operation.completed_run_id,
                ) != (
                    task.tenant_id,
                    operation_id,
                    task.id,
                    OPERATION,
                    "employee_release",
                    release.id,
                    task.input_digest,
                    "applied",
                    run_id,
                    run_id,
                ) or operation.external_receipt is None:
                    raise IdempotencyConflict("Original Task preparation is unavailable or differs")
                previous = TaskAgentPreparationDocument.model_validate(operation.external_receipt)
                if operation.result_digest != payload_checksum(previous.model_dump(mode="json")):
                    raise IdempotencyConflict("Original Task preparation checksum differs")
            started = previous.prepared_at if previous is not None else now
            pin = AssetVersionContract(
                kind="employee_release",
                scope=snapshot.scope,
                object_id=release.id,
                version=release.release_version,
                checksum=release.checksum,
            )
            inputs = ModelCallInputs(
                context=GatewayExecutionContext(
                    scope=snapshot.scope.model_copy(update={"workspace_id": task.workspace_id}),
                    owner_type="task",
                    owner_id=task.id,
                    release=pin,
                    purpose=manifest.purpose,
                    input_revision=1,
                    input_digest=task.input_digest,
                    run_generation=generation,
                    logical_step="initial-plan",
                    actor_principal_id=subject.principal_id,
                    correlation_id=uuid5(NAMESPACE, f"{task.id}:{request.correlation_id}"),
                ),
                policy=snapshot.content.model_policy,
                operation="plan",
                input_references=(manifest.goal_input, *manifest.sources),
                output_contract=agent_decision_validator().contract,
                deadline=started + timedelta(seconds=autonomy.max_automatic_seconds),
                max_input_tokens=model.max_input_tokens,
                max_output_tokens=model.max_output_tokens,
            )
            bootstrap = TaskAgentBootstrap(
                inputs=inputs,
                capabilities=tuple(
                    n.descriptor.reference
                    for n in snapshot.dependency_manifest.nodes
                    if n.descriptor.reference.kind in {"skill", "tool"}
                ),
                max_steps=autonomy.max_steps,
                max_tool_operations=autonomy.max_tool_operations,
                max_automatic_seconds=autonomy.max_automatic_seconds,
                require_approval=manifest.require_approval
                or task.risk_level in {"high", "critical"},
            )
            document = TaskAgentPreparationDocument(
                tenant_id=task.tenant_id,
                task_id=task.id,
                namespace=namespace,
                workflow_id=workflow_id,
                first_run_id=run_id,
                workflow_build_id=chain.worker_build_id,
                prepared_at=started,
                bootstrap=bootstrap,
            )
            if now < started or now >= inputs.deadline:
                raise InvalidMutation("Original Task preparation automatic deadline expired")
            if previous is not None and previous != document:
                raise IdempotencyConflict(
                    "Task preparation cannot replace its original pinned facts"
                )
            if operation is None:
                session.add(
                    ActivityOperation(
                        tenant_id=task.tenant_id,
                        operation_id=operation_id,
                        task_id=task.id,
                        operation_type=OPERATION,
                        target_type="employee_release",
                        target_id=release.id,
                        request_hash=task.input_digest,
                        state="applied",
                        external_receipt=document.model_dump(mode="json"),
                        result_digest=payload_checksum(document.model_dump(mode="json")),
                        first_run_id=run_id,
                        completed_run_id=run_id,
                        attempt_count=1,
                        outcome_verified_at=now,
                    )
                )
            await _append_execution_event(
                session,
                tenant_id=task.tenant_id,
                task_id=task.id,
                namespace=namespace,
                workflow_id=workflow_id,
                run_id=run_id,
                state="validated",
                progress=15,
                source="workflow_activity",
                source_event_id=f"activity:prepare-agent:{run_id}:{task.id}",
                observed_at=now,
                actor_id=task.requester_principal_id,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
                detail_code=None,
                run_sequence=request.projection_sequence,
            )
            return PrepareTaskActivityResult(
                task_id=task.id,
                input_digest=task.input_digest,
                employee_release_checksum=release.checksum,
                input_count=len(expected),
                requester_principal_id=task.requester_principal_id,
                approval_required=bootstrap.require_approval,
                risk_level=cast(TaskRiskLevel, task.risk_level),
                agent=bootstrap,
            )

    async def _policy(
        self,
        subject: AuthorizationSubject,
        ref: AssetVersionContract | None,
        expected: type[ModelPolicyDefinition] | type[AutonomyPolicyDefinition],
    ) -> ModelPolicyDefinition | AutonomyPolicyDefinition:
        if ref is None:
            raise InvalidMutation("Task preparation requires its fixed runtime policies")
        parent = await self._policies.get_object(subject, AssetKind(ref.kind), ref.object_id)
        version = await self._policies.get_version(
            subject, AssetKind(ref.kind), ref.object_id, ref.version
        )
        p = version.snapshot
        if (
            parent.status != "active"
            or (p.kind, p.object_id, p.version, p.scope, version.checksum)
            != (ref.kind, ref.object_id, ref.version, ref.scope, ref.checksum)
            or not isinstance(p.definition, expected)
        ):
            raise InvalidMutation("Task preparation runtime policy is disabled or differs")
        return p.definition

    async def _authorize_requester(
        self, session: AsyncSession, task: Task, request: TaskWorkflowInput
    ) -> None:
        principal = await session.get(Principal, task.requester_principal_id)
        if principal is None or principal.actor_type not in {"human", "service"}:
            raise AuthorizationDenied("Task requester has no supported current identity")
        context, decision = await self._authorization.authorize(
            principal_id=principal.id,
            actor_type=ActorType(principal.actor_type),
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=task.tenant_id,
            request=AuthorizationRequest(
                Action.TASK_CREATE.value,
                "task",
                task.id,
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(task.owner_principal_id),
            source_fingerprint=f"task-agent-prepare:{task.id}",
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
        )
        if (
            context is None
            or not decision.allowed
            or (context.tenant_id, context.principal_id) != (task.tenant_id, principal.id)
        ):
            raise AuthorizationDenied("Task requester no longer has its scoped create permission")

    async def _budget_binding(
        self, session: AsyncSession, task: Task, policy: ModelPolicyDefinition
    ) -> None:
        pool = await session.get(ModelBudgetPool, PROFILE)
        binding = await session.get(ModelBudgetTaskBinding, (task.tenant_id, task.id))
        if (
            pool is None
            or pool.tenant_id != task.tenant_id
            or pool.profile_key != PROFILE
            or binding is None
            or (binding.tenant_id, binding.task_id, binding.profile_key)
            != (task.tenant_id, task.id, PROFILE)
        ):
            raise InvalidMutation("Task has no original approved funding-pool/round assignment")
        account = await session.get(ModelBudgetAccount, binding.round_account_id)
        if (
            account is None
            or (account.tenant_id, account.id, account.profile_key, account.kind)
            != (task.tenant_id, binding.round_account_id, PROFILE, "round")
            or not 0 < account.limit_amount <= policy_caps(policy)["round"]
        ):
            raise InvalidMutation("Task funding round is unavailable or exceeds its approved cap")
