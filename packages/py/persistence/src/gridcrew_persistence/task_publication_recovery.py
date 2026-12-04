"""Current human disposition of original publication facts, inside the M2 Update path.

No network dispatch, budget reset or Task transition lives here. Unknown effects
stay unknown, even when a privileged human accepts responsibility for handling them.
"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid5

from gridcrew_application import (
    Action,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    IdempotencyConflict,
    MutationMetadata,
    ResourceAttributes,
    ResourceConflict,
    ResourceNotFound,
    ResourceScope,
)
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.document_publications import (
    PUBLICATION_TOOL_BINDING,
    DocumentPublicationInput,
    DocumentPublicationIntent,
    publication_checksum,
)
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_contracts.task_publication_dispatches import PUBLICATION_OPERATION
from gridcrew_contracts.task_publication_previews import (
    PREVIEW_EVIDENCE_KIND,
    PREVIEW_EVIDENCE_SOURCE,
    PREVIEW_OPERATION,
    TaskPublicationPreviewEvidence,
)
from gridcrew_contracts.task_publication_recovery import (
    PUBLICATION_RESOLUTION_KIND,
    PUBLICATION_RESOLUTION_OPERATION,
    PUBLICATION_RESOLUTION_SOURCE,
    TaskPublicationRecoveryView,
    TaskPublicationResolutionDocument,
    TaskPublicationResolutionReference,
    TaskPublicationResolutionSelection,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.approval_activities import _outcome_from_decision
from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.change_log import append_change
from gridcrew_persistence.models import (
    ActivityOperation,
    ApprovalDecision,
    ApprovalRound,
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    CommandReceipt,
    Evidence,
    Principal,
    Task,
    TaskCommand,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.publication_facts import PublicationFacts
from gridcrew_persistence.selected_permissions import require_current_actions
from gridcrew_persistence.task_agent_approval_documents import load_approval_document
from gridcrew_persistence.task_lifecycle_payloads import validate_lifecycle_payload


@dataclass(frozen=True, slots=True)
class PublicationRecoveryFrame:
    view: TaskPublicationRecoveryView
    original: TaskAgentStepRequest
    operation: ActivityOperation


async def lock_publication_task(session: AsyncSession, tenant: UUID, task: UUID) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key,0))"),
        {"key": f"capability-attempt-task:{tenant}:{task}"},
    )


async def publication_recovery_frame(session: AsyncSession, task: Task) -> PublicationRecoveryFrame:
    facts = PublicationFacts()
    roots = (
        await session.scalars(
            select(ActivityOperation)
            .where(
                ActivityOperation.tenant_id == task.tenant_id,
                ActivityOperation.task_id == task.id,
                ActivityOperation.operation_type == PUBLICATION_OPERATION,
            )
            .limit(9)
        )
    ).all()
    if len(roots) > 8:
        raise ResourceConflict("Publication recovery exceeds the original bounded plan")
    found: list[PublicationRecoveryFrame] = []
    for root in roots:
        tool = await session.scalar(
            select(ToolCall).where(
                ToolCall.tenant_id == task.tenant_id,
                ToolCall.operation_id == root.operation_id,
            )
        )
        if tool is None:
            raise ResourceConflict("Publication recovery has an orphaned logical operation")
        request = TaskAgentStepRequest.model_validate(tool.snapshot)
        c, approval_ref = request.decision.inputs.context, request.approval
        if approval_ref is None or (
            c.scope.tenant_id,
            c.owner_id,
            c.scope.organization_id,
            c.scope.workspace_id,
            c.release.object_id,
        ) != (
            task.tenant_id,
            task.id,
            task.organization_id,
            task.workspace_id,
            task.employee_release_id,
        ):
            raise ResourceConflict("Publication recovery differs from its actual fixed Task")
        intent, write_checksum = facts._original(root, tool, request)
        sends = await facts._sends(session, request, root, intent, write_checksum)
        writes = [sent for _, sent, _ in sends if sent.phase == "write"]
        if not writes:
            continue
        if len(writes) != 1:
            raise ResourceConflict("Publication recovery has inconsistent physical write facts")
        approval, reference = await load_approval_document(
            session, task, approval_ref.preparation_operation_id
        )
        if (
            reference.document_checksum != approval_ref.preparation_checksum
            or approval.request.decision != request.decision
        ):
            raise ResourceConflict("Publication recovery has a different original approval source")
        round_row = await session.scalar(
            select(ApprovalRound).where(
                ApprovalRound.tenant_id == task.tenant_id,
                ApprovalRound.approval_id == approval_ref.approval_id,
                ApprovalRound.round == approval_ref.round,
            )
        )
        decision = await session.scalar(
            select(ApprovalDecision).where(
                ApprovalDecision.tenant_id == task.tenant_id,
                ApprovalDecision.approval_id == approval_ref.approval_id,
                ApprovalDecision.round == approval_ref.round,
            )
        )
        if round_row is None or decision is None:
            raise ResourceConflict("Publication recovery has no original human decision")
        outcome = _outcome_from_decision(round_row, decision)
        command = await session.scalar(
            select(TaskCommand).where(
                TaskCommand.tenant_id == task.tenant_id,
                TaskCommand.command_id == outcome.command_id,
            )
        )
        receipt = await session.scalar(
            select(CommandReceipt)
            .where(
                CommandReceipt.tenant_id == task.tenant_id,
                CommandReceipt.command_id == outcome.command_id,
                CommandReceipt.phase == "completed",
            )
            .order_by(CommandReceipt.receipt_sequence.desc())
            .limit(1)
        )
        if (
            outcome.decision not in {"approved", "conditionally_approved"}
            or payload_checksum(outcome.model_dump(mode="json")) != approval_ref.outcome_checksum
            or round_row.subject_digest != approval_ref.subject_digest
            or round_row.child_run_id != approval_ref.child_run_id
            or round_row.child_workflow_id != approval_ref.child_workflow_id
            or round_row.status_view != outcome.decision
            or round_row.target_action != "task:execute_agent_plan"
            or outcome.decided_by != round_row.approver_principal_id
            or not approval_ref.paused_at <= outcome.decided_at <= approval_ref.resumed_at
            or not decision.policy_versions
            or decision.authorization_result.get("allowed") is not True
            or decision.authorization_result.get("subject_digest") != approval_ref.subject_digest
            or command is None
            or command.actor_id != outcome.decided_by
            or command.command_type != "approval_decide"
            or (command.task_id, command.organization_id, command.workspace_id)
            != (task.id, task.organization_id, task.workspace_id)
            or receipt is None
            or receipt.result_code != outcome.decision
            or receipt.run_id != approval_ref.child_run_id
        ):
            raise ResourceConflict("Publication recovery has no actual completed positive approval")
        selected = next(
            (step for step in approval.subject.steps if step.step_key == request.step.step_key),
            None,
        )
        parameters = next(
            (entry for entry in approval.parameters if entry.step_key == request.step.step_key),
            None,
        )
        if (
            selected is None
            or selected.preview is None
            or parameters is None
            or (
                selected.capability,
                selected.binding_id,
                selected.effect,
                selected.parameters_checksum,
                selected.preview.evidence_checksum,
                approval.subject.plan_checksum,
            )
            != (
                intent.tool,
                PUBLICATION_TOOL_BINDING,
                "write",
                publication_checksum(intent.parameters),
                publication_checksum(facts._preview(root)),
                approval_ref.plan_checksum,
            )
            or (
                DocumentPublicationInput.model_validate_json(parameters.parameters_json)
                != intent.parameters
                or intent.parameters.source not in approval.subject.sources
            )
        ):
            raise ResourceConflict(
                "Publication recovery differs from its actual approved parameters and preview"
            )
        preview_evidence = await session.get(Evidence, selected.preview.evidence_id)
        if preview_evidence is None or (
            preview_evidence.tenant_id,
            preview_evidence.source_kind,
            preview_evidence.verification_status,
        ) != (task.tenant_id, PREVIEW_EVIDENCE_KIND, "verified"):
            raise ResourceConflict("Publication recovery lost its protected preview source")
        preview_document = TaskPublicationPreviewEvidence.model_validate(
            preview_evidence.verification_details
        )
        if (
            preview_document.reference(preview_evidence.id) != selected.preview
            or preview_document.dispatch.intent != intent
            or preview_document.preview != facts._preview(root)
            or (publication_checksum(preview_document.preview) != preview_evidence.checksum)
        ):
            raise ResourceConflict(
                "Publication recovery preview differs from the actual captured bytes proof"
            )
        preview_request = preview_document.dispatch.request
        preview_operation = await session.get(
            ActivityOperation, (task.tenant_id, preview_request.operation_id)
        )
        if (
            preview_operation is None
            or (
                preview_operation.task_id,
                preview_operation.operation_type,
                preview_operation.target_type,
                preview_operation.target_id,
                preview_operation.request_hash,
                preview_operation.state,
                preview_operation.completed_run_id,
                preview_operation.result_digest,
                (preview_operation.external_receipt or {}).get("capture"),
            )
            != (
                task.id,
                PREVIEW_OPERATION,
                "tool",
                intent.tool.object_id,
                preview_request.checksum,
                "applied",
                preview_document.dispatch.native.binding.run_id,
                payload_checksum(preview_document.model_dump(mode="json")),
                preview_document.model_dump(mode="json"),
            )
            or (
                preview_request.opening != approval.request
                or (
                    preview_evidence.organization_id,
                    preview_evidence.workspace_id,
                    preview_evidence.source,
                    preview_evidence.actor_id,
                    preview_evidence.schema_version,
                )
                != (
                    task.organization_id,
                    task.workspace_id,
                    PREVIEW_EVIDENCE_SOURCE,
                    preview_document.collector_principal_id,
                    1,
                )
            )
        ):
            raise ResourceConflict(
                "Publication preview source differs from its original capture operation"
            )
        for kind, pin in (
            ("raw", preview_document.raw),
            ("target", preview_document.target),
            ("parameters", preview_document.parameters),
        ):
            link = await session.get(
                ArtifactEvidenceLink,
                uuid5(preview_request.operation_id, "preview-" + kind + "-link"),
            )
            if link is None or (
                link.tenant_id,
                link.artifact_id,
                link.artifact_version,
                link.evidence_id,
                link.relation_type,
                link.status,
                link.created_by,
            ) != (
                task.tenant_id,
                pin.artifact_id,
                pin.artifact_version,
                preview_evidence.id,
                "publication_preview_" + kind,
                "active",
                preview_document.collector_principal_id,
            ):
                raise ResourceConflict(
                    "Publication recovery lost a protected original preview association"
                )
        sent = writes[0]
        run = await session.scalar(
            select(WorkflowExecutionRun).where(
                WorkflowExecutionRun.tenant_id == task.tenant_id,
                WorkflowExecutionRun.task_id == task.id,
                WorkflowExecutionRun.run_id == sent.native.binding.run_id,
            )
        )
        chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
        if (
            run is None
            or chain is None
            or (
                run.run_generation,
                run.worker_build_id,
                chain.namespace,
                chain.workflow_id,
                chain.workflow_type,
                chain.task_queue,
            )
            != (
                sent.native.binding.run_generation,
                sent.native.binding.workflow_build_id,
                sent.native.binding.namespace,
                sent.native.binding.workflow_id,
                sent.native.binding.workflow_type,
                sent.native.binding.workflow_task_queue,
            )
        ):
            raise ResourceConflict("Publication recovery has no registered original native Run")
        physical = await facts.physical_result(session, request)
        snapshot = {
            "original": request.model_dump(mode="json"),
            "state": root.state,
            "result_digest": root.result_digest,
            "source": {
                key: value
                for key, value in (root.external_receipt or {}).items()
                if key not in {"resolution_operation_id", "resolution_checksum"}
            },
            "sends": [
                {
                    "dispatch": s.model_dump(mode="json"),
                    "response": r.model_dump(mode="json") if r is not None else None,
                }
                for _, s, r in sends
            ],
            "approval_document": reference.document_checksum,
            "human_outcome": approval_ref.outcome_checksum,
            "human_command": command.payload_hash,
            "human_receipt": {
                "phase": receipt.phase,
                "result_code": receipt.result_code,
                "sequence": receipt.receipt_sequence,
                "run_id": receipt.run_id,
            },
        }
        view = TaskPublicationRecoveryView(
            task_id=task.id,
            registration_id=tool.id,
            publication_operation_id=intent.operation_id,
            tool=intent.tool,
            source=intent.parameters.source,
            effect="recorded" if physical is not None else "unknown",
            recorded_receipt=physical.receipt if physical is not None else None,
            frame_checksum=payload_checksum(snapshot),
        )
        found.append(PublicationRecoveryFrame(view, request, root))
    if len(found) != 1:
        raise ResourceNotFound("Task has no single original publication write to resolve")
    return found[0]


class SqlTaskPublicationRecovery:
    def __init__(
        self, sessions: async_sessionmaker[AsyncSession], authorization: AuthorizationService
    ) -> None:
        self.sessions, self.authorization = sessions, authorization

    async def authorize(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        task: Task,
        frame: PublicationRecoveryFrame | None = None,
    ) -> tuple[str, ...]:
        principal = await session.get(Principal, subject.principal_id)
        if (
            subject.actor_type is not ActorType.HUMAN
            or subject.tenant_id != task.tenant_id
            or principal is None
            or (principal.actor_type, principal.status) != ("human", "active")
        ):
            raise AuthorizationDenied(
                "Publication disposition requires a current scoped human operator"
            )
        scope = ResourceScope(task.tenant_id, task.organization_id, task.workspace_id)
        targets = [
            (
                AuthorizationRequest(action.value, "task", task.id, scope),
                ResourceAttributes(owner_principal_id=task.owner_principal_id),
            )
            for action in (Action.TASK_READ, Action.TASK_RECOVER, Action.TASK_RESOLVE_PUBLICATION)
        ]
        if frame is not None:
            intent = frame.original
            source = frame.view.source
            artifact = await session.scalar(
                select(Artifact).where(
                    Artifact.tenant_id == task.tenant_id, Artifact.id == source.artifact_id
                )
            )
            version = await session.scalar(
                select(ArtifactVersion).where(
                    ArtifactVersion.tenant_id == task.tenant_id,
                    ArtifactVersion.artifact_id == source.artifact_id,
                    ArtifactVersion.version == source.artifact_version,
                )
            )
            if (
                artifact is None
                or artifact.workspace_id != task.workspace_id
                or version is None
                or version.scan_status not in {"not_scanned", "clean"}
                or (version.checksum, version.storage_status) != (source.checksum, "available")
            ):
                raise ResourceConflict(
                    "Publication review has no exact original source in its Task scope"
                )
            targets.extend(
                [
                    (
                        AuthorizationRequest(
                            Action.ARTIFACT_READ.value, "artifact", source.artifact_id, scope
                        ),
                        ResourceAttributes(status=artifact.status),
                    ),
                    (
                        AuthorizationRequest(
                            Action.EXECUTION_READ.value, "workflow_execution", task.id, scope
                        ),
                        ResourceAttributes(),
                    ),
                ]
            )
            for kind, ref in (
                ("tool", intent.step.capability),
                ("connector", facts_connector(frame)),
            ):
                targets.append(
                    (
                        AuthorizationRequest(
                            f"{kind}:read",
                            kind,
                            ref.object_id,
                            ResourceScope(
                                ref.scope.tenant_id,
                                ref.scope.organization_id,
                                ref.scope.workspace_id,
                            ),
                        ),
                        ResourceAttributes(),
                    )
                )
        context = await require_current_actions(self.authorization, subject, tuple(targets))
        return context.policy_versions

    async def read(
        self, subject: AuthorizationSubject, task_id: UUID
    ) -> TaskPublicationRecoveryView:
        async with self.sessions() as session:
            task = await session.scalar(
                select(Task).where(Task.tenant_id == subject.tenant_id, Task.id == task_id)
            )
            if task is None:
                raise ResourceNotFound("Task publication recovery is unavailable")
            await self.authorize(session, subject, task)
            frame = await publication_recovery_frame(session, task)
            await self.authorize(session, subject, task, frame)
            current = await publication_recovery_frame(session, task)
            if current.view != frame.view:
                raise ResourceConflict("Publication facts changed during human review")
            await self.authorize(session, subject, task, current)
            return current.view

    async def accept(
        self,
        session: AsyncSession,
        command: TaskCommand,
        task: Task,
        namespace: str,
        workflow_id: str,
        run_id: str,
    ) -> TaskPublicationResolutionReference:
        selection = TaskPublicationResolutionSelection.model_validate(
            command.payload.get("publication_resolution")
        )
        await lock_publication_task(session, task.tenant_id, task.id)
        subject = AuthorizationSubject(
            command.actor_id,
            ActorType.HUMAN,
            AuthenticationMethod.TRUSTED_SYSTEM,
            task.tenant_id,
            "internal:publication-disposition",
            command.correlation_id,
            command.trace_id,
        )
        await self.authorize(session, subject, task)
        frame = await publication_recovery_frame(session, task)
        policies = await self.authorize(session, subject, task, frame)
        if (
            selection.registration_id != frame.view.registration_id
            or selection.frame_checksum != frame.view.frame_checksum
            or (selection.disposition == "retain_recorded_effect")
            != (frame.view.effect == "recorded")
        ):
            raise ResourceConflict(
                "Human disposition differs from the reviewed current physical facts"
            )
        chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
        if chain is None or (chain.namespace, chain.workflow_id, chain.current_run_id) != (
            namespace,
            workflow_id,
            run_id,
        ):
            raise ResourceConflict("Publication disposition must bind the exact current Task Run")
        document = TaskPublicationResolutionDocument(
            scope=AssetScopeContract(
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
            ),
            task_id=task.id,
            registration_id=frame.view.registration_id,
            publication_operation_id=frame.view.publication_operation_id,
            selection=selection,
            command_id=command.command_id,
            command_checksum=command.payload_hash,
            workflow_id=workflow_id,
            run_id=run_id,
            run_generation=chain.current_generation,
            operator_principal_id=command.actor_id,
            policy_versions=policies,
            recorded_at=datetime.now(UTC),
        )
        existing = await session.get(ActivityOperation, (task.tenant_id, document.operation_id))
        if existing is not None:
            previous = TaskPublicationResolutionDocument.model_validate(existing.external_receipt)
            if previous.model_dump(
                exclude={"recorded_at", "policy_versions"}
            ) != document.model_dump(exclude={"recorded_at", "policy_versions"}):
                raise IdempotencyConflict("Original publication disposition command changed")
            document = previous
        else:
            session.add(
                ActivityOperation(
                    tenant_id=task.tenant_id,
                    operation_id=document.operation_id,
                    task_id=task.id,
                    operation_type=PUBLICATION_RESOLUTION_OPERATION,
                    target_type="publication",
                    target_id=document.publication_operation_id,
                    request_hash=command.payload_hash,
                    state="applied",
                    first_run_id=run_id,
                    completed_run_id=run_id,
                    attempt_count=0,
                    external_receipt=document.model_dump(mode="json"),
                    result_digest=publication_checksum(document),
                    outcome_verified_at=document.recorded_at,
                )
            )
            session.add(
                Evidence(
                    id=document.evidence_id,
                    tenant_id=task.tenant_id,
                    organization_id=task.organization_id,
                    workspace_id=task.workspace_id,
                    source_kind=PUBLICATION_RESOLUTION_KIND,
                    source=PUBLICATION_RESOLUTION_SOURCE,
                    request_id=str(command.command_id),
                    service_or_model_version=document.profile,
                    data_time=document.recorded_at,
                    checksum=publication_checksum(document),
                    verification_status="verified",
                    verification_details=document.model_dump(mode="json"),
                    schema_version=1,
                    actor_id=command.actor_id,
                    correlation_id=command.correlation_id,
                    trace_id=command.trace_id,
                )
            )
            context = await require_current_actions(
                self.authorization,
                subject,
                (
                    (
                        AuthorizationRequest(
                            Action.TASK_RESOLVE_PUBLICATION.value,
                            "task",
                            task.id,
                            ResourceScope(task.tenant_id, task.organization_id, task.workspace_id),
                        ),
                        ResourceAttributes(),
                    ),
                ),
            )
            await append_change(
                session,
                context=context,
                metadata=MutationMetadata(
                    action="task:publication_disposition_recorded",
                    idempotency_key=f"publication-resolution:{command.command_id}",
                    request_digest=command.payload_hash,
                    policy_versions=policies,
                    reason=str(command.payload["reason"]),
                ),
                object_type="task",
                object_id=task.id,
                object_version=task.version,
                result={
                    "operation_id": str(document.operation_id),
                    "evidence_id": str(document.evidence_id),
                    "disposition": selection.disposition,
                    "external_effect_reversed": False,
                },
                before=None,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
            )
        if (await publication_recovery_frame(session, task)).view != frame.view:
            raise ResourceConflict("Publication facts changed during disposition authorization")
        frame.operation.external_receipt = {
            **(frame.operation.external_receipt or {}),
            "resolution_operation_id": str(document.operation_id),
            "resolution_checksum": publication_checksum(document),
        }
        return TaskPublicationResolutionReference(
            operation_id=document.operation_id,
            evidence_id=document.evidence_id,
            checksum=publication_checksum(document),
            disposition=selection.disposition,
        )

    async def resolved(
        self, session: AsyncSession, task: Task, *, run_id: str, reauthorize: bool = True
    ) -> TaskPublicationResolutionReference:
        """An accepted original human command is necessary; a stored pointer is insufficient."""
        frame = await publication_recovery_frame(session, task)
        stored = frame.operation.external_receipt or {}
        try:
            identity = UUID(str(stored.get("resolution_operation_id")))
        except ValueError:
            raise ResourceConflict(
                "Publication effect still requires an explicit human disposition"
            ) from None
        row = await session.get(ActivityOperation, (task.tenant_id, identity))
        if row is None:
            raise ResourceConflict("Publication disposition is unavailable")
        document = TaskPublicationResolutionDocument.model_validate(row.external_receipt)
        evidence = await session.get(Evidence, document.evidence_id)
        command = await session.scalar(
            select(TaskCommand).where(
                TaskCommand.tenant_id == task.tenant_id,
                TaskCommand.command_id == document.command_id,
            )
        )
        receipt = await session.scalar(
            select(CommandReceipt)
            .where(
                CommandReceipt.tenant_id == task.tenant_id,
                CommandReceipt.command_id == document.command_id,
                CommandReceipt.phase.in_(("accepted", "completed")),
            )
            .order_by(CommandReceipt.receipt_sequence.desc())
            .limit(1)
        )
        chain = await session.get(WorkflowExecutionChain, (task.tenant_id, task.id))
        checksum = publication_checksum(document)
        if (
            (
                row.operation_id,
                row.task_id,
                row.operation_type,
                row.target_type,
                row.target_id,
                row.request_hash,
                row.state,
                row.attempt_count,
                row.first_run_id,
                row.completed_run_id,
                row.result_digest,
            )
            != (
                document.operation_id,
                task.id,
                PUBLICATION_RESOLUTION_OPERATION,
                "publication",
                frame.view.publication_operation_id,
                document.command_checksum,
                "applied",
                0,
                document.run_id,
                document.run_id,
                checksum,
            )
            or row.outcome_verified_at != document.recorded_at
            or stored.get("resolution_checksum") != checksum
        ):
            raise ResourceConflict("Publication disposition has inconsistent operation facts")
        if (
            document.scope.model_dump(mode="json")
            != AssetScopeContract(
                tenant_id=task.tenant_id,
                organization_id=task.organization_id,
                workspace_id=task.workspace_id,
            ).model_dump(mode="json")
            or document.task_id != task.id
            or document.registration_id != frame.view.registration_id
            or document.publication_operation_id != frame.view.publication_operation_id
            or document.selection.frame_checksum != frame.view.frame_checksum
            or (document.selection.disposition == "retain_recorded_effect")
            != (frame.view.effect == "recorded")
            or chain is None
            or (document.workflow_id, document.run_id, document.run_generation)
            != (chain.workflow_id, run_id, chain.current_generation)
            or evidence is None
            or (
                evidence.tenant_id,
                evidence.organization_id,
                evidence.workspace_id,
                evidence.source_kind,
                evidence.source,
                evidence.request_id,
                evidence.checksum,
                evidence.verification_status,
                evidence.verification_details,
                evidence.actor_id,
                evidence.service_or_model_version,
                evidence.data_time,
                evidence.schema_version,
            )
            != (
                task.tenant_id,
                task.organization_id,
                task.workspace_id,
                PUBLICATION_RESOLUTION_KIND,
                PUBLICATION_RESOLUTION_SOURCE,
                str(document.command_id),
                checksum,
                "verified",
                document.model_dump(mode="json"),
                document.operator_principal_id,
                document.profile,
                document.recorded_at,
                1,
            )
            or command is None
            or command.command_type != "resume_compensation"
            or command.task_id != task.id
            or command.actor_id != document.operator_principal_id
            or command.payload_hash != document.command_checksum
            or (reauthorize and command.expected_task_version != task.version)
            or (
                command.tenant_id,
                command.organization_id,
                command.workspace_id,
                command.target_input_round,
                command.target_approval_round,
            )
            != (task.tenant_id, task.organization_id, task.workspace_id, None, None)
            or receipt is None
            or receipt.run_id != run_id
            or receipt.run_generation != document.run_generation
            or receipt.accepted_at is None
            or document.recorded_at > receipt.accepted_at
            or receipt.result_code not in {"command_accepted", "publication_manually_handled"}
        ):
            raise ResourceConflict(
                "Publication disposition no longer matches its actual source and accepted command"
            )
        if validate_lifecycle_payload(command, task) != document.selection:
            raise ResourceConflict(
                "Publication disposition differs from its original human command payload"
            )
        if reauthorize:
            if command.expires_at <= datetime.now(UTC):
                raise ResourceConflict("Publication disposition command expired before handling")
            subject = AuthorizationSubject(
                command.actor_id,
                ActorType.HUMAN,
                AuthenticationMethod.TRUSTED_SYSTEM,
                task.tenant_id,
                "internal:publication-disposition-apply",
                command.correlation_id,
                command.trace_id,
            )
            await self.authorize(session, subject, task, frame)
            if (await publication_recovery_frame(session, task)).view != frame.view:
                raise ResourceConflict("Publication facts changed during disposition application")
        return TaskPublicationResolutionReference(
            operation_id=document.operation_id,
            evidence_id=document.evidence_id,
            checksum=checksum,
            disposition=document.selection.disposition,
        )


def facts_connector(frame: PublicationRecoveryFrame) -> AssetVersionContract:
    return DocumentPublicationIntent.model_validate(
        (frame.operation.external_receipt or {}).get("intent")
    ).connector
