"""Consume a protected Agent subject in the original human approval kernel.

Source rechecking is read-only and bound to the actual child/parent round. It
never changes a model deadline, creates a model request or grants Tool execution.
"""

import base64
import hashlib
import json
from datetime import UTC, datetime
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_application.agent_decisions import CheckedAgentDecision
from gridcrew_application.model_execution import (
    NativeModelExecutionVerifier,
    NativeTaskAgentApprovalRoundVerifier,
)
from gridcrew_application.policy import Action
from gridcrew_application.task_agent_approvals import (
    TaskAgentApprovalPreviewReader,
    prepare_task_agent_approval_subject,
)
from gridcrew_application.task_agent_plans import task_agent_plan
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding
from gridcrew_contracts.model_input_estimates import EstimatedModelInputEnvelopeDocument
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_contracts.task_agent import TaskAgentPlan
from gridcrew_contracts.task_agent_approval import (
    TaskAgentApprovalDocument,
    TaskAgentApprovalReference,
)
from gridcrew_contracts.task_agent_approval_round import (
    ApprovalRoundPhase,
    TaskAgentApprovalWorkflowInput,
    agent_approval_workflow_input,
)
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from gridcrew_persistence.agent_decision_evidence import (
    KIND,
    SOURCE,
    SqlAgentDecisionEvidence,
    _reference,
)
from gridcrew_persistence.evaluation_request_inputs import required_evaluation_observations
from gridcrew_persistence.input_activities import _latest_revision
from gridcrew_persistence.model_call_models import (
    ModelCall,
    ModelCallAttempt,
    ModelCallSendBinding,
    ModelCallStoredReceipt,
)
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_input_evidence import _binding as input_binding
from gridcrew_persistence.model_input_evidence import input_document
from gridcrew_persistence.model_observations import bound_send
from gridcrew_persistence.models import (
    ActivityOperation,
    ApprovalRound,
    EmployeeRelease,
    Evidence,
    Principal,
    Task,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_approval_assignments import approval_assignment
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_agent_revision_sources import verify_current_revision_sources


class _RoundSourceProof:
    def __init__(
        self,
        native: NativeTaskAgentApprovalRoundVerifier,
        frame: TaskAgentApprovalWorkflowInput,
        original: ModelCallRequest,
        phase: ApprovalRoundPhase,
    ) -> None:
        self.native, self.frame, self.original, self.phase = native, frame, original, phase

    async def verify(self, binding: ModelExecutionBinding, request: ModelCallRequest) -> None:
        if binding != self.frame.parent or request != self.original:
            raise InvalidMutation("Human round source differs from its original model reference")
        await self.native.verify(self.frame, self.phase)


class SqlTaskAgentApprovalSubjects:
    def __init__(
        self,
        decisions: SqlAgentDecisionEvidence,
        authorization: AuthorizationService,
        native: NativeTaskAgentApprovalRoundVerifier | None,
        previews: TaskAgentApprovalPreviewReader | None = None,
    ) -> None:
        self.decisions, self.authorization, self.native = decisions, authorization, native
        self.previews = previews

    async def _verify_round(
        self, request: TaskAgentApprovalWorkflowInput, phase: ApprovalRoundPhase
    ) -> None:
        if self.native is None:
            raise InvalidMutation(
                "Captured source reader cannot impersonate a human-round Activity"
            )
        await self.native.verify(request, phase)

    async def revalidate(
        self,
        session: AsyncSession,
        task: Task,
        request: TaskAgentApprovalWorkflowInput,
        phase: ApprovalRoundPhase,
    ) -> None:
        """Final reference-only fence after any approval fact/audit I/O."""
        if phase != "timeout":
            if phase == "decide" and datetime.now(UTC) >= request.deadline_at:
                raise InvalidMutation("Human approval deadline expired during source revalidation")
            await self._authorize(
                session,
                task,
                request.approval_id,
                escalated=request.preparation.escalation_origin is not None,
            )
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
            if (
                request.execution_principal_id,
                request.approver_principal_id,
                request.escalation_principal_id,
            ) != (
                *approval_assignment(
                    manifest, escalated=request.preparation.escalation_origin is not None
                ),
            ):
                raise InvalidMutation("Human subject assignment changed")
            revision = await _latest_revision(session, task)
            if (request.input_digest, request.input_revision_id) != (
                (revision.input_digest, revision.id)
                if revision is not None
                else (task.input_digest, None)
            ):
                raise InvalidMutation("Human round targets a stale accepted input")
        await self._execution(session, task, request)
        await self._verify_round(request, phase)

    async def _authorize(
        self, session: AsyncSession, task: Task, approval_id: UUID, *, escalated: bool = False
    ) -> AuthorizationSubject:
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        if (
            payload_checksum(manifest.model_dump(mode="json")) != task.input_digest
            or manifest.approver_principal_id is None
            or task.requester_principal_id == manifest.approver_principal_id
            or task.requester_principal_id == manifest.escalation_principal_id
        ):
            raise InvalidMutation("Human round requires fixed independent Task assignments")
        _, assigned, _ = approval_assignment(manifest, escalated=escalated)
        executor = None
        for identity, action, human in (
            (manifest.execution_principal_id, Action.EXECUTION_OPERATE, False),
            (assigned, Action.APPROVAL_DECIDE, True),
        ):
            row = await session.get(Principal, identity)
            if (
                row is None
                or row.status != "active"
                or (
                    row.actor_type != "human"
                    if human
                    else row.actor_type not in {"service", "digital_employee"}
                )
            ):
                raise AuthorizationDenied("Human round identity is unavailable")
            actor_type = ActorType(row.actor_type)
            context, decision = await self.authorization.authorize(
                principal_id=identity,
                actor_type=actor_type,
                authentication_method=AuthenticationMethod.TRUSTED_SYSTEM,
                tenant_id=task.tenant_id,
                request=AuthorizationRequest(
                    action.value,
                    "approval" if human else "workflow_execution",
                    approval_id if human else task.id,
                    ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
                ),
                resource=ResourceAttributes(task.owner_principal_id),
                source_fingerprint="internal:agent-approval-round",
                correlation_id=str(approval_id),
                trace_id=task.id.hex,
            )
            if (
                context is None
                or not decision.allowed
                or (context.tenant_id, context.principal_id, context.actor_type)
                != (task.tenant_id, identity, actor_type)
            ):
                raise AuthorizationDenied("Current human-round permission is required")
            if not human:
                executor = AuthorizationSubject(
                    identity,
                    actor_type,
                    AuthenticationMethod.TRUSTED_SYSTEM,
                    task.tenant_id,
                    "internal:agent-approval-round",
                    str(approval_id),
                    task.id.hex,
                )
        assert executor is not None
        return executor

    async def for_round(
        self,
        session: AsyncSession,
        task: Task,
        record: ApprovalRound,
        *,
        workflow_id: str,
        run_id: str,
        phase: ApprovalRoundPhase,
    ) -> TaskAgentApprovalWorkflowInput:
        if phase != "timeout":
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
            await self._authorize(
                session,
                task,
                record.approval_id,
                escalated=record.approver_principal_id == manifest.escalation_principal_id,
            )
        operation_id = uuid5(record.approval_id, f"round:{record.round}")
        document, reference = await self._load(session, task, operation_id)
        request = agent_approval_workflow_input(document, reference)
        if (
            record.child_workflow_id != workflow_id
            or record.child_run_id != run_id
            or (
                record.subject_digest,
                record.target_action,
                record.input_revision_id,
                record.risk_level,
                record.approver_principal_id,
                record.escalation_principal_id,
                record.deadline_at,
            )
            != (
                request.subject_digest,
                request.target_action,
                request.input_revision_id,
                request.risk_level,
                request.approver_principal_id,
                request.escalation_principal_id,
                request.deadline_at,
            )
        ):
            raise InvalidMutation("Human round differs from its original protected subject")
        await self.read(session, task, request, workflow_id=workflow_id, run_id=run_id, phase=phase)
        return request

    async def read(
        self,
        session: AsyncSession,
        task: Task,
        request: TaskAgentApprovalWorkflowInput,
        *,
        workflow_id: str,
        run_id: str,
        phase: ApprovalRoundPhase,
    ) -> TaskAgentApprovalDocument:
        request = TaskAgentApprovalWorkflowInput.model_validate(request.model_dump())
        if (task.tenant_id, task.id) != (request.tenant_id, request.task_id) or (
            workflow_id != request.child_workflow_id or not run_id
        ):
            raise InvalidMutation("Human subject belongs to another Task or child")
        # Authorization and actual parent/child proof precede protected source reads.
        if phase != "timeout":
            await self._authorize(
                session,
                task,
                request.approval_id,
                escalated=request.preparation.escalation_origin is not None,
            )
            manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
            if (
                request.execution_principal_id,
                request.approver_principal_id,
                request.escalation_principal_id,
            ) != (
                *approval_assignment(
                    manifest, escalated=request.preparation.escalation_origin is not None
                ),
            ):
                raise InvalidMutation("Human subject assignment changed")
        await self._execution(session, task, request)
        await self._verify_round(request, phase)
        document, reference = await self._load(session, task, request.preparation.operation_id)
        if request != agent_approval_workflow_input(document, reference):
            raise InvalidMutation("Human round frame differs from its original preparation")
        if phase != "timeout":
            revision = await _latest_revision(session, task)
            if (
                request.input_digest,
                request.input_revision_id,
                document.subject.input_revision,
            ) != (
                (revision.input_digest, revision.id, revision.round + 1)
                if revision is not None
                else (task.input_digest, None, 1)
            ):
                raise InvalidMutation("Human round targets a stale accepted input")
            await self._sources(session, task, request, document, phase)
            await self._authorize(
                session,
                task,
                request.approval_id,
                escalated=request.preparation.escalation_origin is not None,
            )
        # Timeout only records a negative Temporal fact; source revocation cannot erase it.
        await self._execution(session, task, request)
        await self._verify_round(request, phase)
        return document

    async def _execution(
        self, session: AsyncSession, task: Task, request: TaskAgentApprovalWorkflowInput
    ) -> None:
        parent = request.parent
        chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
        run = await session.get(
            WorkflowExecutionRun, (task.tenant_id, task.id, parent.run_generation)
        )
        if (
            chain is None
            or run is None
            or (
                chain.namespace,
                chain.workflow_id,
                chain.current_run_id,
                chain.current_generation,
                chain.workflow_type,
                chain.task_queue,
                chain.worker_build_id,
                run.run_id,
                run.worker_build_id,
                run.closed_at,
                run.close_status,
            )
            != (
                parent.namespace,
                parent.workflow_id,
                parent.run_id,
                parent.run_generation,
                parent.workflow_type,
                parent.workflow_task_queue,
                parent.workflow_build_id,
                parent.run_id,
                parent.workflow_build_id,
                None,
                None,
            )
        ):
            raise InvalidMutation("Human round requires its current registered parent Run")

    async def _load(
        self, session: AsyncSession, task: Task, operation_id: UUID
    ) -> tuple[TaskAgentApprovalDocument, TaskAgentApprovalReference]:
        return await load_approval_document(session, task, operation_id)

    async def _sources(
        self,
        session: AsyncSession,
        task: Task,
        frame: TaskAgentApprovalWorkflowInput,
        document: TaskAgentApprovalDocument,
        phase: ApprovalRoundPhase | None,
        *,
        source_proof: NativeModelExecutionVerifier | None = None,
    ) -> tuple[TaskAgentPlan, CheckedAgentDecision]:
        """Recheck captured bytes under the actual round or current approved execution."""
        decision = document.request.decision
        candidate = decision.cognition.decision
        assert candidate is not None
        call = await session.scalar(
            select(ModelCall).where(
                ModelCall.tenant_id == task.tenant_id, ModelCall.id == candidate.call_id
            )
        )
        row = await session.scalar(
            select(ModelCallStoredReceipt).where(
                ModelCallStoredReceipt.tenant_id == task.tenant_id,
                ModelCallStoredReceipt.call_id == candidate.call_id,
                ModelCallStoredReceipt.id == candidate.receipt_id,
            )
        )
        evidence = await session.get(Evidence, candidate.evidence_id)
        release = await session.scalar(
            select(EmployeeRelease).where(
                EmployeeRelease.tenant_id == task.tenant_id,
                EmployeeRelease.id == task.employee_release_id,
            )
        )
        if call is None or row is None or evidence is None or release is None:
            raise ResourceNotFound("Original approval sources are unavailable")
        original = _request(call)
        if (
            ModelCallInputs.model_validate(
                original.model_dump(exclude={"call_key", "request_hash", "budget_reservation_id"})
            )
            != decision.inputs
            or call.state != "received"
            or call.request_hash != decision.cognition.invocation.request_hash
            or original.request_hash != call.request_hash
        ):
            raise InvalidMutation("Human subject model source changed")
        receipt = ModelCallReceipt.model_validate(row.body)
        if (row.tenant_id, row.call_id, row.id, row.attempt_number) != (
            task.tenant_id,
            call.id,
            candidate.receipt_id,
            receipt.attempt,
        ) or payload_checksum(receipt.model_dump(mode="json")) != row.checksum:
            raise InvalidMutation("Human subject receipt changed")
        _, send = await bound_send(session, original, call.id, receipt.attempt)
        operation = await session.get(ActivityOperation, (task.tenant_id, call.operation_id))
        if operation is None or operation.request_hash != original.request_hash:
            raise InvalidMutation("Human subject has no original funded operation")
        producer = self.decisions
        grant, subject = await producer._original_actor(
            session, original, operation, candidate.evidence_id
        )
        await verify_current_revision_sources(
            session, producer, self.authorization, subject, decision.inputs
        )
        observed = await producer._observations.read_observation(session, original, receipt)
        await producer._observations.verify_consistent_receipts(session, original, receipt)
        old = AgentDecisionEvidenceDocument.model_validate(evidence.verification_details)
        observation_row = (
            await session.get(Evidence, receipt.evidence_ids[0])
            if len(receipt.evidence_ids) == 1
            else None
        )
        if (
            observation_row is None
            or old.observation_evidence_id != observation_row.id
            or old.observation_evidence_checksum != observation_row.checksum
            or _reference(evidence.id, old) != candidate
            or (
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.source_kind,
                evidence.source,
                evidence.verification_status,
                evidence.checksum,
                evidence.request_id,
                evidence.service_or_model_version,
                evidence.schema_version,
                evidence.data_time,
            )
            != (
                task.tenant_id,
                task.organization_id,
                task.workspace_id,
                KIND,
                SOURCE,
                "verified",
                candidate.evidence_checksum,
                str(candidate.evidence_id),
                producer._checker_checksum,
                1,
                old.checked_at,
            )
            or old.request_hash != original.request_hash
            or old.receipt_checksum != row.checksum
            or old.checker_checksum != producer._checker_checksum
        ):
            raise InvalidMutation("Human subject decision provenance changed")
        wire_candidate = producer._decoder.extract(observed.context, observed.body)
        saved = json.loads(await producer._bytes(old))
        if (
            not isinstance(saved, dict)
            or base64.b64decode(saved["candidate_b64"], validate=True) != wire_candidate
            or hashlib.sha256(wire_candidate).hexdigest() != old.candidate_checksum
            or payload_checksum(saved["parsed_decision"]) != old.parsed_decision_checksum
        ):
            raise InvalidMutation("Human subject differs from its original decision bytes")
        sent = await session.get(ModelCallSendBinding, (task.tenant_id, call.id, receipt.attempt))
        attempt = await session.get(ModelCallAttempt, (task.tenant_id, call.id, receipt.attempt))
        input_row = await session.get(Evidence, old.input_evidence_id)
        if sent is None or attempt is None or input_row is None:
            raise ResourceNotFound("Human subject original input capture disappeared")
        input_doc = input_document(
            input_row, estimated_inputs_enabled=producer._estimated_inputs_enabled
        )
        if isinstance(input_doc, EstimatedModelInputEnvelopeDocument):
            if producer._usage_limits is None:
                raise InvalidMutation("Estimated approval requires its actual Task usage proof")
            await producer._usage_limits.verify_candidate(session, original, grant)
        input_ref = input_binding(input_doc, input_row.id)
        if (
            sent.input_evidence_id,
            sent.input_evidence_checksum,
            sent.input_payload_checksum,
            old.input_evidence_checksum,
        ) != (
            input_ref.evidence_id,
            input_ref.evidence_checksum,
            input_ref.payload_checksum,
            input_ref.evidence_checksum,
        ):
            raise InvalidMutation("Human subject original input binding changed")
        await producer._inputs.verify_input(
            session,
            original,
            ModelAttemptClaim(
                task.tenant_id,
                call.id,
                attempt.number,
                attempt.fence,
                attempt.claim_handle,
                attempt.lease_until,
            ),
            send.target,
            input_ref,
        )
        body = AssembledReleaseSnapshot.model_validate(release.snapshot)
        if (
            (release.source_kind, release.status, release.checksum, release.release_version)
            != (
                "assembly",
                "executable",
                document.subject.release.checksum,
                document.subject.release.version,
            )
            or payload_checksum(body.model_dump(mode="json")) != release.checksum
            or (body.workflow.type, body.workflow.build_id)
            != (frame.parent.workflow_type, frame.parent.workflow_build_id)
        ):
            raise InvalidMutation("Human subject assembled release changed")
        if source_proof is None:
            if phase is None:
                raise InvalidMutation("Captured subject requires its current native source proof")
            if self.native is None:
                raise InvalidMutation("Human-round native proof is unavailable")
            source_proof = _RoundSourceProof(self.native, frame, original, phase)
        checked = await self._check_decision(
            session, subject, frame.parent, original, body, wire_candidate, source_proof
        )
        plan = task_agent_plan(
            candidate,
            checked,
            read_execution_profile=document.request.decision.read_execution_profile,
        )
        manifest = TaskAgentInputManifest.model_validate(task.input_manifest)
        proposal, parameters = await prepare_task_agent_approval_subject(
            document.request,
            plan,
            checked,
            body,
            producer._checker._registry,
            subject,
            task_risk_level=document.subject.task_risk_level,
            require_approval=manifest.require_approval,
            input_revision_id=frame.input_revision_id,
            previews=self.previews,
        )
        if task.risk_level != document.subject.task_risk_level or (proposal, parameters) != (
            document.subject,
            document.parameters,
        ):
            raise InvalidMutation("Current human subject parameters or governance changed")
        return plan, checked

    async def _check_decision(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        binding: ModelExecutionBinding,
        request: ModelCallRequest,
        release: AssembledReleaseSnapshot,
        response: bytes,
        source_proof: NativeModelExecutionVerifier,
    ) -> CheckedAgentDecision:
        # Match the original decision reader's authoritative Task/Run/Dataset
        # obligations. Neither an archived model response nor an empty list is a
        # substitute for resolving this binding under the current transaction.
        requirements = await required_evaluation_observations(session, request, release)
        return await self.decisions._checker.with_native(source_proof).check(
            subject=subject,
            binding=binding,
            request=request,
            release=release,
            response=response,
            requirements=requirements,
        )
