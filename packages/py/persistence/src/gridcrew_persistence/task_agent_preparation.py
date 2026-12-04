"""Build original bounded Task cognition inputs from authorized persisted facts.

Preparation is a fact, never permission to send a model request or execute a Tool.
The cognitive Activity still needs its independent native, egress and funding proofs.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import cast
from uuid import UUID, uuid5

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
from gridcrew_application.acceptance_decisions import (
    acceptance_contracts,
    acceptance_decision_validator,
)
from gridcrew_application.agent_decisions import agent_decision_validator
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.execution import BUILTIN_TASK_WORKFLOW, ExecutionFactService
from gridcrew_application.model_execution import (
    NativeTaskAgentRestoreVerifier,
    NativeTaskAgentResumeVerifier,
)
from gridcrew_application.model_input_exports import approved_model_payloads
from gridcrew_application.policy import Action
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_application.task_input_revisions import TaskModelInputRevisions
from gridcrew_contracts import PrepareTaskActivityResult, TaskWorkflowInput
from gridcrew_contracts.assembly import (
    AssetVersionContract,
    OutputContractReference,
    PayloadReference,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.execution import TaskRiskLevel
from gridcrew_contracts.gateways import GatewayExecutionContext, ModelCallInputs
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, ModelPolicyDefinition
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_agent_assignments import TaskAgentHumanAssignment
from gridcrew_contracts.task_agent_checkpoint import (
    TaskAgentRestoreDocument,
    task_agent_restore_checksum,
)
from gridcrew_contracts.task_agent_inputs import (
    TaskAgentInputManifest,
    TaskAgentPreparationDocument,
)
from gridcrew_contracts.task_agent_preparation_snapshot import TaskAgentPreparationSnapshot
from gridcrew_contracts.task_agent_resume import (
    TaskAgentResumeDocument,
    TaskAgentResumeRequest,
    task_agent_resume_checksum,
)
from gridcrew_contracts.task_agent_review_values import TaskAgentReviewInputSchema
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.release_use import ReleasePurpose
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.dispatch import _append_execution_event
from gridcrew_persistence.evaluation_request_inputs import (
    approved_evaluation_request,
    attach_evaluation_revision_sources,
    classify_task_model_input,
)
from gridcrew_persistence.model_budget_accounts import PROFILE, policy_caps
from gridcrew_persistence.model_budget_models import (
    ModelBudgetAccount,
    ModelBudgetPool,
    ModelBudgetTaskBinding,
)
from gridcrew_persistence.models import (
    ActivityOperation,
    ArtifactVersion,
    DigitalEmployee,
    EmployeeRelease,
    InputRevision,
    InputRevisionArtifact,
    Principal,
    Task,
    TaskInputArtifact,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_preparation_facts import (
    NAMESPACE as NAMESPACE,
)
from gridcrew_persistence.task_agent_preparation_facts import (
    OPERATION as OPERATION,
)
from gridcrew_persistence.task_agent_preparation_facts import (
    bootstrap_preparation_id,
    preparation_started_at,
    read_preparation,
    restore_preparation_operation_id,
)
from gridcrew_persistence.task_agent_preparation_facts import (
    preparation_operation_id as preparation_operation_id,
)
from gridcrew_persistence.task_agent_preparation_facts import (
    resume_preparation_operation_id as resume_preparation_operation_id,
)
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader


def _prepared_result(
    task: Task, release: EmployeeRelease, bootstrap: TaskAgentBootstrap, input_count: int
) -> PrepareTaskActivityResult:
    return PrepareTaskActivityResult(
        task_id=task.id,
        input_digest=bootstrap.inputs.context.input_digest,
        employee_release_checksum=release.checksum,
        input_count=input_count,
        requester_principal_id=task.requester_principal_id,
        approval_required=bootstrap.require_approval,
        risk_level=cast(TaskRiskLevel, task.risk_level),
        agent=bootstrap,
    )


def _capture_snapshot(
    operation: ActivityOperation | None,
    request: TaskWorkflowInput,
    result: PrepareTaskActivityResult,
) -> TaskAgentPreparationSnapshot | None:
    # Retrying an old applied operation must not rewrite its original receipt.
    if operation is not None and (
        not isinstance(operation.external_receipt, dict)
        or operation.external_receipt.get("native_snapshot") is None
    ):
        return None
    return TaskAgentPreparationSnapshot(request=request, result=result)


class SqlTaskAgentPreparer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        execution: ExecutionFactService,
        policies: RuntimePolicyService,
        artifacts: ArtifactService,
        *,
        native_resume: NativeTaskAgentResumeVerifier | None = None,
        native_restore: NativeTaskAgentRestoreVerifier | None = None,
        revisions: SqlTaskInputRevisionReader | None = None,
        output_contract: OutputContractReference | None = None,
    ) -> None:
        self._sessions, self._authorization, self._execution = sessions, authorization, execution
        self._policies, self._artifacts = policies, artifacts
        self._native_resume, self._revisions = native_resume, revisions
        self._native_restore = native_restore
        self._output_contract = output_contract or acceptance_decision_validator().contract
        if self._output_contract not in acceptance_contracts():
            raise ValueError("Task preparation output contract is not installed")

    async def _revision_sources(
        self,
        session: AsyncSession,
        task: Task,
        inputs: ModelCallInputs,
        revisions: TaskModelInputRevisions,
    ) -> None:
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        original = {manifest.goal_input, *manifest.sources}
        if not (set(revisions.accepted_artifacts) - original) or manifest.goal_input.checksum in {
            payload.checksum for payload in approved_model_payloads()
        }:
            return
        approved = await approved_evaluation_request(
            session, task.tenant_id, task.id, manifest.goal_input
        )
        if approved is None:
            raise InvalidMutation("Revised explicit request has no original evaluation binding")
        await attach_evaluation_revision_sources(session, inputs, approved, revisions)

    async def prepare_continued(
        self, request: TaskWorkflowInput, *, namespace: str, workflow_id: str, run_id: str
    ) -> PrepareTaskActivityResult:
        request = TaskWorkflowInput.model_validate(request.model_dump())
        if request.agent_continuation is None:
            raise InvalidMutation("Agent restoration requires its native continuation reference")
        return await self._prepare(
            request, namespace=namespace, workflow_id=workflow_id, run_id=run_id, restore=True
        )

    async def prepare_task(
        self, request: TaskWorkflowInput, *, namespace: str, workflow_id: str, run_id: str
    ) -> PrepareTaskActivityResult:
        return await self._prepare(
            request, namespace=namespace, workflow_id=workflow_id, run_id=run_id
        )

    async def prepare_revision(
        self, request: TaskAgentResumeRequest, *, namespace: str, workflow_id: str, run_id: str
    ) -> TaskAgentBootstrap:
        request = TaskAgentResumeRequest.model_validate(request.model_dump())
        result = await self._prepare(
            request.request,
            namespace=namespace,
            workflow_id=workflow_id,
            run_id=run_id,
            resume=request,
        )
        if result.agent is None:
            raise InvalidMutation("Revision preparation did not produce its exact cognition inputs")
        return result.agent

    @staticmethod
    def _resume_binding(
        chain: WorkflowExecutionChain, run: WorkflowExecutionRun
    ) -> ModelExecutionBinding:
        return ModelExecutionBinding(
            namespace=chain.namespace,
            workflow_id=chain.workflow_id,
            run_id=run.run_id,
            run_generation=chain.current_generation,
            workflow_type=chain.workflow_type,
            workflow_task_queue=chain.task_queue,
            workflow_build_id=run.worker_build_id,
        )

    async def _resume(
        self,
        session: AsyncSession,
        request: TaskWorkflowInput,
        resume: TaskAgentResumeRequest,
        task: Task,
        release: EmployeeRelease,
        subject: AuthorizationSubject,
        chain: WorkflowExecutionChain,
        run: WorkflowExecutionRun,
        now: datetime,
        *,
        original_references: tuple[PayloadReference, ...],
    ) -> PrepareTaskActivityResult:
        if not resume.resumed_at <= now < resume.deadline:
            raise InvalidMutation("Revision automatic time credit expired or has not started")
        old = resume.previous
        original, old_doc = await read_preparation(
            session, task, bootstrap_preparation_id(task, old)
        )
        old_sha = payload_checksum(old_doc.model_dump(mode="json"))
        if (
            (original.first_run_id, original.completed_run_id) != (run.run_id, run.run_id)
            or old_doc.bootstrap != old
            or resume.paused_at < preparation_started_at(old_doc)
        ):
            raise IdempotencyConflict("Resume cannot replace prior cognition inputs or time credit")
        # Read version metadata to construct refs. These rows grant no permission;
        # the shared actual validator rechecks every association and bytes below.
        links = (
            await session.scalars(
                select(InputRevisionArtifact)
                .join(
                    InputRevision,
                    (InputRevision.tenant_id == InputRevisionArtifact.tenant_id)
                    & (InputRevision.id == InputRevisionArtifact.input_revision_id),
                )
                .where(InputRevision.tenant_id == task.tenant_id, InputRevision.task_id == task.id)
                .limit(193)
            )
        ).all()
        if len(links) > 192:
            raise InvalidMutation("Input revision source reference limit exceeded")
        added: set[PayloadReference] = set()
        for link in links:
            version = await session.get(
                ArtifactVersion, (task.tenant_id, link.artifact_id, link.artifact_version)
            )
            if (
                version is None
                or version.storage_status != "available"
                or version.scan_status not in {"not_scanned", "clean"}
            ):
                raise InvalidMutation("Input revision source version is unavailable")
            added.add(
                PayloadReference(
                    artifact_id=version.artifact_id,
                    artifact_version=version.version,
                    checksum=version.checksum,
                )
            )
        refs = (
            *original_references,
            *sorted(
                added - set(original_references),
                key=lambda r: (str(r.artifact_id), r.artifact_version, r.checksum),
            ),
        )
        c = old.inputs.context
        inputs = ModelCallInputs.model_validate(
            {
                **old.inputs.model_dump(),
                "context": {
                    **c.model_dump(),
                    "input_revision": c.input_revision + 1,
                    "input_digest": resume.revision.input_digest,
                    "logical_step": f"input-plan-{c.input_revision + 1}",
                },
                "input_references": refs,
                "deadline": resume.deadline,
            }
        )
        assert self._revisions is not None and self._native_resume is not None
        facts = await self._revisions.read_for_preparation(session, subject, inputs)
        if facts.revisions[-1].revision_id != resume.revision.revision_id:
            raise InvalidMutation("Resume sources differ from the accepted Workflow input")
        await self._revision_sources(session, task, inputs, facts)
        latest_schema = facts.revisions[-1].schema
        if isinstance(latest_schema, TaskAgentReviewInputSchema):
            origin = latest_schema.origin
            if (
                resume.paused_at,
                resume.resumed_at,
                resume.remaining_microseconds,
                resume.deadline,
                resume.previous.inputs.deadline,
                self._resume_binding(chain, run),
            ) != (
                origin.paused_at,
                origin.resumed_at,
                origin.remaining_microseconds,
                origin.deadline,
                origin.original_deadline,
                origin.parent,
            ):
                raise InvalidMutation(
                    "Review preparation cannot replenish the original automatic credit"
                )
        identity = resume_preparation_operation_id(inputs)
        operation = await session.get(ActivityOperation, (task.tenant_id, identity))
        metadata_id: UUID | None = identity
        if operation is not None:
            _, prior = await read_preparation(session, task, identity)
            metadata_id = prior.bootstrap.preparation_operation_id
        bootstrap = TaskAgentBootstrap.model_validate(
            {
                **old.model_dump(),
                "inputs": inputs,
                "preparation_operation_id": metadata_id,
                "max_automatic_seconds": (resume.remaining_microseconds + 999_999) // 1_000_000,
            }
        )
        result = _prepared_result(task, release, bootstrap, len(refs))
        document = TaskAgentResumeDocument(
            request=resume,
            previous_preparation_checksum=old_sha,
            bootstrap=bootstrap,
            native_snapshot=_capture_snapshot(operation, request, result),
        )
        digest, request_sha = (
            payload_checksum(document.model_dump(mode="json")),
            task_agent_resume_checksum(resume),
        )
        if operation is not None and (
            operation.task_id,
            operation.operation_type,
            operation.target_type,
            operation.target_id,
            operation.state,
            operation.first_run_id,
            operation.completed_run_id,
            operation.request_hash,
            operation.result_digest,
            operation.external_receipt,
        ) != (
            task.id,
            "task_agent_resume",
            "employee_release",
            release.id,
            "applied",
            run.run_id,
            run.run_id,
            request_sha,
            digest,
            document.model_dump(mode="json"),
        ):
            raise IdempotencyConflict("Original resume preparation cannot be replaced or extended")
        await self._native_resume.verify(self._resume_binding(chain, run), resume)
        if operation is None:
            session.add(
                ActivityOperation(
                    tenant_id=task.tenant_id,
                    operation_id=identity,
                    task_id=task.id,
                    operation_type="task_agent_resume",
                    target_type="employee_release",
                    target_id=release.id,
                    request_hash=request_sha,
                    state="applied",
                    external_receipt=document.model_dump(mode="json"),
                    result_digest=digest,
                    first_run_id=run.run_id,
                    completed_run_id=run.run_id,
                    attempt_count=1,
                    outcome_verified_at=now,
                )
            )
        await _append_execution_event(
            session,
            tenant_id=task.tenant_id,
            task_id=task.id,
            namespace=chain.namespace,
            workflow_id=chain.workflow_id,
            run_id=run.run_id,
            state="validated",
            progress=15,
            source="workflow_activity",
            source_event_id=f"activity:resume-agent:{run.run_id}:{identity}",
            observed_at=now,
            actor_id=task.requester_principal_id,
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
            detail_code=None,
            run_sequence=request.projection_sequence,
        )
        return result

    async def _restore(
        self,
        session: AsyncSession,
        request: TaskWorkflowInput,
        task: Task,
        release: EmployeeRelease,
        subject: AuthorizationSubject,
        chain: WorkflowExecutionChain,
        run: WorkflowExecutionRun,
        now: datetime,
    ) -> PrepareTaskActivityResult:
        ref = request.agent_continuation
        assert ref is not None and self._native_restore is not None and self._revisions is not None
        original, document = await read_preparation(session, task, ref.preparation_operation_id)
        old = document.bootstrap
        c = old.inputs.context
        if (
            original.result_digest != ref.preparation_checksum
            or (c.release.checksum, c.release.version)
            != (release.checksum, release.release_version)
            or (original.first_run_id, original.completed_run_id)
            != (ref.parent_run_id, ref.parent_run_id)
            or (c.run_generation + 1, c.input_revision, c.input_digest, old.inputs.deadline)
            != (ref.run_generation, ref.input_revision, ref.input_digest, ref.deadline)
            or c.logical_step != f"input-plan-{c.input_revision}"
            or old.inputs.operation != "plan"
            or not preparation_started_at(document) <= now < ref.deadline
        ):
            raise IdempotencyConflict("Restoration differs from its immutable parent preparation")
        inputs = old.inputs.model_copy(
            update={"context": c.model_copy(update={"run_generation": ref.run_generation})}
        )
        facts = await self._revisions.read_for_preparation(session, subject, inputs)
        await self._revision_sources(session, task, inputs, facts)
        identity = restore_preparation_operation_id(inputs)
        bootstrap = TaskAgentBootstrap.model_validate(
            {**old.model_dump(), "inputs": inputs, "preparation_operation_id": identity}
        )
        operation = await session.get(ActivityOperation, (task.tenant_id, identity))
        started = now
        if operation is not None:
            _, previous = await read_preparation(session, task, identity)
            if not isinstance(previous, TaskAgentRestoreDocument):
                raise IdempotencyConflict("Restoration identity names a different preparation")
            started = previous.restored_at
        result = _prepared_result(task, release, bootstrap, len(inputs.input_references))
        restored = TaskAgentRestoreDocument(
            request=request,
            bootstrap=bootstrap,
            restored_at=started,
            native_snapshot=_capture_snapshot(operation, request, result),
        )
        digest, request_sha = (
            payload_checksum(restored.model_dump(mode="json")),
            task_agent_restore_checksum(request),
        )
        if operation is not None and (
            operation.first_run_id,
            operation.completed_run_id,
            operation.request_hash,
            operation.result_digest,
            operation.external_receipt,
        ) != (run.run_id, run.run_id, request_sha, digest, restored.model_dump(mode="json")):
            raise IdempotencyConflict(
                "Restoration cannot replace its original inputs or extend time credit"
            )
        await self._native_restore.verify(self._resume_binding(chain, run), request)
        if operation is None:
            session.add(
                ActivityOperation(
                    tenant_id=task.tenant_id,
                    operation_id=identity,
                    task_id=task.id,
                    operation_type="task_agent_restore",
                    target_type="employee_release",
                    target_id=release.id,
                    request_hash=request_sha,
                    state="applied",
                    external_receipt=restored.model_dump(mode="json"),
                    result_digest=digest,
                    first_run_id=run.run_id,
                    completed_run_id=run.run_id,
                    attempt_count=1,
                    outcome_verified_at=now,
                )
            )
        await _append_execution_event(
            session,
            tenant_id=task.tenant_id,
            task_id=task.id,
            namespace=chain.namespace,
            workflow_id=chain.workflow_id,
            run_id=run.run_id,
            state="validated",
            progress=20,
            source="workflow_activity",
            source_event_id=f"task-agent:restore:{identity}",
            observed_at=now,
            actor_id=task.requester_principal_id,
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
            detail_code=None,
            run_sequence=request.projection_sequence,
        )
        return result

    async def _prepare(
        self,
        request: TaskWorkflowInput,
        *,
        namespace: str,
        workflow_id: str,
        run_id: str,
        resume: TaskAgentResumeRequest | None = None,
        restore: bool = False,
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
            generation = request.run_generation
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
                .order_by(InputRevision.round.desc(), InputRevision.revision.desc())
                .limit(1)
            )
            if not restore and resume is None and revision is not None:
                raise InvalidMutation("Revised Task input requires its own controlled continuation")
            if restore:
                ref = request.agent_continuation
                if ref is None or self._native_restore is None or self._revisions is None:
                    raise InvalidMutation("Native Agent restoration is not configured")
                parent = await session.get(
                    WorkflowExecutionRun, (task.tenant_id, task.id, generation - 1)
                )
                if (
                    revision is None
                    or (revision.round + 1, revision.input_digest)
                    != (ref.input_revision, ref.input_digest)
                    or parent is None
                    or parent.run_id != ref.parent_run_id
                    or parent.close_status != "continued_as_new"
                    or parent.closed_at is None
                    or run.parent_run_id != parent.run_id
                ):
                    raise InvalidMutation(
                        "Agent restoration does not extend the current input and native parent"
                    )
                await self._native_restore.verify(self._resume_binding(chain, run), request)
            if resume is not None:
                if self._native_resume is None or self._revisions is None:
                    raise InvalidMutation("Native revision preparation is not configured")
                if (
                    resume.request != request
                    or resume.previous.inputs.context.run_generation != generation
                    or revision is None
                    or (
                        revision.id,
                        revision.request_id,
                        revision.round,
                        revision.revision,
                        revision.input_digest,
                        revision.submitted_by,
                    )
                    != (
                        resume.revision.revision_id,
                        resume.revision.request_id,
                        resume.revision.round,
                        resume.revision.revision,
                        resume.revision.input_digest,
                        resume.revision.submitted_by,
                    )
                ):
                    raise InvalidMutation("Resume is not the current accepted input revision")
                await self._native_resume.verify(self._resume_binding(chain, run), resume)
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
                task_id=task.id if manifest.purpose == "formal" else None,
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
                approved = await classify_task_model_input(
                    session, task.tenant_id, task.id, reference, source
                )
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
            if restore:
                return await self._restore(
                    session, request, task, release, subject, chain, run, now
                )
            if resume is not None:
                return await self._resume(
                    session,
                    request,
                    resume,
                    task,
                    release,
                    subject,
                    chain,
                    run,
                    now,
                    original_references=(manifest.goal_input, *manifest.sources),
                )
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
                try:
                    previous = TaskAgentPreparationDocument.model_validate(
                        operation.external_receipt
                    )
                except ValueError:
                    raise IdempotencyConflict(
                        "Original Task preparation document is invalid"
                    ) from None
                if operation.result_digest != payload_checksum(previous.model_dump(mode="json")):
                    raise IdempotencyConflict("Original Task preparation checksum differs")
            # The dispatcher recorded Temporal's start time for this exact run.
            # Preparation and clock skew must not extend its automatic execution window.
            started = previous.prepared_at if previous is not None else min(now, run.started_at)
            output_contract = (
                previous.bootstrap.inputs.output_contract
                if previous is not None
                else self._output_contract
            )
            if output_contract not in {
                agent_decision_validator().contract,
                *acceptance_contracts(),
            }:
                raise IdempotencyConflict("Original Task output contract is not installed")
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
                output_contract=output_contract,
                deadline=started + timedelta(seconds=autonomy.max_automatic_seconds),
                max_input_tokens=model.max_input_tokens,
                max_output_tokens=model.max_output_tokens,
            )
            bootstrap = TaskAgentBootstrap(
                inputs=inputs,
                preparation_operation_id=previous.bootstrap.preparation_operation_id
                if previous is not None
                else operation_id,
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
                human_approval=(
                    previous.bootstrap.human_approval
                    if previous is not None
                    else TaskAgentHumanAssignment(
                        approver_principal_id=manifest.approver_principal_id,
                        escalation_principal_id=manifest.escalation_principal_id,
                    )
                    if manifest.approver_principal_id is not None
                    else None
                ),
            )
            result = _prepared_result(task, release, bootstrap, len(expected))
            document = TaskAgentPreparationDocument(
                tenant_id=task.tenant_id,
                task_id=task.id,
                namespace=namespace,
                workflow_id=workflow_id,
                first_run_id=run_id,
                workflow_build_id=chain.worker_build_id,
                prepared_at=started,
                bootstrap=bootstrap,
                native_snapshot=_capture_snapshot(operation, request, result),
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
            return result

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
