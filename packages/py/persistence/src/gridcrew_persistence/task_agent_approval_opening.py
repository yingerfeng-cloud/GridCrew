"""Prepare immutable approval subjects from real checked Task sources.

No ApprovalRound/decision, wait, execution grant, model/Tool call or Task transition
is created. The original approval kernel consumes the resulting reference later.
"""

from datetime import UTC, datetime, timedelta
from typing import cast
from uuid import uuid4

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
from gridcrew_application.model_execution import NativeTaskAgentApprovalOpenVerifier
from gridcrew_application.policy import Action
from gridcrew_application.registry import RegistryService
from gridcrew_application.task_agent_approvals import (
    TaskAgentApprovalPreviewReader,
    prepare_task_agent_approval_subject,
)
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest
from gridcrew_contracts.task_agent_approval import (
    Risk,
    TaskAgentApprovalDocument,
    TaskAgentApprovalOpenRequest,
    TaskAgentApprovalReference,
    task_agent_approval_open_checksum,
    task_agent_approval_subject_checksum,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.input_activities import _latest_revision
from gridcrew_persistence.model_execution import _binding
from gridcrew_persistence.models import (
    ActivityOperation,
    Approval,
    ApprovalDecision,
    ApprovalRound,
    AuditEvent,
    EmployeeRelease,
    OutboxEvent,
    Principal,
    Task,
)
from gridcrew_persistence.task_agent_approval_identity import (
    NAMESPACE as NAMESPACE,
)
from gridcrew_persistence.task_agent_approval_identity import (
    OPERATION as OPERATION,
)
from gridcrew_persistence.task_agent_approval_identity import (
    task_agent_approval_id as task_agent_approval_id,
)
from gridcrew_persistence.task_agent_approval_identity import (
    task_agent_approval_operation_id as task_agent_approval_operation_id,
)
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader


class _ApprovalPlanProof:
    def __init__(
        self, native: NativeTaskAgentApprovalOpenVerifier, frame: TaskAgentApprovalOpenRequest
    ) -> None:
        self.native, self.frame = native, frame

    async def verify(
        self, binding: ModelExecutionBinding, request: TaskAgentDecisionRequest
    ) -> None:
        if request != self.frame.decision:
            raise InvalidMutation("Approval preparation differs from its original decision frame")
        await self.native.verify(binding, self.frame)


async def authorize_agent_approval_assignment(
    authorization: AuthorizationService,
    session: AsyncSession,
    task: Task,
    request: TaskAgentApprovalOpenRequest,
) -> tuple[AuthorizationSubject, tuple[str, ...]]:
    c = request.decision.inputs.context
    manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
    if (
        (
            manifest.execution_principal_id,
            manifest.approver_principal_id,
            manifest.escalation_principal_id,
        )
        != (
            c.actor_principal_id,
            request.approver_principal_id,
            request.escalation_principal_id,
        )
        or payload_checksum(manifest.model_dump(mode="json")) != task.input_digest
        or request.approver_principal_id == task.requester_principal_id
        or request.escalation_principal_id == task.requester_principal_id
    ):
        raise InvalidMutation(
            "Approval assignment differs from original independent Task identities"
        )
    identities = [
        (c.actor_principal_id, Action.EXECUTION_OPERATE, None),
        (request.approver_principal_id, Action.APPROVAL_DECIDE, ActorType.HUMAN),
    ]
    if request.escalation_principal_id is not None:
        identities.append(
            (request.escalation_principal_id, Action.APPROVAL_DECIDE, ActorType.HUMAN)
        )
    versions: set[str] = set()
    execution_type = None
    for identity, action, required_type in identities:
        row = await session.scalar(select(Principal).where(Principal.id == identity))
        if (
            row is None
            or row.status != "active"
            or (
                row.actor_type not in {"service", "digital_employee"}
                if required_type is None
                else row.actor_type != "human"
            )
        ):
            raise AuthorizationDenied("Approval preparation identity is unavailable")
        kind = ActorType(row.actor_type)
        if required_type is None:
            execution_type = kind
        context, auth = await authorization.authorize(
            principal_id=row.id,
            actor_type=kind,
            authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
            tenant_id=task.tenant_id,
            request=AuthorizationRequest(
                action.value,
                "workflow_execution" if required_type is None else "approval",
                task.id if required_type is None else task_agent_approval_id(request),
                ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
            ),
            resource=ResourceAttributes(task.owner_principal_id),
            source_fingerprint="internal:agent-approval-preparation",
            correlation_id=request.correlation_id,
            trace_id=request.trace_id,
        )
        if (
            context is None
            or not auth.allowed
            or (context.tenant_id, context.principal_id, context.actor_type)
            != (task.tenant_id, row.id, kind)
        ):
            raise AuthorizationDenied(
                "Current execution and assigned approval permission are required"
            )
        versions.update(auth.policy_versions)
    assert execution_type is not None
    return AuthorizationSubject(
        c.actor_principal_id,
        execution_type,
        AuthenticationMethod.TRUSTED_SYSTEM,
        task.tenant_id,
        "internal:agent-approval-preparation",
        request.correlation_id,
        request.trace_id,
    ), tuple(sorted(versions))


class SqlTaskAgentApprovalPreparer:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        plans: SqlTaskAgentPlanReader,
        native: NativeTaskAgentApprovalOpenVerifier,
        authorization: AuthorizationService,
        registry: RegistryService,
        previews: TaskAgentApprovalPreviewReader | None = None,
    ) -> None:
        self.sessions, self.plans, self.native = sessions, plans, native
        self.authorization, self.registry = authorization, registry
        self.previews = previews

    async def _authorize(
        self, session: AsyncSession, task: Task, request: TaskAgentApprovalOpenRequest
    ) -> tuple[AuthorizationSubject, tuple[str, ...]]:
        return await authorize_agent_approval_assignment(self.authorization, session, task, request)

    async def prepare(self, request: TaskAgentApprovalOpenRequest) -> TaskAgentApprovalReference:
        request = TaskAgentApprovalOpenRequest.model_validate(request.model_dump())
        async with self.sessions() as preflight:
            task = await preflight.scalar(
                select(Task).where(
                    Task.tenant_id == request.decision.tenant_id,
                    Task.id == request.decision.task_id,
                )
            )
            if task is None:
                raise ResourceNotFound("Approval preparation Task is unavailable")
            binding = await _binding(preflight, task, request.decision.inputs, "reuse")
            await self._authorize(preflight, task, request)
            await self.native.verify(binding, request)
        reader = self.plans.with_native(_ApprovalPlanProof(self.native, request))
        # Original model/response/input Evidence and current policies are rechecked.
        plan, checked = await reader.read_checked(request.decision)
        c = request.decision.inputs.context
        identity, approval_id = (
            task_agent_approval_operation_id(request),
            task_agent_approval_id(request),
        )
        async with self.sessions() as session, session.begin():
            await session.execute(
                text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
                {"key": f"task-agent-approval:{c.scope.tenant_id}:{c.owner_id}"},
            )
            task = await session.scalar(
                select(Task)
                .where(Task.tenant_id == c.scope.tenant_id, Task.id == c.owner_id)
                .with_for_update()
            )
            if task is None:
                raise ResourceNotFound("Approval preparation Task is unavailable")
            binding = await _binding(session, task, request.decision.inputs, "reuse")
            subject, policies = await self._authorize(session, task, request)
            release = await session.scalar(
                select(EmployeeRelease).where(
                    EmployeeRelease.tenant_id == task.tenant_id,
                    EmployeeRelease.id == task.employee_release_id,
                )
            )
            if (
                release is None
                or release.source_kind != "assembly"
                or release.status != "executable"
            ):
                raise InvalidMutation("Approval preparation requires its actual assembled release")
            body = AssembledReleaseSnapshot.model_validate(release.snapshot)
            if (body.workflow.type, body.workflow.build_id) != (
                binding.workflow_type,
                binding.workflow_build_id,
            ):
                raise InvalidMutation(
                    "Approval preparation does not match the original Workflow build"
                )
            if (release.id, release.release_version, release.checksum) != (
                c.release.object_id,
                c.release.version,
                c.release.checksum,
            ):
                raise InvalidMutation("Approval release differs from its original fixed source")
            revision = await _latest_revision(session, task)
            if (c.input_revision, c.input_digest) != (
                (revision.round + 1, revision.input_digest)
                if revision is not None
                else (1, task.input_digest)
            ):
                raise InvalidMutation("Approval preparation is not for the current accepted input")
            # Round advancement belongs to the existing approval kernel, never SQL polling.
            if request.round > 1:
                prior = await session.scalar(
                    select(ApprovalRound).where(
                        ApprovalRound.tenant_id == task.tenant_id,
                        ApprovalRound.approval_id == approval_id,
                        ApprovalRound.round == request.round - 1,
                    )
                )
                owner = await session.scalar(
                    select(Approval).where(
                        Approval.tenant_id == task.tenant_id, Approval.id == approval_id
                    )
                )
                winner = await session.scalar(
                    select(ApprovalDecision).where(
                        ApprovalDecision.tenant_id == task.tenant_id,
                        ApprovalDecision.approval_id == approval_id,
                        ApprovalDecision.round == request.round - 1,
                    )
                )
                if (
                    prior is None
                    or owner is None
                    or owner.task_id != task.id
                    or owner.approval_type != "agent_plan"
                    or winner is None
                    or winner.decision not in {"changes_requested", "timed_out"}
                ):
                    raise InvalidMutation(
                        "Approval preparation has no previous controlled round outcome"
                    )
            proposal, arguments = await prepare_task_agent_approval_subject(
                request,
                plan,
                checked,
                body,
                self.registry,
                subject,
                task_risk_level=cast(Risk, task.risk_level),
                require_approval=TaskAgentInputManifest.model_validate(
                    task.input_manifest
                ).require_approval,
                input_revision_id=revision.id if revision is not None else None,
                previews=self.previews,
            )
            now = datetime.now(UTC)
            if not now < request.deadline_at <= now + timedelta(days=1):
                raise InvalidMutation("Approval preparation exceeds its bounded human deadline")
            operation = await session.get(ActivityOperation, (task.tenant_id, identity))
            prepared_at = now
            if operation is not None:
                try:
                    old = TaskAgentApprovalDocument.model_validate(operation.external_receipt)
                except ValueError:
                    raise IdempotencyConflict(
                        "Original approval preparation document is invalid"
                    ) from None
                prepared_at = old.prepared_at
            document = TaskAgentApprovalDocument(
                request=request,
                subject=proposal,
                parameters=arguments,
                binding=binding,
                prepared_at=prepared_at,
            )
            data, digest = (
                document.model_dump(mode="json"),
                payload_checksum(document.model_dump(mode="json")),
            )
            request_hash = task_agent_approval_open_checksum(request)
            if operation is not None and (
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
                operation.result_digest,
                operation.external_receipt,
            ) != (
                task.tenant_id,
                identity,
                task.id,
                OPERATION,
                "employee_release",
                release.id,
                request_hash,
                "applied",
                binding.run_id,
                binding.run_id,
                digest,
                data,
            ):
                raise IdempotencyConflict(
                    "Approval preparation cannot replace its original subject or deadline"
                )
            _, policies = await self._authorize(session, task, request)
            await self.native.verify(binding, request)
            reference = TaskAgentApprovalReference(
                operation_id=identity,
                approval_id=approval_id,
                document_checksum=digest,
                subject_checksum=task_agent_approval_subject_checksum(document, approval_id),
                round=request.round,
                deadline_at=request.deadline_at,
                risk_level=proposal.risk_level,
                input_revision_id=proposal.input_revision_id,
                parent=binding,
            )
            if operation is not None:
                return reference
            session.add(
                ActivityOperation(
                    tenant_id=task.tenant_id,
                    operation_id=identity,
                    task_id=task.id,
                    operation_type=OPERATION,
                    target_type="employee_release",
                    target_id=release.id,
                    request_hash=request_hash,
                    state="applied",
                    external_receipt=data,
                    result_digest=digest,
                    first_run_id=binding.run_id,
                    completed_run_id=binding.run_id,
                    attempt_count=1,
                    outcome_verified_at=now,
                )
            )
            summary = {
                "task_id": str(task.id),
                "approval_id": str(approval_id),
                "operation_id": str(identity),
                "round": request.round,
                "subject_checksum": reference.subject_checksum,
                "document_checksum": digest,
                "input_digest": c.input_digest,
                "decision_evidence_id": str(plan.decision.evidence_id),
                "run_id": binding.run_id,
                "run_generation": binding.run_generation,
            }
            session.add(
                AuditEvent(
                    id=uuid4(),
                    tenant_id=task.tenant_id,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                    actor_id=c.actor_principal_id,
                    actor_type=subject.actor_type.value,
                    action="approval:prepare_subject",
                    object_type="approval_subject",
                    object_id=approval_id,
                    before_summary=None,
                    after_summary=summary,
                    reason="Original checked Agent approval subject",
                    result="success",
                    policy_versions=list(policies),
                    schema_version=1,
                    correlation_id=request.correlation_id,
                    trace_id=request.trace_id,
                    occurred_at=now,
                )
            )
            session.add(
                OutboxEvent(
                    event_id=uuid4(),
                    event_type="gridcrew.approval.subject_prepared.v1",
                    schema_version=1,
                    tenant_id=task.tenant_id,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                    actor_id=c.actor_principal_id,
                    actor_type=subject.actor_type.value,
                    occurred_at=now,
                    producer="gridcrew-worker-tool",
                    correlation_id=request.correlation_id,
                    trace_id=request.trace_id,
                    causation_id=None,
                    idempotency_key=f"agent-approval-subject:{identity}",
                    aggregate_type="approval_subject",
                    aggregate_id=approval_id,
                    aggregate_version=request.round,
                    payload={"aggregate_id": str(approval_id), "result": summary},
                    status="pending",
                    attempt_count=0,
                    available_at=now,
                )
            )
            await session.flush()
            return reference
