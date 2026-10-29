"""Atomic single sandbox Task, budget assignment, provenance and original start intent."""

import hashlib
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    MutationMetadata,
    ResourceConflict,
    ResourceNotFound,
    TaskRecord,
    task_workflow_id,
)
from gridcrew_application.sandbox_tasks import SandboxTaskAuthorization, SandboxTaskSource
from gridcrew_contracts.assembly import AssetScopeContract, PayloadReference
from gridcrew_contracts.employee_assembly import AssemblyCandidateView
from gridcrew_contracts.sandbox_tasks import (
    SANDBOX_TASK_NAMESPACE,
    CreateSandboxTaskRequest,
    SandboxInputCopy,
    SandboxTaskBindingDocument,
    sandbox_round_identity,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from gridcrew_persistence.change_log import append_change, lock_idempotency, replay_result
from gridcrew_persistence.employee_publications import lock_publication_iam
from gridcrew_persistence.evaluation_case_inputs import SqlEvaluationActorReader
from gridcrew_persistence.evaluation_run_models import EvaluationCaseInput
from gridcrew_persistence.model_budget_accounts import PROFILE, policy_caps
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import Task, TaskInputArtifact, TemporalDispatchRecord
from gridcrew_persistence.sandbox_task_models import SandboxTaskBinding
from gridcrew_persistence.sandbox_task_sources import read_sandbox_task_binding
from gridcrew_persistence.tasks import _digest, _task_payload, _task_record


class SqlSandboxTasks:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self.sessions, self.authorization = sessions, authorization
        self.actors = SqlEvaluationActorReader(sessions)

    @classmethod
    def from_engine(
        cls, engine: AsyncEngine, authorization: AuthorizationService
    ) -> "SqlSandboxTasks":
        return cls(async_sessionmaker(engine, expire_on_commit=False), authorization)

    async def actor(
        self, subject: AuthorizationSubject, candidate: AssemblyCandidateView
    ) -> AuthorizationSubject:
        return await self.actors.actor(subject, candidate)

    async def original_goal(
        self, tenant: UUID, dataset: UUID, version: int, case_id: str
    ) -> PayloadReference:
        async with self.sessions() as session:
            row = await session.get(EvaluationCaseInput, (tenant, dataset, version, case_id))
            if row is None:
                raise ResourceNotFound("Sandbox case has no registered original Dataset input")
            return PayloadReference(
                artifact_id=row.artifact_id,
                artifact_version=row.artifact_version,
                checksum=row.checksum,
            )

    async def existing(
        self, tenant: UUID, task_id: UUID
    ) -> tuple[TaskRecord, SandboxTaskBindingDocument] | None:
        async with self.sessions() as session:
            task = await session.get(Task, task_id)
            if task is None:
                return None
            if task.tenant_id != tenant:
                raise ResourceNotFound("Sandbox Task is unavailable")
            doc = await read_sandbox_task_binding(session, task)
            return await _task_record(session, task), doc

    async def create(
        self,
        subject: AuthorizationSubject,
        task_id: UUID,
        request: CreateSandboxTaskRequest,
        source: SandboxTaskSource,
        copies: tuple[SandboxInputCopy, ...],
        authority: SandboxTaskAuthorization,
        key: str,
        verify_current: Callable[[], Awaitable[tuple[SandboxTaskSource, SandboxTaskAuthorization]]],
    ) -> TaskRecord:
        c, context = source.candidate, authority.context
        digest = payload_checksum(
            {"release_id": str(c.release_id), "request": request.model_dump(mode="json")}
        )
        metadata = MutationMetadata(
            "task:create", f"sandbox:{task_id}", digest, context.policy_versions, request.reason
        )
        async with self.sessions() as session, session.begin():
            await lock_idempotency(session, context, metadata)
            await lock_publication_iam(session, subject.tenant_id, subject.principal_id)
            replay = await replay_result(session, context, metadata, "task")
            existing = await session.get(Task, task_id)
            if existing is not None or replay is not None:
                if existing is None or replay is None:
                    raise IdempotencyConflict("Sandbox original atomic result is incomplete")
                doc = await read_sandbox_task_binding(session, existing)
                if (doc.request, doc.release_id, doc.requested_by, doc.copies) != (
                    request,
                    c.release_id,
                    subject.principal_id,
                    copies,
                ):
                    raise IdempotencyConflict("Sandbox key already binds different original inputs")
                return await _task_record(session, existing)
            pool = await session.scalar(
                select(ModelBudgetPool)
                .where(ModelBudgetPool.profile_key == PROFILE)
                .with_for_update()
            )
            if pool is None or pool.tenant_id != subject.tenant_id:
                raise ResourceNotFound("Sandbox requires the existing approved tenant funding pool")
            account_id = sandbox_round_identity(
                subject.tenant_id, c.release_id, request.budget_round_key
            )
            cap = policy_caps(authority.model_policy)["round"]
            account = await session.get(ModelBudgetAccount, account_id)
            if account is not None and (
                (account.tenant_id, account.profile_key, account.kind, account.bucket_key)
                != (subject.tenant_id, PROFILE, "round", f"sandbox:{account_id}")
                or not Decimal(0) < account.limit_amount <= cap
            ):
                raise InvalidMutation(
                    "Sandbox funding group differs from its exact candidate or policy"
                )
            current_source, current_authority = await verify_current()
            if (
                current_source != source
                or current_authority.model_policy != authority.model_policy
                or (current_authority.context.policy_versions != authority.context.policy_versions)
            ):
                raise ResourceConflict(
                    "Sandbox authority or original sources changed before commit"
                )
            now = await session.scalar(text("SELECT clock_timestamp()"))
            if not isinstance(now, datetime) or now.tzinfo is None:
                raise InvalidMutation("Sandbox Task creation requires aware database time")
            if account is None:
                session.add(
                    ModelBudgetAccount(
                        id=account_id,
                        tenant_id=subject.tenant_id,
                        profile_key=PROFILE,
                        kind="round",
                        bucket_key=f"sandbox:{account_id}",
                        limit_amount=cap,
                        held_amount=Decimal(0),
                        settled_amount=Decimal(0),
                    )
                )
                await session.flush()
            human = request.human_approval
            manifest = TaskAgentInputManifest(
                purpose="sandbox",
                employee_id=c.snapshot.employee_id,
                execution_principal_id=c.evaluation_principal_id,
                evaluation_context_id=c.evaluation_context_id,
                goal_input=copies[0].isolated,
                sources=tuple(copy.isolated for copy in copies[1:]),
                require_approval=source.require_approval,
                approver_principal_id=human.approver_principal_id if human else None,
                escalation_principal_id=human.escalation_principal_id if human else None,
            )
            doc = SandboxTaskBindingDocument(
                task_id=task_id,
                scope=AssetScopeContract(
                    tenant_id=subject.tenant_id,
                    organization_id=c.snapshot.scope.organization_id,
                    workspace_id=c.evaluation_workspace_id,
                ),
                release_id=c.release_id,
                release_version=c.snapshot.release_version,
                dependency_checksum=c.snapshot.dependency_checksum,
                employee_id=c.snapshot.employee_id,
                owner_principal_id=c.snapshot.employee.owner_principal_id,
                execution_principal_id=c.evaluation_principal_id,
                evaluation_context_id=c.evaluation_context_id,
                requested_by=subject.principal_id,
                idempotency_key_checksum=hashlib.sha256(key.encode()).hexdigest(),
                request_checksum=payload_checksum(request.model_dump(mode="json")),
                request=request,
                input_manifest=manifest,
                input_digest=payload_checksum(manifest.model_dump(mode="json")),
                copies=copies,
                goal=source.goal,
                risk_level="high" if source.require_approval else "low",
                round_account_id=account_id,
                created_at=now,
            )
            task = Task(
                id=task_id,
                tenant_id=subject.tenant_id,
                business_key=f"sandbox-{task_id.hex}",
                organization_id=doc.scope.organization_id,
                workspace_id=c.evaluation_workspace_id,
                requester_principal_id=subject.principal_id,
                owner_principal_id=doc.owner_principal_id,
                employee_release_id=c.release_id,
                goal=doc.goal,
                risk_level=doc.risk_level,
                input_manifest=manifest.model_dump(mode="json"),
                input_digest=doc.input_digest,
                created_at=now,
            )
            session.add(task)
            await session.flush()
            document = doc.model_dump(mode="json")
            checksum = payload_checksum(document)
            session.add(
                SandboxTaskBinding(
                    tenant_id=subject.tenant_id,
                    task_id=task_id,
                    employee_id=doc.employee_id,
                    release_id=c.release_id,
                    context_id=c.evaluation_context_id,
                    dataset_id=request.dataset.dataset_id,
                    dataset_version=request.dataset.version,
                    round_account_id=account_id,
                    request_checksum=doc.request_checksum,
                    document=document,
                    checksum=checksum,
                    created_at=now,
                )
            )
            session.add(
                ModelBudgetTaskBinding(
                    tenant_id=subject.tenant_id,
                    task_id=task_id,
                    profile_key=PROFILE,
                    round_account_id=account_id,
                    created_by=subject.principal_id,
                    created_at=now,
                )
            )
            for i, copy in enumerate(copies):
                ref = copy.isolated
                session.add(
                    TaskInputArtifact(
                        tenant_id=subject.tenant_id,
                        task_id=task_id,
                        artifact_id=ref.artifact_id,
                        artifact_version=ref.artifact_version,
                        input_role="primary" if i == 0 else "source",
                    )
                )
            command_id = uuid5(SANDBOX_TASK_NAMESPACE, f"{task_id}:start")
            w = c.snapshot.workflow
            payload: dict[str, object] = {
                "schema_version": 1,
                "command_id": str(command_id),
                "tenant_id": str(subject.tenant_id),
                "task_id": str(task_id),
                "workflow_id": task_workflow_id(subject.tenant_id, task_id),
                "workflow_type": w.type,
                "workflow_build_id": w.build_id,
                "workflow_contract_version": w.contract_version,
                "task_queue": "gridcrew.execution.workflow.v1",
                "actor_id": str(subject.principal_id),
                "organization_id": str(task.organization_id),
                "workspace_id": str(task.workspace_id),
                "release_id": str(c.release_id),
                "release_checksum": c.checksum,
                "input_digest": task.input_digest,
                "correlation_id": context.correlation_id,
                "trace_id": context.trace_id,
            }
            if context.trace_parent is not None:
                payload["trace_parent"] = context.trace_parent
            session.add(
                TemporalDispatchRecord(
                    id=uuid5(SANDBOX_TASK_NAMESPACE, f"{task_id}:dispatch"),
                    tenant_id=subject.tenant_id,
                    kind="start",
                    target_id=task_id,
                    command_id=command_id,
                    payload=payload,
                    payload_hash=_digest(payload),
                    actor_id=subject.principal_id,
                    expires_at=now + timedelta(hours=1),
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                )
            )
            await session.flush()
            record = await _task_record(session, task)
            await append_change(
                session,
                context=context,
                metadata=metadata,
                object_type="task",
                object_id=task_id,
                object_version=record.version,
                before=None,
                result={
                    **_task_payload(record),
                    "sandbox_binding_checksum": checksum,
                    "purpose": "sandbox",
                    "counts_toward_evaluation": False,
                },
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
            )
            await session.flush()
            await read_sandbox_task_binding(session, task)
            return record
